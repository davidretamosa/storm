"""Usual traffic (AI layer, by default; turned off with --no-habitual-traffic or --sin-ia): what the application's normal day looks like according to the log.

It is written to a file next to the plan, <plan>.jmx.ai.json, for people and for the lab:
- reference_durations(df): p50 and p95 of the duration of each request (ms);
- error_rates(df): share of 4xx and 5xx responses of each request;
- concurrency_curve(df): the hourly curve, how many sessions were open in each slot of the log,
  in proportion to the busiest slot (1 = the busiest, which in the plan will be the vusers).

With usual traffic on, the .jmx plan does change, in two ways:
- the path {id}s come only from 2xx responses (main.py: build_path_params(..., only_2xx=True)),
  also if the log has no sessions;
- if the log has sessions, main.py passes the curve to generate_jmx and the plan carries the "STORM-AI:
  hourly curve" block (a TestAction with the hourly_curve.groovy timer, right before "New session").
  The block always goes in the plan, but it only acts if JMeter is launched with -Jcurva_horaria=1 (the
  lab's habitual scenario); without the property, the plan makes the usual constant peak.
  Without sessions there is no curve and the plan does not carry the block.
Off (--no-habitual-traffic, or --sin-ia without an explicit --habitual-traffic) none of this changes and
the .ai.json is not written.
"""
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

CURVE_PROPERTY = "curva_horaria"   # JMeter property that turns the curve on: -Jcurva_horaria=1
SLICE_SECONDS = 600                # slots of about 10 minutes of the log
MAX_SLICES = 288                   # 2 days of log; if it is longer, the slots get wider
MIN_SESSION_SECONDS = 1            # a session of a single request counts as if it lasted 1 s


def _request_keys(df):
    """The key of each request, "GET /api/accounts/{id}", as in traffic_model/markov.py."""
    return df["method"] + " " + df["endpoint"]


def reference_durations(df):
    """{"GET /api/accounts/{id}": {"requests": 187, "p50_ms": 59.0, "p95_ms": 115.7}, ...}

    Only the lines with a known duration_ms >= 0 count (a negative duration is a log error).
    pandas quantiles (linear interpolation), rounded to 3 decimals. {} if there is no valid duration.
    """
    if df is None or df.empty or "duration_ms" not in df.columns:
        return {}
    durations = pd.to_numeric(df["duration_ms"], errors="coerce")
    valid = durations.notna() & (durations >= 0)
    if not valid.any():
        return {}
    table = pd.DataFrame({"key": _request_keys(df)[valid], "duration": durations[valid]})
    result = {}
    for key, group in table.groupby("key"):
        values = group["duration"]
        result[key] = {
            "requests": int(len(values)),
            "p50_ms": round(float(values.quantile(0.5)), 3),
            "p95_ms": round(float(values.quantile(0.95)), 3),
        }
    return result


def error_rates(df):
    """{"POST /api/transfers": {"requests": 29, "4xx": 0.0345, "5xx": 0.0}, ...}

    Only the lines with a known status count. Shares rounded to 4 decimals.
    {} if there is no status.
    """
    if df is None or df.empty or "status" not in df.columns:
        return {}
    status = pd.to_numeric(df["status"], errors="coerce")
    known = status.notna()
    if not known.any():
        return {}
    table = pd.DataFrame({"key": _request_keys(df)[known], "status": status[known]})
    result = {}
    for key, group in table.groupby("key"):
        codes = group["status"]
        result[key] = {
            "requests": int(len(codes)),
            "4xx": round(float(((codes >= 400) & (codes <= 499)).mean()), 4),
            "5xx": round(float(((codes >= 500) & (codes <= 599)).mean()), 4),
        }
    return result


def concurrency_curve(df, slice_seconds=SLICE_SECONDS, max_slices=MAX_SLICES):
    """{"start": time of the first slot, "slice_seconds": s, "values": [0.3244, ..., 1.0, ...]} or None.

    - Session = from the first request to the last of each session_id (like peak_concurrent_sessions);
      it lasts at least MIN_SESSION_SECONDS.
    - Rows without a session do not count, nor does the pseudo-session "" (the bankapp logins and logouts): it would be
      a session open from the first line to the last.
    - Equal slots that cover the log exactly (of about slice_seconds, at most max_slices), so that
      the last one is not an almost empty leftover.
    - values[j] = mean open sessions in slot j / those of the busiest slot.
    None if there is no session: without sessions there is no curve.
    """
    if df is None or df.empty or "session_id" not in df.columns or "timestamp" not in df.columns:
        return None
    ids = df["session_id"]
    with_session = ids.notna() & (ids.astype("object") != "") & df["timestamp"].notna()
    if not with_session.any():
        return None
    sessions = df[with_session].groupby("session_id")["timestamp"].agg(["min", "max"])

    first = sessions["min"].min()
    starts = (sessions["min"] - first).dt.total_seconds().to_numpy()
    ends = (sessions["max"] - first).dt.total_seconds().to_numpy()
    ends = np.maximum(ends, starts + MIN_SESSION_SECONDS)

    # Equal slots: the whole log (span) divided into count pieces
    span = float(ends.max())
    count = min(max_slices, max(1, math.ceil(span / slice_seconds)))
    width = span / count
    edges = np.arange(count + 1) * width

    # Seconds each session is open within each slot (sessions x slots)
    overlap = np.minimum(ends[:, None], edges[None, 1:]) - np.maximum(starts[:, None], edges[None, :-1])
    open_sessions = np.clip(overlap, 0, None).sum(axis=0) / width
    values = open_sessions / open_sessions.max()
    return {
        "start": pd.Timestamp(first).isoformat(),
        "slice_seconds": float(width),
        "values": [round(float(v), 4) for v in values],
    }


def side_file_path(output_path):
    """output/plan.jmx -> output/plan.jmx.ai.json"""
    return Path(f"{output_path}.ai.json")


def write_side_file(output_path, df, curve):
    """Writes <plan>.jmx.ai.json with the curve, the durations and the errors; returns its path."""
    content = {
        "flag": "--habitual-traffic",
        # without a curve, it does not say how to turn on a curve that is not there
        "curve_property": f"-J{CURVE_PROPERTY}=1" if curve is not None else None,
        "curve": curve,
        "reference_durations": reference_durations(df),
        "error_rates": error_rates(df),
    }
    path = side_file_path(output_path)
    path.write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path
