"""Universal reader: the only point through which the layer (main.py) reads the logs.

CONTRACT (what whoever uses the DataFrame returned by read_logs can take for granted):

- It ALWAYS carries all the columns of parse_logs (log_parser/parser.py, COLUMNS), with the
  same names, types and order that parse_logs returns: timestamp (UTC datetime), timestamp_kind,
  request_id, session_id, user_id, method, endpoint, path, query, headers (dict), status,
  duration_ms, request_size_bytes, response_size_bytes and body.
- And, also, at the end and in this order, two more columns:
    * client_ip  : str with the client IP, or None if the log does not carry it.
    * user_agent : str with the client User-Agent, or None if the log does not carry it.
  They are never NaN or an empty string: either a non-empty str, or None.
- The rows, their order and the rest of the values are exactly those of parse_logs: read_logs does not
  remove, add or reorder requests. If parse_logs gives an empty DataFrame, so does read_logs
  (with the contract columns).

Where client_ip and user_agent come from with the team's JSON format and with OpenTelemetry:
- user_agent: from the "user-agent" header (headers already normalised by headers.py).
- client_ip : parse_logs does not keep it, so with these formats it is None for now.
  The new readers (access log, CSV, field map) fill it in when the log carries it.
"""
from pathlib import Path

import pandas as pd

from log_parser.parser import COLUMNS, parse_logs

class LecturaError(Exception):
    """The log cannot be read (it does not exist, it is a directory, it is not text): message for people."""


# Columns the contract adds to those of parse_logs, in this order.
EXTRA_COLUMNS = ["client_ip", "user_agent"]

# All the columns of the DataFrame read_logs returns, in order.
CONTRACT_COLUMNS = list(COLUMNS.values()) + EXTRA_COLUMNS


def _clean_text(value):
    """non-empty str -> the str without surrounding spaces; anything else (None, NaN, '') -> None."""
    if isinstance(value, str):
        value = value.strip()
        if value:
            return value
    return None


def _user_agent_from_headers(headers):
    """The first "user-agent" header of the normalised headers, or None."""
    if not isinstance(headers, dict):
        return None
    values = headers.get("user-agent")
    if isinstance(values, list):
        for value in values:
            value = _clean_text(value)
            if value is not None:
                return value
        return None
    return _clean_text(values)


def ensure_contract(df):
    """Returns a copy of df with all the contract columns, in order.

    If df already carries client_ip or user_agent they are kept (cleaned: non-empty str or None).
    If it does not carry user_agent, it is taken from the "user-agent" header.
    """
    df = df.copy()
    for column in COLUMNS.values():
        if column not in df.columns:
            df[column] = None

    if "client_ip" in df.columns:
        ips = [_clean_text(value) for value in df["client_ip"]]
    else:
        ips = [None] * len(df)

    if "user_agent" in df.columns:
        agents = [_clean_text(value) for value in df["user_agent"]]
    else:
        agents = [None] * len(df)
    if "headers" in df.columns:
        agents = [agent if agent is not None else _user_agent_from_headers(headers)
                  for agent, headers in zip(agents, df["headers"])]

    # dtype object so that None stays None (and not NaN).
    df["client_ip"] = pd.Series(ips, index=df.index, dtype=object)
    df["user_agent"] = pd.Series(agents, index=df.index, dtype=object)
    return df[CONTRACT_COLUMNS]


def read_logs(log_file_path, universal=False, mapa_path=None):
    """Reads the log and returns the contract DataFrame (see the module docstring)."""
    return read_logs_report(log_file_path, universal, mapa_path)[0]


# --- Reading with a report (main.py's diagnostics, T-L) ---

# Below this many requests the plan is not very representative: a warning is given
FEW_REQUESTS = 50

# Diagnostics field -> DataFrame column
FOUND_FIELDS = {"sesion": "session_id", "usuario": "user_id", "ip": "client_ip", "user_agent": "user_agent",
                "duracion": "duration_ms", "estado": "status", "body": "body"}


def _count_lines(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return sum(1 for line in f if line.strip())


def _present(series):
    """How many values of the column are present: not None, not NaN, not an empty string."""
    return int(sum(1 for value in series
                   if value is not None and not (isinstance(value, float) and value != value)
                   and not (isinstance(value, str) and not value.strip())))


def found_fields(df):
    """{"sesion": n, "usuario": n, ...}: in how many requests each field appears."""
    return {name: (_present(df[column]) if column in df.columns else 0) for name, column in FOUND_FIELDS.items()}


def read_logs_report(log_file_path, universal=False, mapa_path=None):
    """Reads the log -> (contract DataFrame, lectura).

    Without universal (and without a map) it is read as today, with parse_logs. With universal=True, the reader comes from the
    detected format (detect.py): access log -> access_log.py, CSV -> csv_log.py, and an unknown
    format (or a CSV with odd columns) with the map in mapa_path -> mapeo.py. The team's format
    and OTel are still read with parse_logs.

    lectura: fichero, formato, detalle, lector, lector_universal, mapa, lineas, peticiones, descartadas,
    unidad_duracion, campos and esperado (what can be read). Raises mapeo.MapaError if the map is not valid.
    """
    from log_parser.detect import EXPECTED, detect_format

    path = Path(log_file_path)
    if not path.is_file():
        raise LecturaError(f"ERROR: {log_file_path} does not exist or is not a file.")
    try:
        detected = detect_format(log_file_path)
    except (OSError, UnicodeDecodeError) as error:
        raise LecturaError(f"ERROR: cannot read {log_file_path}: {error}") from None
    lectura = {"fichero": str(log_file_path), "formato": detected["formato"], "detalle": detected["detalle"],
               "lector": "parse_logs", "lector_universal": bool(universal or mapa_path),
               "mapa": str(mapa_path) if mapa_path else None, "unidad_duracion": None}
    info = None
    if universal or mapa_path:
        from log_parser.access_log import parse_access_log
        from log_parser.csv_log import parse_csv
        from log_parser.mapeo import load_mapa, read_with_mapa

        mapa = load_mapa(mapa_path) if mapa_path else None
        if mapa is not None and not (detected["lector"] in (None, "csv", "access_log") or mapa.get("formato")):
            lectura["mapa_ignorado"] = (f"the detected format ({detected['detalle']}) is read without a map; "
                                        "to use the map, add «formato: json» or «formato: csv»")
        if (mapa is not None and detected["lector"] == "access_log" and not mapa.get("formato")
                and set(mapa) - {"unidad_duracion"}):
            lectura["mapa_ignorado"] = ("in an access log only unidad_duracion is used; to read it with the "
                                        "map fields, add «formato: csv» or «formato: json»")
        if mapa is not None and (detected["lector"] in (None, "csv") or mapa.get("formato")):
            df, info = read_with_mapa(log_file_path, mapa, "json" if detected["formato"].startswith("json") else None)
            lectura["lector"] = "mapa"
        elif detected["lector"] == "access_log":
            df, info = parse_access_log(log_file_path, (mapa or {}).get("unidad_duracion"))
            lectura["lector"] = "access_log"
        elif detected["lector"] == "csv":
            df, info = parse_csv(log_file_path)
            lectura["lector"] = "csv"
            if info.get("faltan"):
                lectura["faltan"] = info["faltan"]
        if info is not None:
            lectura["unidad_duracion"] = info.get("unidad_duracion")
            lectura["unidad_adivinada"] = bool(info.get("unidad_duracion")) and not (mapa or {}).get("unidad_duracion")
            df = ensure_contract(df)

    if info is None:
        try:
            df = ensure_contract(parse_logs(log_file_path))
        except UnicodeDecodeError as error:
            raise LecturaError(f"ERROR: {log_file_path} is not UTF-8 text ({error}). "
                               "No plan has been written.") from None
        lines = _count_lines(log_file_path)
        info = {"lineas": lines,
                # an OTLP line carries many requests: there the discarded ones cannot be counted
                "descartadas": None if detected["formato"] == "otlp" else max(0, lines - len(df))}

    lectura.update({"lineas": info["lineas"], "peticiones": int(len(df)), "descartadas": info["descartadas"],
                    "campos": found_fields(df), "esperado": EXPECTED})
    return df, lectura


def empty_error(lectura):
    """The message when no request has been read."""
    text = (f"ERROR: no request has been read from {lectura['fichero']}.\n"
            f"  Detected format: {lectura['detalle']}.\n"
            f"  Non-empty lines: {lectura['lineas']}; discarded: {lectura['descartadas']}.\n"
            f"  Expected: {lectura['esperado']}.\n")
    if lectura.get("faltan"):
        text += f"  Required columns missing: {lectura['faltan']}; describe them with --mapa-campos.\n"
    if not lectura["lector_universal"] and lectura["formato"] in ("access_log", "csv"):
        text += "  This format is read with --lector-universal.\n"
    elif lectura["formato"] in ("desconocido", "json_desconocido"):
        text += "  Describe the fields with --mapa-campos <file> (example: samples/mapa_campos_ejemplo.yaml).\n"
    text += "  No plan has been written."
    return text


def few_warning(lectura):
    """The warning if few requests have been read (or None)."""
    if 0 < lectura["peticiones"] < FEW_REQUESTS:
        return (f"WARNING: only {lectura['peticiones']} requests read from {lectura['fichero']} "
                f"(fewer than {FEW_REQUESTS}): the plan will not be very representative.")
    return None


def describe_reading(lectura):
    """The reading diagnostics lines for main.py's output."""
    found = ", ".join(f"{name} {count}" for name, count in lectura["campos"].items())
    lines = [f"Diagnostics: format {lectura['detalle']}; reader {lectura['lector']}"
             f"{' (--lector-universal)' if lectura['lector_universal'] else ''}.",
             f"  {lectura['lineas']} lines, {lectura['peticiones']} requests read, "
             f"{lectura['descartadas'] if lectura['descartadas'] is not None else '?'} discarded.",
             f"  Fields found (requests that carry them): {found}."]
    if lectura.get("unidad_duracion"):
        guessed = (" (guessed: if it is not that one, set it with «unidad_duracion: ms|s|us» in --mapa-campos)"
                   if lectura.get("unidad_adivinada") else "")
        lines.append(f"  Duration read in {lectura['unidad_duracion']}, converted to ms{guessed}.")
    if lectura.get("mapa_ignorado"):
        lines.append(f"  WARNING: field map not used: {lectura['mapa_ignorado']}.")
    return lines


def no_states_error(lectura):
    """The message when there are requests but no state to model (e.g. all of them are session ones)."""
    return (f"ERROR: {lectura['peticiones']} requests were read from {lectura['fichero']}, but none is "
            "left to model (0 states in the Markov chain): with --session, they were all login "
            "requests. No plan has been written.")


def improvement(applied, changes, reason):
    """An entry of the improvements diagnostics."""
    return {"aplicada": bool(applied), "cambia_el_plan": bool(changes), "motivo": reason}


def describe_improvements(mejoras):
    """The improvements diagnostics line: "groups: no, the log has no sessions; ..." (the keys of `mejoras` stay as in the .ai.json)."""
    parts = []
    for name, entry in mejoras.items():
        state = "yes" if entry["aplicada"] else "no"
        effect = "" if not entry["aplicada"] else (", changes the plan" if entry["cambia_el_plan"] else ", no effect")
        parts.append(f"{ {'grupos': 'groups'}.get(name, name)}: {state}{effect} ({entry['motivo']})")
    return "Improvements diagnostics: " + "; ".join(parts) + "."


def improvements_report(opts, df_logs, endpoints, groups_report, visit_groups, body_rules, dto_replaced, curve,
                        path_params):
    """{"grupos": ..., "bodies": ..., "habitual": ...}: whether each improvement has been applied, whether it has changed the plan
    and why (what IA-30 asks for the "AI layer" line, without changing that line).

    "Changes the plan" is measured with what main.py already has, against what would have come out without the improvement:
    groups -> there is more than one group; bodies -> there are rules, DTO bodies or the 2xx filter changes some body;
    habitual -> there is an hourly curve or the 2xx filter changes some path {id}.
    """
    from traffic_model.payloads import build_body_models, build_path_params

    def off_reason(flag):
        return "turned off with --sin-ia" if opts.sin_ia else f"turned off with --no-{flag.replace('_', '-')}"

    has_logs = df_logs is not None and len(df_logs) > 0

    # Visit groups
    if not opts.visit_groups:
        grupos = improvement(False, False, off_reason("visit_groups"))
    elif visit_groups:
        grupos = improvement(True, True, f"{len(visit_groups)} visit groups")
    else:
        reason = (groups_report or {}).get("one_group") or "a single group comes out"
        grupos = improvement(True, False, reason if has_logs else "without --logs there are no sessions to group")

    # Realistic bodies
    if not opts.realistic_bodies:
        reason = off_reason("realistic_bodies")
        if not opts.logs and not opts.sin_ia:
            reason = "off: with the .jar alone it makes the plan worse"
        bodies = improvement(False, False, reason)
    else:
        filtered = has_logs and (build_body_models(df_logs, endpoints, only_2xx=True)
                                 != build_body_models(df_logs, endpoints, only_2xx=False))
        changes = bool(body_rules) or bool(dto_replaced) or filtered
        if changes:
            reason = (f"rules in {len(body_rules or {})} requests, {len(dto_replaced or [])} bodies from the DTO"
                      f"{', 2xx filter' if filtered else ''}")
        elif has_logs and not df_logs["body"].map(lambda b: isinstance(b, dict) and bool(b)).any():
            reason = "the log has no bodies"
        else:
            reason = "there is nothing to fix in the bodies"
        bodies = improvement(True, changes, reason)

    # Usual traffic
    if not opts.habitual_traffic:
        habitual = improvement(False, False, off_reason("habitual_traffic"))
    else:
        filtered = has_logs and path_params != build_path_params(df_logs, only_2xx=False)
        changes = curve is not None or filtered
        if curve is not None:
            reason = f"hourly curve of {len(curve['values'])} slots (turned on with -Jcurva_horaria=1)"
        elif has_logs:
            reason = "no curve: the log has no sessions"
        else:
            reason = "no curve: there is no --logs"
        if filtered:
            reason += "; path {id}s only from 2xx responses"
        habitual = improvement(True, changes, reason)

    return {"grupos": grupos, "bodies": bodies, "habitual": habitual}


def add_to_side_file(side_file, diagnostico):
    """Adds "diagnostico" to the <plan>.jmx.ai.json that --habitual-traffic has already written."""
    import json
    from pathlib import Path

    path = Path(side_file)
    content = json.loads(path.read_text(encoding="utf-8"))
    content["diagnostico"] = diagnostico
    path.write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
