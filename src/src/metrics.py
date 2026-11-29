"""Measurement helpers: CSV sink, percentile/summary statistics, recovery-time detection.

Pure standard library so it runs on any VM; plotting lives in analyze_results.py.

Definitions (see docs/performance_evaluation.md):
  attempt        one request datagram sent (retries are separate attempts)
  round          one synchronisation round = first attempt + up to max_retries retries
  timeout rate   (attempts with status 'timeout' or 'unreachable') / attempts
  round success  rounds with at least one 'ok' attempt / rounds
  sync error     |applied_offset - true_offset|   (true_offset known from the artificial offsets)
"""
import csv
import math
import os

CLIENT_FIELDS = [
    "ts_epoch", "scenario", "client_id", "round", "attempt", "req_id", "status",
    "rtt_ms", "mono_rtt_ms", "offset_ms", "applied_offset_ms",
    "raw_error_ms", "logical_error_ms", "ignored_msgs",
]


class CsvSink:
    """Append-only CSV writer that flushes every row (so a killed process loses nothing)."""

    def __init__(self, path, fieldnames):
        self.path = path
        self.fieldnames = fieldnames
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        new = not os.path.exists(path) or os.path.getsize(path) == 0
        self._fh = open(path, "a", newline="", encoding="utf-8")
        self._w = csv.DictWriter(self._fh, fieldnames=fieldnames, extrasaction="ignore")
        if new:
            self._w.writeheader()
            self._fh.flush()

    def write(self, row):
        self._w.writerow(row)
        self._fh.flush()

    def close(self):
        try:
            self._fh.close()
        except OSError:
            pass


def percentile(values, p):
    """Linear-interpolation percentile (p in 0..100). Returns None for an empty list."""
    if not values:
        return None
    xs = sorted(values)
    if len(xs) == 1:
        return xs[0]
    k = (len(xs) - 1) * (p / 100.0)
    lo, hi = int(math.floor(k)), int(math.ceil(k))
    if lo == hi:
        return xs[lo]
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def load_client_csv(path):
    """Read a client CSV into a list of dicts with numeric fields converted to float/int/None."""
    rows = []
    with open(path, newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            for k in ("ts_epoch", "rtt_ms", "mono_rtt_ms", "offset_ms", "applied_offset_ms",
                      "raw_error_ms", "logical_error_ms"):
                r[k] = _f(r.get(k))
            r["round"] = int(r["round"]) if r.get("round") not in (None, "") else 0
            r["attempt"] = int(r["attempt"]) if r.get("attempt") not in (None, "") else 0
            rows.append(r)
    return rows


def summarize(rows):
    """Summary statistics over a list of attempt rows (dicts as returned by load_client_csv)."""
    attempts = len(rows)
    ok = [r for r in rows if r["status"] == "ok"]
    lost = [r for r in rows if r["status"] in ("timeout", "unreachable")]
    rtts = [r["rtt_ms"] for r in ok if r["rtt_ms"] is not None]
    raw_err = [abs(r["raw_error_ms"]) for r in ok if r["raw_error_ms"] is not None]
    log_err = [abs(r["logical_error_ms"]) for r in ok if r["logical_error_ms"] is not None]
    offs = [r["offset_ms"] for r in ok if r["offset_ms"] is not None]
    rounds = {}
    for r in rows:
        key = (r["client_id"], r["round"])
        rounds[key] = rounds.get(key, False) or r["status"] == "ok"
    n_rounds = len(rounds)
    out = {
        "attempts": attempts,
        "ok": len(ok),
        "timeouts": len(lost),
        "timeout_rate_pct": (100.0 * len(lost) / attempts) if attempts else None,
        "rounds": n_rounds,
        "round_success_pct": (100.0 * sum(rounds.values()) / n_rounds) if n_rounds else None,
        "rtt_min_ms": min(rtts) if rtts else None,
        "rtt_avg_ms": (sum(rtts) / len(rtts)) if rtts else None,
        "rtt_p50_ms": percentile(rtts, 50),
        "rtt_p95_ms": percentile(rtts, 95),
        "rtt_p99_ms": percentile(rtts, 99),
        "rtt_max_ms": max(rtts) if rtts else None,
        "offset_avg_ms": (sum(offs) / len(offs)) if offs else None,
        "raw_abs_err_avg_ms": (sum(raw_err) / len(raw_err)) if raw_err else None,
        "raw_abs_err_max_ms": max(raw_err) if raw_err else None,
        "logical_abs_err_avg_ms": (sum(log_err) / len(log_err)) if log_err else None,
        "logical_abs_err_max_ms": max(log_err) if log_err else None,
    }
    return out


def recovery_time(rows, event_end_epoch, baseline_rtt_ms, factor=2.0, slack_ms=2.0, consecutive=3):
    """Seconds from `event_end_epoch` until the client is healthy again; None if it never recovers.

    "Healthy" = `consecutive` successive attempts (all at/after the event end) that are status 'ok'
    with rtt <= max(factor * baseline, baseline + slack_ms). Any failed or slow attempt resets the
    streak. The returned time is when the FIRST attempt of that streak was sent... measured from the
    event end (0.0 if already healthy at the event end).
    """
    limit = max(factor * baseline_rtt_ms, baseline_rtt_ms + slack_ms)
    streak = []
    for r in sorted((x for x in rows if x["ts_epoch"] >= event_end_epoch), key=lambda x: x["ts_epoch"]):
        good = r["status"] == "ok" and r["rtt_ms"] is not None and r["rtt_ms"] <= limit
        if good:
            streak.append(r)
            if len(streak) >= consecutive:
                return max(0.0, streak[0]["ts_epoch"] - event_end_epoch)
        else:
            streak = []
    return None
