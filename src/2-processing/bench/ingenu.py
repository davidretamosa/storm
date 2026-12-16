"""The naive plan: the floor of the fidelity bench (T-FID brief).

    python -m bench.ingenu --log entrenament.jsonl --output ingenu.jmx [--seed 0] [-- <more main.py arguments>]

A .jmx that makes random requests among the endpoints of the training log, with fixed 2 s pauses. It
knows nothing about the order of the visits, nor which requests are more frequent, nor how long the pauses last.

How it is made: a synthetic log is written and its plan is made with `main.py --sin-ia`, the team's chain without any
improvement. That way the naive plan uses the same pieces as the other two (session start, path
ids, bodies, correlation), and the only difference is what it has learned:
- each synthetic session picks each step at random, with the same probability, among the endpoints of the log and
  «end» (which counts as one more endpoint; the first step cannot end), up to MAX_STEPS;
- each step copies a request of the training log for that endpoint, picked at random (the path with its
  id, the body, the code and the user), so that the ids and the bodies are ones the app knows;
- all the requests last 0 ms and are exactly PAUSE_S seconds apart: the learned pause is 2 s.

The users and the duration do not come from here: the orchestrator (bench.fidelitat) passes JMeter the same
users (`-Jvusers`) and the same duration as the STORM plan.

The session start and end requests (`--session`) do not enter the draw: main.py removes them from the model. Nor do
the ones the orchestrator does not count (`--ignorar`).
"""
import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from bench.run import generate_plan, plan_options, session_requests

PAUSE_S = 2.0
MAX_STEPS = 50
SESSIONS = 2000           # enough sessions for the learned transitions to be almost equal
END = None


def synthetic_rows(df, seed=0, sessions=SESSIONS, exclude=()):
    """The lines of the synthetic log (dictionaries in the project's JSON format)."""
    keys = df["method"] + " " + df["endpoint"]
    df = df.assign(key=keys)[~keys.isin(list(exclude))]
    endpoints = sorted(df["key"].unique())
    if not endpoints:
        raise ValueError("the training log has no request to draw")
    rows_by_key = {key: group.to_dict("records") for key, group in df.groupby("key", sort=True)}
    rng = np.random.default_rng(seed)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    lines = []
    for s in range(sessions):
        moment = start + timedelta(seconds=s * (MAX_STEPS + 1) * PAUSE_S)   # sessions without overlapping
        for step in range(MAX_STEPS):
            choices = endpoints if step == 0 else [*endpoints, END]
            pick = choices[rng.integers(len(choices))]
            if pick is END:
                break
            candidates = rows_by_key[pick]
            row = candidates[rng.integers(len(candidates))]
            lines.append({
                "timestamp": moment.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                "timestampKind": "start",
                "sessionId": f"ingenu-{s}",
                "userId": _plain(row.get("user_id")),
                "method": row["method"],
                "endpoint": row["endpoint"],
                "path": row.get("path") if isinstance(row.get("path"), str) else row["endpoint"],
                "status": _plain(row.get("status")),
                "durationMs": 0,
                "body": row.get("body") if isinstance(row.get("body"), dict) else None,
            })
            moment += timedelta(seconds=PAUSE_S)
    return lines, endpoints


def _plain(value):
    """The pandas/numpy numbers to Python int (and NaN to None), so that json writes them."""
    if value is None or value != value:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return value


def build(log, output, seed=0, extra_args=(), sessions=SESSIONS, exclude=()):
    """Writes the synthetic log next to `output` and makes its plan; returns what generate_plan says about it.
    `exclude`: more requests that do not enter the draw (besides those of --session)."""
    from log_parser.parser import parse_logs

    output = Path(output)
    extra_args = list(extra_args)
    df = parse_logs(str(log))
    rows, endpoints = synthetic_rows(df, seed, sessions, [*session_requests(plan_options(extra_args)), *exclude])
    synthetic = output.with_suffix(".log_sintetic.jsonl")
    synthetic.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    plan = generate_plan(["--logs", str(synthetic.resolve()), *extra_args, "--sin-ia"], output)
    plan.update({"synthetic_log": str(synthetic), "endpoints": endpoints, "seed": seed,
                 "pause_s": PAUSE_S, "sessions": sessions})
    return plan


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m bench.ingenu", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--log", required=True, help="training log")
    parser.add_argument("--output", required=True, help="the .jmx that is written")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("extra", nargs=argparse.REMAINDER, help="after --, more main.py arguments")
    opts = parser.parse_args(argv)
    extra = opts.extra[1:] if opts.extra[:1] == ["--"] else opts.extra
    print(json.dumps(build(opts.log, opts.output, opts.seed, extra), indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
