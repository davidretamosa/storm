"""Text access log from Apache, Nginx or Tomcat (only with --lector-universal).

Formats it understands, one request per line:
    common   : 10.0.0.1 - juan [28/Oct/2026:19:23:56 +0000] "GET /api/accounts/1 HTTP/1.1" 200 71
    combined : common + "referer" "user-agent"
    and in both, optionally, the duration at the end: %D (micro or milliseconds) or %T (seconds).
Also: the vhost in front (Apache's vhost_combined: "example.com:80 10.0.0.1 ..."), extra quoted
fields after the user-agent ("$http_x_forwarded_for" of Nginx's main format), escaped
quotes (\\") inside the fields and the time with fractions of a second ([28/Oct/2026:19:23:56.123 +0000]).

What the format does not carry (session, body, endpoint) is left as None; the endpoint is taken from the path
replacing the identifiers with {id} (tabla.template_path). The IP goes to client_ip and the
user-agent to user_agent (the contract of universal.py). The user (%u) goes to user_id if it is not "-".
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
    """The fields of an access log line, or None if it is not one."""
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
    """Reads the access log -> (contract DataFrame, {"lineas", "descartadas", "unidad_duracion"})."""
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
            # %t is the time the request arrives (Apache, Tomcat)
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
