"""El mapa de campos (--mapa-campos <fichero .yaml o .json>): cómo leer un log de formato desconocido.

Dice qué columna (CSV) o qué campo (JSON Lines) es cada dato, sin tocar el código. Ejemplo documentado:
samples/mapa_campos_ejemplo.yaml. Claves (todas opcionales salvo timestamp, metodo y ruta):

    formato            csv | json           (si no se dice, se detecta)
    separador          el separador del CSV (si no se dice, se detecta)
    timestamp          columna/campo con la fecha y hora de la petición          (obligatoria)
    formato_timestamp  formato strptime de esa fecha, p. ej. "%d/%m/%Y %H:%M:%S" (si no, ISO 8601 o epoch)
    metodo             columna/campo con el método HTTP                          (obligatoria)
    ruta               columna/campo con la ruta (/api/accounts/3?x=1)           (obligatoria)
    endpoint           columna/campo con la plantilla (/api/accounts/{id}); si no, sale de la ruta
    estado             código de respuesta HTTP
    duracion           duración de la petición
    unidad_duracion    ms | s | us (si no se dice, se adivina)
    sesion             identificador de sesión
    usuario            identificador de usuario
    ip                 IP del cliente
    user_agent         User-Agent del cliente

Con un access log de texto (que ya se lee solo con --lector-universal) basta un mapa con
unidad_duracion para fijar la unidad de la duración: las obligatorias solo hacen falta cuando el
mapa es el que lee el log (CSV o JSON).

En JSON, un campo anidado se escribe con puntos ("request.method"); si existe una clave con el punto
literal ("http.method") se usa esa primero.

El fichero puede ser JSON o un YAML sencillo (una "clave: valor" por línea, con # comentarios). Si está
instalado PyYAML se usa; si no, se lee ese YAML sencillo sin dependencias.
"""
import csv
import json
from datetime import datetime, timezone
from pathlib import Path

from log_parser.tabla import base_row, template_path, to_frame, to_ms

# Clave del mapa -> columna del DataFrame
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

# Nombres de columna habituales (en minúsculas) para un CSV sin mapa: clave del mapa -> alias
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
    """El mapa de campos no vale (fichero ilegible, claves desconocidas o faltan las obligatorias)."""


def _simple_yaml(text):
    result = {}
    for number, line in enumerate(text.splitlines(), 1):
        line = line.split(" #", 1)[0].strip() if not line.lstrip().startswith("#") else ""
        if not line:
            continue
        key, sep, value = line.partition(":")
        if not sep:
            raise MapaError(f"línea {number}: se esperaba «clave: valor»")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        result[key.strip()] = value
    return result


def load_mapa(path):
    """Lee y valida el mapa -> dict con las claves de FIELDS y OPTIONS."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise MapaError(f"no se puede leer {path}: {error}") from None
    if Path(path).suffix.lower() == ".json":
        try:
            mapa = json.loads(text)
        except ValueError as error:
            raise MapaError(f"{path} no es JSON válido: {error}") from None
    else:
        try:
            import yaml
            mapa = yaml.safe_load(text)
        except ImportError:
            mapa = _simple_yaml(text)
    if not isinstance(mapa, dict):
        raise MapaError(f"{path}: el mapa tiene que ser un diccionario «clave: valor»")
    unknown = set(mapa) - set(FIELDS) - OPTIONS
    if unknown:
        raise MapaError(f"{path}: claves desconocidas {sorted(unknown)}; válidas: {sorted(set(FIELDS) | OPTIONS)}")
    if mapa.get("formato") not in (None, "csv", "json"):
        raise MapaError(f"{path}: formato tiene que ser csv o json")
    if mapa.get("unidad_duracion") not in (None, "ms", "s", "us"):
        raise MapaError(f"{path}: unidad_duracion tiene que ser ms, s o us")
    return {key: (str(value) if key in FIELDS else value) for key, value in mapa.items()}


def check_required(mapa, path="el mapa"):
    """Las claves obligatorias, cuando el mapa es el que lee el log."""
    missing = [key for key in REQUIRED if not mapa.get(key)]
    if missing:
        raise MapaError(f"{path}: faltan las claves obligatorias {missing}")


def guess_mapa(columns):
    """Mapa por nombres habituales para un CSV sin --mapa-campos (o None si faltan las obligatorias)."""
    lower = {name.strip().lower(): name for name in columns}
    mapa = {}
    for key, aliases in ALIASES.items():
        for alias in aliases:
            if alias in lower:
                mapa[key] = lower[alias]
                break
    return mapa if all(key in mapa for key in REQUIRED) else None


def _timestamp(value, fmt):
    """Fecha del log -> ISO 8601 en UTC (o None). Acepta strptime, ISO 8601 o epoch (s, ms, us o ns)."""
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
    """entry[key], o el campo anidado con puntos, o None."""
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
    """Registros (dicts de CSV o JSON) + mapa -> (filas del contrato, descartadas, unidad de la duración)."""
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
    """Las filas de un CSV con cabecera como dicts, y las columnas."""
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
    """Las líneas JSON del fichero (las que no lo son, None) y cuántas líneas no vacías hay."""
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
    """Lee el log con el mapa -> (DataFrame del contrato, {"lineas", "descartadas", "unidad_duracion"})."""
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
