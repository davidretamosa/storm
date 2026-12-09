"""Access log de texto de Apache, Nginx o Tomcat (solo con --lector-universal).

Formatos que entiende, una petición por línea:
    common   : 10.0.0.1 - juan [28/Oct/2026:19:23:56 +0000] "GET /api/accounts/1 HTTP/1.1" 200 71
    combined : common + "referer" "user-agent"
    y en los dos, opcionalmente, la duración al final: %D (micro o milisegundos) o %T (segundos).
También: el vhost delante (vhost_combined de Apache: "example.com:80 10.0.0.1 ..."), campos entre
comillas de más después del user-agent ("$http_x_forwarded_for" del formato main de Nginx), comillas
escapadas (\\") dentro de los campos y la hora con fracciones de segundo ([28/Oct/2026:19:23:56.123 +0000]).

Lo que no trae el formato (sesión, body, endpoint) queda a None; el endpoint se saca de la ruta
cambiando los identificadores por {id} (tabla.template_path). La IP va a client_ip y el
user-agent a user_agent (el contrato de universal.py). El usuario (%u) va a user_id si no es "-".
"""
import re
from datetime import datetime

from log_parser.tabla import base_row, template_path, to_frame, to_ms

_QUOTED = r'"(?:[^"\\]|\\.)*"'
_LINE = re.compile(
    r'^(?:(?P<vhost>[^\s\[]+:\d+) )?'
    r'(?P<ip>\S+) (?P<ident>\S+) (?P<user>\S+) \[(?P<time>[^\]]+)\] '
    r'"(?P<request>(?:[^"\\]|\\.)*)" (?P<status>\d{3}|-) (?P<bytes>\d+|-)'
    r'(?: "(?P<referer>(?:[^"\\]|\\.)*)" "(?P<agent>(?:[^"\\]|\\.)*)"(?: ' + _QUOTED + r')*)?'
    r'(?: (?P<duration>\d+(?:\.\d+)?))?\s*$'
)


def match_line(line):
    """Los campos de una línea de access log, o None si no lo es."""
    match = _LINE.match(line.strip())
    if match is None:
        return None
    fields = match.groupdict()
    parts = fields["request"].split()
    if len(parts) < 2:
        return None
    fields["method"], fields["path"] = parts[0], parts[1]
    return fields


def _iso(text):
    """'28/Oct/2026:19:23:56 +0000' -> ISO 8601, o None."""
    for fmt in ("%d/%b/%Y:%H:%M:%S %z", "%d/%b/%Y:%H:%M:%S.%f %z"):
        try:
            return datetime.strptime(text, fmt).isoformat()
        except ValueError:
            pass
    return None


def _dash(value):
    return None if value in (None, "-", "") else value


def parse_access_log(log_file_path, duration_unit=None):
    """Lee el access log -> (DataFrame del contrato, {"lineas", "descartadas", "unidad_duracion"})."""
    rows, durations, lines, discarded = [], [], 0, 0
    with open(log_file_path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if not line.strip():
                continue
            lines += 1
            fields = match_line(line)
            timestamp = _iso(fields["time"]) if fields else None
            if fields is None or timestamp is None:
                discarded += 1
                continue
            row = base_row()
            path = fields["path"]
            row["timestamp"] = timestamp
            # %t es la hora en que llega la petición (Apache, Tomcat)
            row["timestamp_kind"] = "start"
            row["method"] = fields["method"].upper()
            row["path"], _, query = path.partition("?")
            row["query"] = query or None
            row["endpoint"] = template_path(path)
            row["status"] = _dash(fields["status"])
            row["response_size_bytes"] = _dash(fields["bytes"])
            row["user_id"] = _dash(fields["user"])
            row["client_ip"] = _dash(fields["ip"])
            row["user_agent"] = _dash(fields["agent"].replace('\\"', '"') if fields["agent"] else None)
            rows.append(row)
            durations.append(fields["duration"])
    durations_ms, unit = to_ms(durations, duration_unit)
    for row, duration in zip(rows, durations_ms):
        row["duration_ms"] = duration
    if not any(d is not None for d in durations):
        unit = None
    df = to_frame(rows)
    discarded += len(rows) - len(df)
    return df, {"lineas": lines, "descartadas": discarded, "unidad_duracion": unit}
