"""Splitting a log into two parts by sessions, with a fixed seed (fidelity bench, T-FID brief).

    from bench.particio import split_file
    split_file("log.jsonl", "entrenament.jsonl", "prova.jsonl", fraction=0.7, seed=0)

Each session goes whole to one part or the other: all its lines go together. Each session makes a draw
(a number between 0 and 1 from the seed's generator); if it comes out below `fraction`, it goes to the first part.
The requests without a session are spread by the same draw, but one by one (each line makes its own).

The draw order is fixed and does not depend on the file order: first the sessions, in alphabetical order of
their identifier, and then the lines without a session, in the order they appear in the file. That way, the same
seed and the same log always give the same split.

The file is split line by line (the lines are copied as is), and the session of each line is read with
`parse_line` of the team's reader: the one main.py reads. The lines `parse_line` cannot read (text,
a whole OTLP export in one line...) count as lines without a session. An empty `sessionId` ("") is
a session, as in `get_steps`.
"""
from pathlib import Path

import numpy as np

from log_parser.parser import parse_line


def line_sessions(lines):
    """The session of each line (None if it has none or it cannot be read)."""
    sessions = []
    for line in lines:
        row = parse_line(line) if line.strip() else None
        session = row.get("session_id") if row else None
        sessions.append(None if session is None else str(session))
    return sessions


def assign(sessions, fraction, seed):
    """True/False per line: True = first part. `sessions` is the session of each line (or None)."""
    rng = np.random.default_rng(seed)
    named = sorted({s for s in sessions if s is not None})
    draws = dict(zip(named, rng.random(len(named))))
    loose = [i for i, s in enumerate(sessions) if s is None]
    loose_draws = dict(zip(loose, rng.random(len(loose))))
    return [bool((draws[s] if s is not None else loose_draws[i]) < fraction) for i, s in enumerate(sessions)]


def split_lines(lines, fraction=0.7, seed=0):
    """(first, second, report): the lines of each part, in the file order."""
    if not 0 < fraction < 1:
        raise ValueError(f"the fraction has to be between 0 and 1, not {fraction}")
    sessions = line_sessions(lines)
    sides = assign(sessions, fraction, seed)
    first = [line for line, side in zip(lines, sides) if side]
    second = [line for line, side in zip(lines, sides) if not side]
    named = {s for s in sessions if s is not None}
    first_sessions = {s for s, side in zip(sessions, sides) if s is not None and side}
    report = {
        "fraction": fraction, "seed": seed, "lines": len(lines),
        "lines_first": len(first), "lines_second": len(second),
        "sessions": len(named), "sessions_first": len(first_sessions),
        "sessions_second": len(named) - len(first_sessions),
        "lines_without_session": sum(1 for s in sessions if s is None),
    }
    return first, second, report


def split_file(log, first_path, second_path, fraction=0.7, seed=0):
    """Splits `log` into two new files; returns the report of split_lines."""
    lines = Path(log).read_text(encoding="utf-8").splitlines(keepends=True)
    first, second, report = split_lines(lines, fraction, seed)
    Path(first_path).write_text("".join(first), encoding="utf-8")
    Path(second_path).write_text("".join(second), encoding="utf-8")
    return report
