"""Lector universal: el único punto por el que la capa (main.py) lee los logs.

CONTRATO (lo que puede dar por hecho quien use el DataFrame que devuelve read_logs):

- Lleva SIEMPRE todas las columnas de parse_logs (log_parser/parser.py, COLUMNS), con los
  mismos nombres, tipos y orden que devuelve parse_logs: timestamp (datetime UTC), timestamp_kind,
  request_id, session_id, user_id, method, endpoint, path, query, headers (dict), status,
  duration_ms, request_size_bytes, response_size_bytes y body.
- Y, además, al final y en este orden, dos columnas más:
    * client_ip  : str con la IP del cliente, o None si el log no la trae.
    * user_agent : str con el User-Agent del cliente, o None si el log no lo trae.
  Nunca son NaN ni cadena vacía: o un str no vacío, o None.
- Las filas, su orden y el resto de valores son exactamente los de parse_logs: read_logs no
  quita, añade ni reordena peticiones. Si parse_logs da un DataFrame vacío, read_logs también
  (con las columnas del contrato).

De dónde salen client_ip y user_agent con el formato JSON del equipo y con OpenTelemetry:
- user_agent: de la cabecera "user-agent" (headers ya normalizadas por headers.py).
- client_ip : parse_logs no la conserva, así que con estos formatos de momento es None.
  Los lectores nuevos (access log, CSV, mapa de campos) la rellenan cuando el log la trae.
"""
from pathlib import Path

import pandas as pd

from log_parser.parser import COLUMNS, parse_logs

class LecturaError(Exception):
    """El log no se puede leer (no existe, es un directorio, no es texto): mensaje para personas."""


# Columnas que añade el contrato a las de parse_logs, en este orden.
EXTRA_COLUMNS = ["client_ip", "user_agent"]

# Todas las columnas del DataFrame que devuelve read_logs, en orden.
CONTRACT_COLUMNS = list(COLUMNS.values()) + EXTRA_COLUMNS


def _clean_text(value):
    """str no vacío -> el str sin espacios alrededor; cualquier otra cosa (None, NaN, '') -> None."""
    if isinstance(value, str):
        value = value.strip()
        if value:
            return value
    return None


def _user_agent_from_headers(headers):
    """La primera cabecera "user-agent" de las headers normalizadas, o None."""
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
    """Devuelve una copia de df con todas las columnas del contrato, en orden.

    Si df ya trae client_ip o user_agent se respetan (limpias: str no vacío o None).
    Si no trae user_agent, se saca de la cabecera "user-agent".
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

    # dtype object para que None siga siendo None (y no NaN).
    df["client_ip"] = pd.Series(ips, index=df.index, dtype=object)
    df["user_agent"] = pd.Series(agents, index=df.index, dtype=object)
    return df[CONTRACT_COLUMNS]


def read_logs(log_file_path, universal=False, mapa_path=None):
    """Lee el log y devuelve el DataFrame del contrato (ver el docstring del módulo)."""
    return read_logs_report(log_file_path, universal, mapa_path)[0]


# --- Lectura con informe (el diagnóstico de main.py, T-L) ---

# Por debajo de tantas peticiones el plan es poco representativo: se avisa
FEW_REQUESTS = 50

# Campo del diagnóstico -> columna del DataFrame
FOUND_FIELDS = {"sesion": "session_id", "usuario": "user_id", "ip": "client_ip", "user_agent": "user_agent",
                "duracion": "duration_ms", "estado": "status", "body": "body"}


def _count_lines(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return sum(1 for line in f if line.strip())


def _present(series):
    """Cuántos valores de la columna están: ni None, ni NaN, ni cadena vacía."""
    return int(sum(1 for value in series
                   if value is not None and not (isinstance(value, float) and value != value)
                   and not (isinstance(value, str) and not value.strip())))


def found_fields(df):
    """{"sesion": n, "usuario": n, ...}: en cuántas peticiones aparece cada campo."""
    return {name: (_present(df[column]) if column in df.columns else 0) for name, column in FOUND_FIELDS.items()}


def read_logs_report(log_file_path, universal=False, mapa_path=None):
    """Lee el log -> (DataFrame del contrato, lectura).

    Sin universal (y sin mapa) se lee como hoy, con parse_logs. Con universal=True, el lector sale del
    formato detectado (detect.py): access log -> access_log.py, CSV -> csv_log.py, y un formato
    desconocido (o un CSV de columnas raras) con el mapa de mapa_path -> mapeo.py. El formato del equipo
    y OTel se siguen leyendo con parse_logs.

    lectura: fichero, formato, detalle, lector, lector_universal, mapa, lineas, peticiones, descartadas,
    unidad_duracion, campos y esperado (lo que se puede leer). Lanza mapeo.MapaError si el mapa no vale.
    """
    from log_parser.detect import EXPECTED, detect_format

    path = Path(log_file_path)
    if not path.is_file():
        raise LecturaError(f"ERROR: {log_file_path} no existe o no es un fichero.")
    try:
        detected = detect_format(log_file_path)
    except (OSError, UnicodeDecodeError) as error:
        raise LecturaError(f"ERROR: no se puede leer {log_file_path}: {error}") from None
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
            lectura["mapa_ignorado"] = (f"el formato detectado ({detected['detalle']}) se lee sin mapa; "
                                        "para usar el mapa, añade «formato: json» o «formato: csv»")
        if (mapa is not None and detected["lector"] == "access_log" and not mapa.get("formato")
                and set(mapa) - {"unidad_duracion"}):
            lectura["mapa_ignorado"] = ("en un access log solo se usa unidad_duracion; para leerlo con los "
                                        "campos del mapa, añade «formato: csv» o «formato: json»")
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
            raise LecturaError(f"ERROR: {log_file_path} no es texto UTF-8 ({error}). "
                               "No se ha escrito ningún plan.") from None
        lines = _count_lines(log_file_path)
        info = {"lineas": lines,
                # una línea OTLP lleva muchas peticiones: ahí no se pueden contar las descartadas
                "descartadas": None if detected["formato"] == "otlp" else max(0, lines - len(df))}

    lectura.update({"lineas": info["lineas"], "peticiones": int(len(df)), "descartadas": info["descartadas"],
                    "campos": found_fields(df), "esperado": EXPECTED})
    return df, lectura


def empty_error(lectura):
    """El mensaje (en castellano) cuando no se ha leído ninguna petición."""
    text = (f"ERROR: no se ha leído ninguna petición de {lectura['fichero']}.\n"
            f"  Formato detectado: {lectura['detalle']}.\n"
            f"  Líneas no vacías: {lectura['lineas']}; descartadas: {lectura['descartadas']}.\n"
            f"  Se esperaba: {lectura['esperado']}.\n")
    if lectura.get("faltan"):
        text += f"  Faltan columnas obligatorias: {lectura['faltan']}; descríbelas con --mapa-campos.\n"
    if not lectura["lector_universal"] and lectura["formato"] in ("access_log", "csv"):
        text += "  Este formato se lee con --lector-universal.\n"
    elif lectura["formato"] in ("desconocido", "json_desconocido"):
        text += "  Describe los campos con --mapa-campos <fichero> (ejemplo: samples/mapa_campos_ejemplo.yaml).\n"
    text += "  No se ha escrito ningún plan."
    return text


def few_warning(lectura):
    """El aviso si se han leído pocas peticiones (o None)."""
    if 0 < lectura["peticiones"] < FEW_REQUESTS:
        return (f"AVISO: solo {lectura['peticiones']} peticiones leídas de {lectura['fichero']} "
                f"(menos de {FEW_REQUESTS}): el plan será poco representativo.")
    return None


def describe_reading(lectura):
    """Las líneas del diagnóstico de lectura para la salida de main.py."""
    found = ", ".join(f"{name} {count}" for name, count in lectura["campos"].items())
    lines = [f"Diagnóstico: formato {lectura['detalle']}; lector {lectura['lector']}"
             f"{' (--lector-universal)' if lectura['lector_universal'] else ''}.",
             f"  {lectura['lineas']} líneas, {lectura['peticiones']} peticiones leídas, "
             f"{lectura['descartadas'] if lectura['descartadas'] is not None else '?'} descartadas.",
             f"  Campos encontrados (peticiones que los traen): {found}."]
    if lectura.get("unidad_duracion"):
        guessed = (" (adivinada: si no es esa, fíjala con «unidad_duracion: ms|s|us» en --mapa-campos)"
                   if lectura.get("unidad_adivinada") else "")
        lines.append(f"  Duración leída en {lectura['unidad_duracion']}, pasada a ms{guessed}.")
    if lectura.get("mapa_ignorado"):
        lines.append(f"  AVISO: mapa de campos no usado: {lectura['mapa_ignorado']}.")
    return lines


def no_states_error(lectura):
    """El mensaje cuando hay peticiones pero ningún estado que modelar (p. ej. todas son de sesión)."""
    return (f"ERROR: de {lectura['fichero']} se han leído {lectura['peticiones']} peticiones, pero no queda "
            "ninguna para modelar (0 estados en la cadena de Markov): con --session, todas eran del inicio "
            "de sesión. No se ha escrito ningún plan.")


def improvement(applied, changes, reason):
    """Una entrada del diagnóstico de mejoras."""
    return {"aplicada": bool(applied), "cambia_el_plan": bool(changes), "motivo": reason}


def describe_improvements(mejoras):
    """La línea del diagnóstico de mejoras: «grupos: no, el log no tiene sesiones; ...»."""
    parts = []
    for name, entry in mejoras.items():
        state = "sí" if entry["aplicada"] else "no"
        effect = "" if not entry["aplicada"] else (", cambia el plan" if entry["cambia_el_plan"] else ", sin efecto")
        parts.append(f"{name}: {state}{effect} ({entry['motivo']})")
    return "Diagnóstico de mejoras: " + "; ".join(parts) + "."


def improvements_report(opts, df_logs, endpoints, groups_report, visit_groups, body_rules, dto_replaced, curve,
                        path_params):
    """{"grupos": ..., "bodies": ..., "habitual": ...}: si cada mejora se ha aplicado, si ha cambiado el plan
    y por qué (lo que IA-30 pide para la línea «Capa de IA», sin cambiar esa línea).

    «Cambia el plan» se mide con lo que main.py ya tiene, contra lo que habría salido sin la mejora:
    grupos -> hay más de un grupo; bodies -> hay reglas, bodies del DTO o el filtro 2xx cambia algún body;
    habitual -> hay curva horaria o el filtro 2xx cambia algún {id} de las rutas.
    """
    from traffic_model.payloads import build_body_models, build_path_params

    def off_reason(flag):
        return "apagada con --sin-ia" if opts.sin_ia else f"apagada con --no-{flag.replace('_', '-')}"

    has_logs = df_logs is not None and len(df_logs) > 0

    # Grupos de visita
    if not opts.visit_groups:
        grupos = improvement(False, False, off_reason("visit_groups"))
    elif visit_groups:
        grupos = improvement(True, True, f"{len(visit_groups)} grupos de visita")
    else:
        reason = (groups_report or {}).get("one_group") or "sale un solo grupo"
        grupos = improvement(True, False, reason if has_logs else "sin --logs no hay sesiones que agrupar")

    # Bodies realistas
    if not opts.realistic_bodies:
        reason = off_reason("realistic_bodies")
        if not opts.logs and not opts.sin_ia:
            reason = "apagada: con el .jar solo empeora el plan"
        bodies = improvement(False, False, reason)
    else:
        filtered = has_logs and (build_body_models(df_logs, endpoints, only_2xx=True)
                                 != build_body_models(df_logs, endpoints, only_2xx=False))
        changes = bool(body_rules) or bool(dto_replaced) or filtered
        if changes:
            reason = (f"reglas en {len(body_rules or {})} peticiones, {len(dto_replaced or [])} bodies del DTO"
                      f"{', filtro 2xx' if filtered else ''}")
        elif has_logs and not df_logs["body"].map(lambda b: isinstance(b, dict) and bool(b)).any():
            reason = "el log no tiene bodies"
        else:
            reason = "no hay nada que corregir en los bodies"
        bodies = improvement(True, changes, reason)

    # Tráfico habitual
    if not opts.habitual_traffic:
        habitual = improvement(False, False, off_reason("habitual_traffic"))
    else:
        filtered = has_logs and path_params != build_path_params(df_logs, only_2xx=False)
        changes = curve is not None or filtered
        if curve is not None:
            reason = f"curva horaria de {len(curve['values'])} franjas (se enciende con -Jcurva_horaria=1)"
        elif has_logs:
            reason = "sin curva: el log no tiene sesiones"
        else:
            reason = "sin curva: no hay --logs"
        if filtered:
            reason += "; {id} de las rutas solo de respuestas 2xx"
        habitual = improvement(True, changes, reason)

    return {"grupos": grupos, "bodies": bodies, "habitual": habitual}


def add_to_side_file(side_file, diagnostico):
    """Añade "diagnostico" al <plan>.jmx.ai.json que ya ha escrito --habitual-traffic."""
    import json
    from pathlib import Path

    path = Path(side_file)
    content = json.loads(path.read_text(encoding="utf-8"))
    content["diagnostico"] = diagnostico
    path.write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
