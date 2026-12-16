"""The field map (--mapa-campos <.yaml or .json file>): how to read a log in an unknown format.

It says which column (CSV) or which field (JSON Lines) is each piece of data, without touching the code. Documented example:
samples/mapa_campos_ejemplo.yaml. Keys (all optional except timestamp, metodo and ruta):

    formato            csv | json           (if not given, it is detected)
    separador          the CSV separator (if not given, it is detected)
    timestamp          column/field with the date and time of the request       (required)
    formato_timestamp  strptime format of that date, e.g. "%d/%m/%Y %H:%M:%S" (otherwise, ISO 8601 or epoch)
    metodo             column/field with the HTTP method                         (required)
    ruta               column/field with the path (/api/accounts/3?x=1)          (required)
    endpoint           column/field with the template (/api/accounts/{id}); otherwise, it comes from the path
    estado             HTTP response code
    duracion           duration of the request
    unidad_duracion    ms | s | us (if not given, it is guessed)
    sesion             session identifier
    usuario            user identifier
    ip                 client IP
    user_agent         client User-Agent

With a text access log (which is already read only with --lector-universal) a map with
unidad_duracion is enough to fix the duration unit: the required keys are only needed when the
map is what reads the log (CSV or JSON).

In JSON, a nested field is written with dots ("request.method"); if there is a key with the literal
dot ("http.method") that one is used first.

The file can be JSON or a simple YAML (one "key: value" per line, with # comments). If
PyYAML is installed it is used; otherwise, that simple YAML is read without dependencies.
"""
import csv
import json
from datetime import datetime, timezone
from pathlib import Path

from log_parser.tabla import base_row, template_path, to_frame, to_ms

# Map key -> DataFrame column
FIELDS = {
    "timestamp": "timestamp",
    "metodo": "method",
    "ruta": "path",
    "endpoint": "endpoint",
    "estado": "status",
    "duracion": "duration_ms",
    "sesion": "session_id",
    "usuario": "user_id",
    "ip": "client_ip",
    "user_agent": "user_agent",
}
OPTIONS = {"formato", "separador", "formato_timestamp", "unidad_duracion"}
REQUIRED = ("timestamp", "metodo", "ruta")

# Usual column names (in lowercase) for a CSV without a map: map key -> aliases
ALIASES = {
    "timestamp": ["timestamp", "time", "datetime", "date", "fecha", "@timestamp", "ts"],
    "metodo": ["method", "http_method", "verb", "metodo", "método"],
    "ruta": ["path", "url", "uri", "request_uri", "ruta", "url.path"],
    "endpoint": ["endpoint", "route", "http.route", "plantilla"],
    "estado": ["status", "status_code", "code", "estado", "http_status"],
    "duracion": ["duration_ms", "duration", "elapsed", "elapsed_ms", "latency", "latency_ms",
                 "response_time", "duracion", "duración"],
    "sesion": ["session_id", "sessionid", "session", "sesion", "sesión"],
    "usuario": ["user_id", "userid", "user", "usuario"],
    "ip": ["client_ip", "ip", "remote_addr", "remote_ip", "clientip"],
    "user_agent": ["user_agent", "useragent", "user-agent", "agent"],
}


class MapaError(ValueError):
    """The field map is not valid (unreadable file, unknown keys or missing required ones)."""


def _simple_yaml(text):
    result = {}
    for number, line in enumerate(text.splitlines(), 1):
        line = line.split(" #", 1)[0].strip() if not line.lstrip().startswith("#") else ""
        if not line:
            continue
        key, sep, value = line.partition(":")
        if not sep:
            raise MapaError(f"line {number}: expected «key: value»")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        result[key.strip()] = value
    return result


def load_mapa(path):
    """Reads and validates the map -> dict with the keys of FIELDS and OPTIONS."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise MapaError(f"cannot read {path}: {error}") from None
    if Path(path).suffix.lower() == ".json":
        try:
            mapa = json.loads(text)
        except ValueError as error:
            raise MapaError(f"{path} is not valid JSON: {error}") from None
    else:
        try:
            import yaml
            mapa = yaml.safe_load(text)
        except ImportError:
            mapa = _simple_yaml(text)
    if not isinstance(mapa, dict):
        raise MapaError(f"{path}: the map has to be a «key: value» dictionary")
    unknown = set(mapa) - set(FIELDS) - OPTIONS
    if unknown:
        raise MapaError(f"{path}: unknown keys {sorted(unknown)}; valid: {sorted(set(FIELDS) | OPTIONS)}")
    if mapa.get("formato") not in (None, "csv", "json"):
        raise MapaError(f"{path}: formato has to be csv or json")
    if mapa.get("unidad_duracion") not in (None, "ms", "s", "us"):
        raise MapaError(f"{path}: unidad_duracion has to be ms, s or us")
    return {key: (str(value) if key in FIELDS else value) for key, value in mapa.items()}


def check_required(mapa, path="the map"):
    """The required keys, when the map is what reads the log."""
    missing = [key for key in REQUIRED if not mapa.get(key)]
    if missing:
        raise MapaError(f"{path}: the required keys {missing} are missing")


def guess_mapa(columns):
    """Map by usual names for a CSV without --mapa-campos (or None if the required ones are missing)."""
    lower = {name.strip().lower(): name for name in columns}
    mapa = {}
    for key, aliases in ALIASES.items():
        for alias in aliases:
            if alias in lower:
                mapa[key] = lower[alias]
                break
    return mapa if all(key in mapa for key in REQUIRED) else None


def _timestamp(value, fmt):
    """Log date -> ISO 8601 in UTC (or None). It accepts strptime, ISO 8601 or epoch (s, ms, us or ns)."""
    if value is None or value == "":
        return None
    text = str(value).strip()
    if fmt:
        try:
            parsed = datetime.strptime(text, fmt)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.isoformat()
    try:
        number = float(text)
    except ValueError:
        return text
    for limit, divisor in ((1e17, 1e9), (1e14, 1e6), (1e11, 1e3), (0, 1)):
        if abs(number) >= limit:
            try:
                return datetime.fromtimestamp(number / divisor, tz=timezone.utc).isoformat()
            except (OverflowError, OSError, ValueError):
                return None
    return None


def _get(entry, key):
    """entry[key], or the nested field with dots, or None."""
    if key in entry:
        return entry[key]
    value = entry
    for part in key.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def _text(value):
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def rows_from_records(records, mapa):
    """Records (CSV or JSON dicts) + map -> (contract rows, discarded, duration unit)."""
    rows, durations, discarded = [], [], 0
    for record in records:
        if not isinstance(record, dict):
            discarded += 1
            continue
        values = {key: _get(record, mapa[key]) for key in FIELDS if mapa.get(key)}
        method, path = _text(values.get("metodo")), _text(values.get("ruta"))
        timestamp = _timestamp(values.get("timestamp"), mapa.get("formato_timestamp"))
        if not method or not path or not timestamp:
            discarded += 1
            continue
        row = base_row()
        row["timestamp"] = timestamp
        row["timestamp_kind"] = "unknown"
        row["method"] = method.upper()
        row["path"], _, query = path.partition("?")
        row["query"] = query or None
        endpoint = _text(values.get("endpoint"))
        row["endpoint"] = endpoint.split("?", 1)[0] if endpoint else template_path(path)
        row["status"] = values.get("estado")
        for key in ("sesion", "usuario", "ip", "user_agent"):
            row[FIELDS[key]] = _text(values.get(key))
        rows.append(row)
        durations.append(values.get("duracion"))
    durations_ms, unit = to_ms([None if d is None else str(d) for d in durations], mapa.get("unidad_duracion"))
    for row, duration in zip(rows, durations_ms):
        row["duration_ms"] = duration
    if not any(d is not None for d in durations):
        unit = None
    return rows, discarded, unit


def read_csv_records(path, separator=None):
    """The rows of a CSV with a header as dicts, and the columns."""
    with open(path, encoding="utf-8", errors="replace", newline="") as f:
        sample = f.read(64 * 1024)
        f.seek(0)
        if separator is None:
            try:
                separator = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
            except csv.Error:
                separator = ","
        reader = csv.DictReader(f, delimiter=separator)
        return list(reader), list(reader.fieldnames or [])


def read_json_records(path):
    """The JSON lines of the file (those that are not, None) and how many non-empty lines there are."""
    records = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if not line.strip():
                continue
            try:
                records.append(json.loads(line))
            except ValueError:
                records.append(None)
    return records


def read_with_mapa(path, mapa, formato=None):
    """Reads the log with the map -> (contract DataFrame, {"lineas", "descartadas", "unidad_duracion"})."""
    check_required(mapa)
    formato = mapa.get("formato") or formato or "csv"
    if formato == "json":
        records = read_json_records(path)
    else:
        records, _ = read_csv_records(path, mapa.get("separador"))
    rows, discarded, unit = rows_from_records(records, mapa)
    df = to_frame(rows)
    discarded += len(rows) - len(df)
    return df, {"lineas": len(records), "descartadas": discarded, "unidad_duracion": unit}
