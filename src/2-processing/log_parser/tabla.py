"""Common pieces of the new readers (access_log.py, csv_log.py, mapeo.py).

- to_frame(rows): rows (dicts) -> DataFrame with the columns and types of parse_logs, plus client_ip and
  user_agent (the contract of universal.py), sorted by time like parse_logs.
- template_path(path): /api/accounts/3 -> /api/accounts/{id}, for the logs that do not carry the endpoint.
- to_ms(values, unit): durations to milliseconds, guessing the unit if it is not given.
"""
import re

import pandas as pd

from log_parser.parser import COLUMNS

FRAME_COLUMNS = list(COLUMNS.values()) + ["client_ip", "user_agent"]

# A piece of a path that is an identifier: number, UUID, or long hexadecimal/alphanumeric with digits
_ID_SEGMENT = re.compile(
    r"^(\d+"
    r"|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
    r"|(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]{16,})$"
)


def template_path(path):
    """The path without the query and with the identifiers replaced by {id}."""
    path = path.split("?", 1)[0]
    parts = path.split("/")
    return "/".join("{id}" if part and _ID_SEGMENT.match(part) else part for part in parts)


def to_ms(values, unit=None):
    """List of durations (str or number, or None) -> list of floats in ms (or None).

    unit: "ms", "s" or "us". If it is None it is guessed: with decimals -> seconds (Nginx/Apache %T);
    integers with a median >= 1000 -> microseconds (Apache %D); otherwise, milliseconds (Tomcat %D).
    Returns (list, unit used).
    """
    numbers = []
    for value in values:
        try:
            numbers.append(None if value is None or value == "" else float(value))
        except (TypeError, ValueError):
            numbers.append(None)
    present = [v for v in numbers if v is not None]
    if unit is None:
        if not present:
            unit = "ms"
        elif any(isinstance(v, str) and "." in v for v in values if v is not None):
            unit = "s"
        else:
            unit = "us" if sorted(present)[len(present) // 2] >= 1000 else "ms"
    factor = {"ms": 1.0, "s": 1000.0, "us": 0.001}[unit]
    return [None if v is None else v * factor for v in numbers], unit


def to_frame(rows):
    """Like the end of parse_logs: types, invalid timestamps out and stable sort by time."""
    df = pd.DataFrame(rows, columns=FRAME_COLUMNS)
    if df.empty:
        return df
    df["timestamp"] = pd.to_datetime(df["timestamp"], format="ISO8601", utc=True, errors="coerce")
    df = df.dropna(subset=["timestamp"])
    for column in ("status", "duration_ms", "request_size_bytes", "response_size_bytes"):
        df[column] = pd.to_numeric(df[column], errors="coerce")
    df = df.sort_values("timestamp", kind="stable")
    return df.reset_index(drop=True)


def base_row():
    """A row with all the columns as None and empty headers (like the team's JSON ones)."""
    row = {column: None for column in FRAME_COLUMNS}
    row["headers"] = {}
    return row
