"""Automatic detection of a log's format, looking at its first lines.

detect_format(path) -> dict with:
    formato : "json_equipo" | "otel" | "otlp" | "json_desconocido" | "access_log" | "csv" | "desconocido"
    detalle : text for people (e.g. "combined, with duration")
    lector  : the reader that matches it ("parse_logs", "access_log", "csv" or None if there is none)

It only looks; it does not read the whole log or change anything. It is always used (for the diagnostics); the new
readers are only used with --lector-universal.
"""
import csv
import json

from log_parser.access_log import match_line

# How many non-empty lines are looked at
SAMPLE_LINES = 200

# CSV column names that give away a request log (in lowercase)
CSV_HINTS = {"timestamp", "time", "date", "fecha", "datetime", "method", "metodo", "verb", "http_method",
             "path", "url", "uri", "endpoint", "ruta", "request", "status", "status_code", "estado", "code",
             "duration", "duration_ms", "elapsed", "latency", "duracion", "session", "session_id", "sessionid"}

NAMES = {
    "json_equipo": "the team's JSON Lines",
    "otel": "OpenTelemetry (one record per line)",
    "otlp": "OpenTelemetry (OTLP export)",
    "json_desconocido": "JSON Lines with unknown fields",
    "access_log": "text access log (Apache, Nginx or Tomcat)",
    "csv": "CSV with a header",
    "desconocido": "unknown",
}

EXPECTED = ("the team's JSON Lines (timestamp, method, endpoint on each line), OpenTelemetry, "
            "or, with --lector-universal, a text access log (common or combined), a CSV with a header "
            "or any format described with --mapa-campos")


def _sample(path):
    lines = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if line:
                lines.append(line)
                if len(lines) >= SAMPLE_LINES:
                    break
    return lines


def _json_kind(entry):
    if not isinstance(entry, dict):
        return None
    if "resourceSpans" in entry:
        return "otlp"
    if "attributes" in entry:
        return "otel"
    if all(isinstance(entry.get(k), str) and entry.get(k).strip() for k in ("timestamp", "method", "endpoint")):
        return "json_equipo"
    return "json_desconocido"


def _majority(kinds):
    """The most frequent format among the recognised ones, if they are at least half of the lines."""
    counts = {}
    for kind in kinds:
        if kind is not None:
            counts[kind] = counts.get(kind, 0) + 1
    if not counts:
        return None
    kind, count = max(counts.items(), key=lambda item: item[1])
    return kind if count * 2 >= len(kinds) else None


def _csv_header(lines):
    """If the first line looks like the header of a request CSV, (separator, columns); otherwise, None."""
    try:
        dialect = csv.Sniffer().sniff("\n".join(lines[:20]), delimiters=",;\t|")
    except csv.Error:
        return None
    header = next(csv.reader([lines[0]], dialect))
    names = {name.strip().lower() for name in header}
    if len(header) < 2 or len(names & CSV_HINTS) < 2:
        return None
    return dialect.delimiter, [name.strip() for name in header]


def detect_format(path):
    lines = _sample(path)
    if not lines:
        return {"formato": "desconocido", "detalle": "the file is empty", "lector": None}

    # 1. JSON Lines (team format, OTel or unknown)
    kinds = []
    for line in lines:
        try:
            kinds.append(_json_kind(json.loads(line)))
        except ValueError:
            kinds.append(None)
    kind = _majority(kinds)
    if kind is not None:
        lector = None if kind == "json_desconocido" else "parse_logs"
        return {"formato": kind, "detalle": NAMES[kind], "lector": lector}

    # 2. Text access log
    matches = [match_line(line) for line in lines]
    if sum(m is not None for m in matches) * 2 >= len(lines):
        matched = [m for m in matches if m is not None]
        combined = sum(m["agent"] is not None for m in matched) * 2 >= len(matched)
        duration = sum(m["duration"] is not None for m in matched) * 2 >= len(matched)
        detalle = f"{NAMES['access_log']}: {'combined' if combined else 'common'}, " \
                  f"{'with duration' if duration else 'without duration'}"
        return {"formato": "access_log", "detalle": detalle, "lector": "access_log"}

    # 3. CSV with a header
    header = _csv_header(lines)
    if header is not None:
        separator, columns = header
        return {"formato": "csv", "detalle": f"{NAMES['csv']} (separator {separator!r}; {len(columns)} columns)",
                "lector": "csv"}

    return {"formato": "desconocido", "detalle": NAMES["desconocido"], "lector": None}
