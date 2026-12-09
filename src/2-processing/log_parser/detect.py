"""Detección automática del formato de un log, mirando sus primeras líneas.

detect_format(path) -> dict con:
    formato : "json_equipo" | "otel" | "otlp" | "json_desconocido" | "access_log" | "csv" | "desconocido"
    detalle : texto para personas (p. ej. "combined, con duración")
    lector  : el lector que le corresponde ("parse_logs", "access_log", "csv" o None si no hay ninguno)

Solo mira; no lee el log entero ni cambia nada. Se usa siempre (para el diagnóstico); los lectores
nuevos solo se usan con --lector-universal.
"""
import csv
import json

from log_parser.access_log import match_line

# Cuántas líneas no vacías se miran
SAMPLE_LINES = 200

# Nombres de columna de un CSV que delatan que es un log de peticiones (en minúsculas)
CSV_HINTS = {"timestamp", "time", "date", "fecha", "datetime", "method", "metodo", "verb", "http_method",
             "path", "url", "uri", "endpoint", "ruta", "request", "status", "status_code", "estado", "code",
             "duration", "duration_ms", "elapsed", "latency", "duracion", "session", "session_id", "sessionid"}

NAMES = {
    "json_equipo": "JSON Lines del equipo",
    "otel": "OpenTelemetry (un registro por línea)",
    "otlp": "OpenTelemetry (exportación OTLP)",
    "json_desconocido": "JSON Lines con campos desconocidos",
    "access_log": "access log de texto (Apache, Nginx o Tomcat)",
    "csv": "CSV con cabecera",
    "desconocido": "desconocido",
}

EXPECTED = ("JSON Lines del equipo (timestamp, method, endpoint en cada línea), OpenTelemetry, "
            "o, con --lector-universal, un access log de texto (common o combined), un CSV con cabecera "
            "o cualquier formato descrito con --mapa-campos")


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
    """El formato más frecuente entre los reconocidos, si son al menos la mitad de las líneas."""
    counts = {}
    for kind in kinds:
        if kind is not None:
            counts[kind] = counts.get(kind, 0) + 1
    if not counts:
        return None
    kind, count = max(counts.items(), key=lambda item: item[1])
    return kind if count * 2 >= len(kinds) else None


def _csv_header(lines):
    """Si la primera línea parece la cabecera de un CSV de peticiones, (separador, columnas); si no, None."""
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
        return {"formato": "desconocido", "detalle": "el fichero está vacío", "lector": None}

    # 1. JSON Lines (formato del equipo, OTel o desconocido)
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

    # 2. Access log de texto
    matches = [match_line(line) for line in lines]
    if sum(m is not None for m in matches) * 2 >= len(lines):
        matched = [m for m in matches if m is not None]
        combined = sum(m["agent"] is not None for m in matched) * 2 >= len(matched)
        duration = sum(m["duration"] is not None for m in matched) * 2 >= len(matched)
        detalle = f"{NAMES['access_log']}: {'combined' if combined else 'common'}, " \
                  f"{'con duración' if duration else 'sin duración'}"
        return {"formato": "access_log", "detalle": detalle, "lector": "access_log"}

    # 3. CSV con cabecera
    header = _csv_header(lines)
    if header is not None:
        separator, columns = header
        return {"formato": "csv", "detalle": f"{NAMES['csv']} (separador {separator!r}; {len(columns)} columnas)",
                "lector": "csv"}

    return {"formato": "desconocido", "detalle": NAMES["desconocido"], "lector": None}
