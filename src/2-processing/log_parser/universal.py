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
import pandas as pd

from log_parser.parser import COLUMNS, parse_logs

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


def read_logs(log_file_path):
    """Lee el log y devuelve el DataFrame del contrato (ver el docstring del módulo)."""
    return ensure_contract(parse_logs(log_file_path))
