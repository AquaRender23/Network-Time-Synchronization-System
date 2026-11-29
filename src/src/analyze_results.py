#!/usr/bin/env python3
"""Turn raw experiment CSVs into summary tables, recovery times and graphs.

    python3 src/analyze_results.py [--results results] [--no-plots]

Reads   results/<scenario>/client_*.csv, events.csv  and  results/controller/policy_events.csv
Writes  results/summary.csv, results/recovery.csv, results/summary.md, results/plots/*.png

Everything is computed from measured data only. Phases come from the event markers written by the
experiment runner: pre (before event_begin), during (event_begin..event_end), post (after event_end).
"""
import argparse
import csv
import glob
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import load_config, project_path  # noqa: E402
from metrics import load_client_csv, percentile, recovery_time, summarize  # noqa: E402

SUMMARY_COLS = ["attempts", "ok", "timeouts", "timeout_rate_pct", "rounds", "round_success_pct",
                "rtt_min_ms", "rtt_avg_ms", "rtt_p50_ms", "rtt_p95_ms", "rtt_p99_ms", "rtt_max_ms",
                "offset_avg_ms", "raw_abs_err_avg_ms", "raw_abs_err_max_ms",
                "logical_abs_err_avg_ms", "logical_abs_err_max_ms"]


def read_events(path):
    ev = []
    if os.path.exists(path):
        with open(path, newline="") as fh:
            for r in csv.DictReader(fh):
                ev.append((float(r["ts_epoch"]), r["label"]))
    return ev


def find(ev, prefix):
    for ts, lab in ev:
        if lab.startswith(prefix):
            return ts
    return None


def load_scenario(d):
    clients = {}
    for f in sorted(glob.glob(os.path.join(d, "client_*.csv"))):
        cid = os.path.basename(f)[7:-4]
        clients[cid] = load_client_csv(f)
    ev = read_events(os.path.join(d, "events.csv"))
    return clients, ev


def phases(rows, begin, end):
    if begin is None or end is None:
        return {"all": rows}
    return {"pre": [r for r in rows if r["ts_epoch"] < begin],
            "during": [r for r in rows if begin <= r["ts_epoch"] < end],
            "post": [r for r in rows if r["ts_epoch"] >= end]}


def fmt(v, nd=2):
    return "-" if v is None else ("%.*f" % (nd, v) if isinstance(v, float) else str(v))


def load_policy_events(results):
    path = os.path.join(results, "controller", "policy_events.csv")
    out = []
    if os.path.exists(path):
        with open(path, newline="") as fh:
            out = [dict(r) for r in csv.DictReader(fh)]
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default=None)
    ap.add_argument("--no-plots", action="store_true")
    a = ap.parse_args()
    cfg = load_config()
    results = project_path(a.results or cfg["experiments"]["output_dir"])
    rec_cfg = cfg["experiments"]["recovery"]
    scen_dirs = sorted(d for d in glob.glob(os.path.join(results, "*")) if os.path.exists(os.path.join(d, "events.csv")))
    if not scen_dirs:
        sys.exit("No scenario results found in %s (run topology/run_experiments.py first)." % results)

    policy_events = load_policy_events(results)
    summary_rows, recovery_rows, data = [], [], {}
    for d in scen_dirs:
        name = os.path.basename(d)
        clients, ev = load_scenario(d)
        if not clients:
            continue
        begin = find(ev, "event_begin")
        end = find(ev, "event_end")
        start = find(ev, "clients_start") or min(r["ts_epoch"] for rows in clients.values() for r in rows)
        data[name] = (clients, ev, begin, end, start)
        all_rows = [r for rows in clients.values() for r in rows]
        for who, rows in [("ALL", all_rows)] + sorted(clients.items()):
            for ph, prow in phases(rows, begin, end).items():
                if not prow:
                    continue
                s = summarize(prow)
                summary_rows.append({"scenario": name, "phase": ph, "client": who, **s})
        if end is not None:
            for cid, rows in sorted(clients.items()):
                pre_ok = [r["rtt_ms"] for r in rows if r["status"] == "ok" and begin and r["ts_epoch"] < begin]
                base = percentile(pre_ok, 50)
                if base is None:
                    continue
                rt = recovery_time(rows, end, base, rec_cfg["rtt_factor"], rec_cfg["rtt_slack_ms"],
                                   rec_cfg["consecutive_ok"])
                recovery_rows.append({"scenario": name, "client": cid, "baseline_rtt_p50_ms": base,
                                      "recovery_time_s": rt})

    out_sum = os.path.join(results, "summary.csv")
    with open(out_sum, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["scenario", "phase", "client"] + SUMMARY_COLS)
        w.writeheader()
        w.writerows(summary_rows)
    out_rec = os.path.join(results, "recovery.csv")
    with open(out_rec, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["scenario", "client", "baseline_rtt_p50_ms", "recovery_time_s"])
        w.writeheader()
        w.writerows(recovery_rows)

    # ---------------------------------------------------------------- markdown report
    md = ["# Measured results", "",
          "_Generated by `src/analyze_results.py` from the raw CSV files in this directory. "
          "Every number is a measurement; none are expected/illustrative values._", ""]
    md += ["## Per-scenario summary (all clients pooled)", "",
           "| scenario | phase | attempts | timeout % | round success % | RTT min | RTT avg | RTT p50 | RTT p95 | RTT p99 | RTT max (ms) | |err| avg | |err| max (ms) |",
           "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in summary_rows:
        if r["client"] != "ALL":
            continue
        md.append("| %s | %s | %d | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            r["scenario"], r["phase"], r["attempts"], fmt(r["timeout_rate_pct"], 1), fmt(r["round_success_pct"], 1),
            fmt(r["rtt_min_ms"], 3), fmt(r["rtt_avg_ms"], 3), fmt(r["rtt_p50_ms"], 3), fmt(r["rtt_p95_ms"], 3),
            fmt(r["rtt_p99_ms"], 3), fmt(r["rtt_max_ms"], 3), fmt(r["logical_abs_err_avg_ms"], 3),
            fmt(r["logical_abs_err_max_ms"], 3)))
    md += ["", "`|err|` = absolute logical-clock error vs. the known ground truth (ms). "
           "p99 is only meaningful with many samples (see the *attempts* column).", ""]
    md += ["## Recovery time after the event ended", "",
           "Healthy again = %d consecutive OK attempts with RTT <= max(%.1f x baseline p50, baseline + %.1f ms)."
           % (rec_cfg["consecutive_ok"], rec_cfg["rtt_factor"], rec_cfg["rtt_slack_ms"]), "",
           "| scenario | client | baseline RTT p50 (ms) | recovery time (s) |", "|---|---|---|---|"]
    for r in recovery_rows:
        md.append("| %s | %s | %s | %s |" % (r["scenario"], r["client"], fmt(r["baseline_rtt_p50_ms"], 3),
                                              fmt(r["recovery_time_s"], 2) if r["recovery_time_s"] is not None else "never"))
    # SDN priority comparison
    cmp_names = [n for n in data if n[0] in "567" and "congestion" in n]
    if len(cmp_names) >= 2:
        md += ["", "## SDN prioritisation: disabled vs enabled (during congestion, all clients)", "",
               "| run | RTT p50 | RTT p95 | RTT max (ms) | timeout % | round success % | |err| avg (ms) |",
               "|---|---|---|---|---|---|---|"]
        for n in cmp_names:
            r = next((x for x in summary_rows if x["scenario"] == n and x["phase"] == "during" and x["client"] == "ALL"), None)
            if r:
                md.append("| %s | %s | %s | %s | %s | %s | %s |" % (
                    n, fmt(r["rtt_p50_ms"], 3), fmt(r["rtt_p95_ms"], 3), fmt(r["rtt_max_ms"], 3),
                    fmt(r["timeout_rate_pct"], 1), fmt(r["round_success_pct"], 1), fmt(r["logical_abs_err_avg_ms"], 3)))
    if policy_events:
        md += ["", "## Controller policy changes (from controller/policy_events.csv)", "",
               "| epoch | from | to | reason | sync pkts so far | bg pkts so far | max port util |", "|---|---|---|---|---|---|---|"]
        for e in policy_events:
            md.append("| %.2f | %s | %s | %s | %s | %s | %s |" % (float(e["ts_epoch"]), e["from_mode"], e["to_mode"],
                                                                  e["reason"], e["sync_pkts"], e["bg_pkts"], e["max_port_util"]))
    with open(os.path.join(results, "summary.md"), "w") as fh:
        fh.write("\n".join(md) + "\n")
    print("wrote", out_sum, out_rec, os.path.join(results, "summary.md"))

    if a.no_plots:
        return
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("matplotlib not installed - skipping graphs (pip install matplotlib)")
        return
    pdir = os.path.join(results, "plots")
    os.makedirs(pdir, exist_ok=True)

    def pol_lines(start, end_t):
        return [float(e["ts_epoch"]) - start for e in policy_events if start <= float(e["ts_epoch"]) <= end_t]

    for name, (clients, ev, begin, end, start) in data.items():
        fig, axes = plt.subplots(3, 1, figsize=(10, 9), sharex=True)
        last_t = max(r["ts_epoch"] for rows in clients.values() for r in rows)
        for cid, rows in sorted(clients.items()):
            ok = [r for r in rows if r["status"] == "ok"]
            bad = [r for r in rows if r["status"] != "ok"]
            line, = axes[0].plot([r["ts_epoch"] - start for r in ok], [r["rtt_ms"] for r in ok], ".-", ms=3, lw=0.7, label=cid)
            if bad:
                axes[0].plot([r["ts_epoch"] - start for r in bad], [axes[0].get_ylim()[0] if False else 0.05] * len(bad),
                             "x", color="red", ms=5)
            axes[1].plot([r["ts_epoch"] - start for r in ok], [abs(r["raw_error_ms"]) + 1e-3 for r in ok if r["raw_error_ms"] is not None],
                         ".-", ms=3, lw=0.7, label=cid + " raw sample") if all(r["raw_error_ms"] is not None for r in ok) and ok else None
            axes[2].plot([r["ts_epoch"] - start for r in ok], [abs(r["logical_error_ms"]) + 1e-3 for r in ok if r["logical_error_ms"] is not None],
                         ".-", ms=3, lw=0.7, label=cid) if all(r["logical_error_ms"] is not None for r in ok) and ok else None
        for ax in axes:
            ax.set_yscale("log")
            ax.grid(alpha=0.3)
            if begin is not None and end is not None:
                ax.axvspan(begin - start, end - start, color="orange", alpha=0.15)
            for t in pol_lines(start, last_t):
                ax.axvline(t, color="green", ls="--", lw=1)
            for ts, lab in ev:
                if lab.startswith("policy_change"):
                    ax.axvline(ts - start, color="green", ls="--", lw=1)
        axes[0].set_ylabel("RTT (ms)  [red x = timeout]")
        axes[1].set_ylabel("|raw offset error| (ms)")
        axes[2].set_ylabel("|logical clock error| (ms)")
        axes[2].set_xlabel("time since clients started (s)   [orange = event, green dashed = policy change]")
        axes[0].legend(loc="upper right", fontsize=8, ncol=3)
        axes[0].set_title(name)
        fig.tight_layout()
        fig.savefig(os.path.join(pdir, name + ".png"), dpi=120)
        plt.close(fig)

    # comparison bars: none vs priority vs auto during congestion
    if len(cmp_names) >= 2:
        fig, axes = plt.subplots(1, 3, figsize=(13, 4))
        metrics = [("rtt_p50_ms", "RTT p50 (ms)"), ("rtt_p95_ms", "RTT p95 (ms)"), ("timeout_rate_pct", "timeout rate (%)")]
        labels = [n.split("_", 1)[1] for n in cmp_names]
        for ax, (key, title) in zip(axes, metrics):
            vals = []
            for n in cmp_names:
                r = next((x for x in summary_rows if x["scenario"] == n and x["phase"] == "during" and x["client"] == "ALL"), None)
                vals.append((r[key] if r and r[key] is not None else 0.0))
            ax.bar(labels, vals, color=["#c0504d", "#4f81bd", "#9bbb59", "#8064a2"][:len(vals)])
            ax.set_title(title + " - during congestion")
            ax.tick_params(axis="x", labelrotation=15)
            ax.grid(axis="y", alpha=0.3)
        fig.tight_layout()
        fig.savefig(os.path.join(pdir, "comparison_priority.png"), dpi=120)
        plt.close(fig)

    if recovery_rows:
        fig, ax = plt.subplots(figsize=(10, 4))
        labels = ["%s/%s" % (r["scenario"].split("_", 1)[0], r["client"]) for r in recovery_rows]
        ax.bar(labels, [(r["recovery_time_s"] if r["recovery_time_s"] is not None else 0) for r in recovery_rows])
        ax.set_ylabel("recovery time after event end (s)")
        ax.set_title("Recovery time (scenario number / client)")
        ax.grid(axis="y", alpha=0.3)
        fig.tight_layout()
        fig.savefig(os.path.join(pdir, "recovery_times.png"), dpi=120)
        plt.close(fig)
    print("graphs written to", pdir)


if __name__ == "__main__":
    main()
