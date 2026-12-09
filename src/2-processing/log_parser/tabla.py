"""Piezas comunes de los lectores nuevos (access_log.py, csv_log.py, mapeo.py).

- to_frame(rows): filas (dicts) -> DataFrame con las columnas y los tipos de parse_logs, más client_ip y
  user_agent (el contrato de universal.py), ordenado por tiempo como parse_logs.
- template_path(path): /api/accounts/3 -> /api/accounts/{id}, para los logs que no traen el endpoint.
- to_ms(values, unit): duraciones a milisegundos, adivinando la unidad si no se dice.
"""
import re

import pandas as pd

from log_parser.parser import COLUMNS

FRAME_COLUMNS = list(COLUMNS.values()) + ["client_ip", "user_agent"]

# Un trozo de ruta que es un identificador: número, UUID, o hexadecimal/alfanumérico largo con dígitos
_ID_SEGMENT = re.compile(
    r"^(\d+"
    r"|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
    r"|(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]{16,})$"
)


def template_path(path):
    """La ruta sin la query y con los identificadores cambiados por {id}."""
    path = path.split("?", 1)[0]
    parts = path.split("/")
    return "/".join("{id}" if part and _ID_SEGMENT.match(part) else part for part in parts)


def to_ms(values, unit=None):
    """Lista de duraciones (str o número, o None) -> lista de floats en ms (o None).

    unit: "ms", "s" o "us". Si es None se adivina: con decimales -> segundos (%T de Nginx/Apache);
    enteros con mediana >= 1000 -> microsegundos (%D de Apache); si no, milisegundos (%D de Tomcat).
    Devuelve (lista, unidad usada).
    """
    numbers = []
    for value in values:
        try:
            numbers.append(None if value is None or value == "" else float(value))
        except (TypeError, ValueError):
            numbers.append(None)
    present = [v for v in numbers if v is not None]
    if unit is None:
        if not present:
            unit = "ms"
        elif any(isinstance(v, str) and "." in v for v in values if v is not None):
            unit = "s"
        else:
            unit = "us" if sorted(present)[len(present) // 2] >= 1000 else "ms"
    factor = {"ms": 1.0, "s": 1000.0, "us": 0.001}[unit]
    return [None if v is None else v * factor for v in numbers], unit


def to_frame(rows):
    """Como el final de parse_logs: tipos, timestamps inválidos fuera y orden estable por tiempo."""
    df = pd.DataFrame(rows, columns=FRAME_COLUMNS)
    if df.empty:
        return df
    df["timestamp"] = pd.to_datetime(df["timestamp"], format="ISO8601", utc=True, errors="coerce")
    df = df.dropna(subset=["timestamp"])
    for column in ("status", "duration_ms", "request_size_bytes", "response_size_bytes"):
        df[column] = pd.to_numeric(df[column], errors="coerce")
    df = df.sort_values("timestamp", kind="stable")
    return df.reset_index(drop=True)


def base_row():
    """Una fila con todas las columnas a None y headers vacías (como las del JSON del equipo)."""
    row = {column: None for column in FRAME_COLUMNS}
    row["headers"] = {}
    return row
