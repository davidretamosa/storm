"""Reading of the access logs of the target application (the bank app, 1-input/java-app-mock).

It reads two formats, line by line: the JSON agreed with input (below) and OpenTelemetry (log_parser/otel.py).

Format: JSON Lines, one request per line:
{"timestamp":"2026-10-01T11:42:35.123Z","requestId":"a1b2...","sessionId":"sess-9f8e7d6c","userId":12,
 "method":"POST","endpoint":"/api/accounts/{id}/deposit","path":"/api/accounts/3/deposit","status":200,
 "durationMs":45,"requestSizeBytes":17,"responseSizeBytes":256,"body":{"amount":200.00}}
"""
import json

import pandas as pd

from log_parser.otel import parse_otel_record, parse_otlp_export
from log_parser.headers import normalize_headers

# Name of the field in the log -> name of the column in our table.
# The log fields that are not here are ignored.
COLUMNS = {
    "timestamp": "timestamp",
    "timestampKind": "timestamp_kind",
    "requestId": "request_id",
    "sessionId": "session_id",
    "userId": "user_id",
    "method": "method",
    "endpoint": "endpoint",
    "path": "path",
    "query": "query",
    "headers": "headers",
    "status": "status",
    "durationMs": "duration_ms",
    "requestSizeBytes": "request_size_bytes",
    "responseSizeBytes": "response_size_bytes",
    "body": "body",
}

# Without these fields the line is no use for modelling the traffic
REQUIRED = ["timestamp", "method", "endpoint"]


def parse_line(line):
    """Turns a log line into a dictionary with our columns.

    Returns None if the line is not a valid request.
    """
    # 1. The line has to be JSON (otherwise, e.g. an app startup message, it is discarded)
    try:
        entry = json.loads(line)
    except ValueError:
        return None

    # 2. It has to be an object {...}
    if not isinstance(entry, dict):
        return None

    # 2b. If it is an OpenTelemetry record (it carries "attributes"), it is read with its own format (otel.py)
    if "attributes" in entry:
        return parse_otel_record(entry)

    # 3. Validate the presence and the type of the required fields
    for field in REQUIRED:
        value = entry.get(field)

        if not isinstance(value, str) or not value.strip():
            return None

    # 4. We build the row with the names of our columns
    row = {}
    for log_field, column in COLUMNS.items():
        row[column] = entry.get(log_field)
    # Normalise and filter the HTTP headers
    row["headers"] = normalize_headers(row["headers"])

    # The JSON format agreed with the bank application
    # records the timestamp when the request ends.
    if row["timestamp_kind"] is None:
        row["timestamp_kind"] = "end"
    # Extract the query parameters if they appear in the path
    if isinstance(row["path"], str) and "?" in row["path"]:
        path, query = row["path"].split("?", 1)
        row["path"] = path

        if row["query"] is None:
            row["query"] = query

    # 5. The body is only useful to us if it is a JSON object ({"amount": 200.0}); null or text -> None
    if not isinstance(row["body"], dict):
        row["body"] = None
    # The endpoint must not include query parameters
    row["endpoint"] = row["endpoint"].split("?", 1)[0]
    return row

def parse_logs(log_file_path):
    """Reads the whole log and returns it as a DataFrame sorted by time."""

    # 1. We read the file line by line.
    rows = []
    with open(log_file_path, encoding="utf-8") as f:
        for line in f:
            try:
                entry = json.loads(line)
            except ValueError:
                continue

            # OTLP export with multiple spans.
            if isinstance(entry, dict) and "resourceSpans" in entry:
                rows.extend(parse_otlp_export(entry))
            else:
                # Formats STORM already supported.
                row = parse_line(line)
                if row is not None:
                    rows.append(row)

    # 2. We turn the rows into a DataFrame.
    df = pd.DataFrame(rows, columns=list(COLUMNS.values()))
    if df.empty:
        return df

    # 3. We convert the data types.
    df["timestamp"] = pd.to_datetime(
        df["timestamp"],
        format="ISO8601",
        utc=True,
        errors="coerce"
    )

    # Discard the requests with invalid timestamps
    df = df.dropna(subset=["timestamp"])
    df["status"] = pd.to_numeric(df["status"], errors="coerce")
    df["duration_ms"] = pd.to_numeric(df["duration_ms"], errors="coerce")
    df["request_size_bytes"] = pd.to_numeric(df["request_size_bytes"], errors="coerce")
    df["response_size_bytes"] = pd.to_numeric(df["response_size_bytes"], errors="coerce")

    # 4. We sort the requests by time.
    df = df.sort_values("timestamp", kind="stable")
    df = df.reset_index(drop=True)
    return df

