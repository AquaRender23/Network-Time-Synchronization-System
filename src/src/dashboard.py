#!/usr/bin/env python3
"""Simple terminal dashboard: tails the clients' CSV files and shows live synchronisation status.

    python3 src/dashboard.py --dir results/5_congestion_no_priority      # or any dir with client_*.csv
Also shows the controller's current policy (results/controller/policy_state.json) when present.
Press Ctrl-C to quit. Read-only: it never touches the sockets or the network.
"""
import argparse
import glob
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import load_config, project_path  # noqa: E402
from metrics import load_client_csv, percentile  # noqa: E402


def policy_line(cfg):
    try:
        with open(project_path(cfg["controller"]["state_file"])) as fh:
            st = json.load(fh)
        return "SDN policy: requested=%s effective=%s (updated %.0fs ago)" % (
            st.get("requested"), st.get("effective"), time.time() - st.get("ts", time.time()))
    except (OSError, ValueError):
        return "SDN policy: (controller state file not found)"


def render(directory, window, cfg):
    lines = ["Network Time Sync dashboard - %s   %s" % (directory, time.strftime("%H:%M:%S")),
             policy_line(cfg), "",
             "%-6s %-8s %10s %12s %12s %9s %9s %8s" % ("client", "status", "RTT ms", "offset ms", "|err| ms",
                                                         "RTTp95", "loss %", "rounds")]
    for f in sorted(glob.glob(os.path.join(directory, "client_*.csv"))):
        try:
            rows = load_client_csv(f)
        except (OSError, ValueError, KeyError):
            continue
        if not rows:
            continue
        recent = rows[-window:]
        last = rows[-1]
        ok = [r["rtt_ms"] for r in recent if r["status"] == "ok"]
        loss = 100.0 * sum(1 for r in recent if r["status"] != "ok") / len(recent)
        err = last.get("logical_error_ms")
        rounds = len({r["round"] for r in rows})
        age = time.time() - last["ts_epoch"]
        status = last["status"].upper() if age < 5 else "IDLE"
        lines.append("%-6s %-8s %10s %12s %12s %9s %9.1f %8d" % (
            last["client_id"], status, "%.3f" % last["rtt_ms"] if last["rtt_ms"] is not None else "-",
            "%+.3f" % last["offset_ms"] if last["offset_ms"] is not None else "-",
            "%.3f" % abs(err) if err is not None else "-",
            "%.3f" % percentile(ok, 95) if ok else "-", loss, rounds))
    lines.append("\n(last %d attempts per client; Ctrl-C to quit)" % window)
    return "\n".join(lines)


def main():
    cfg = load_config()
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=project_path("results"))
    ap.add_argument("--window", type=int, default=40)
    ap.add_argument("--refresh", type=float, default=1.0)
    ap.add_argument("--once", action="store_true", help="print one frame and exit")
    a = ap.parse_args()
    try:
        while True:
            frame = render(a.dir, a.window, cfg)
            if a.once:
                print(frame)
                return
            sys.stdout.write("\033[2J\033[H" + frame + "\n")
            sys.stdout.flush()
            time.sleep(a.refresh)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
