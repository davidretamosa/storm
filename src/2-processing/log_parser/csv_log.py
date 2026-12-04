"""CSV con cabecera (solo con --lector-universal).

Las columnas se reconocen por sus nombres habituales (mapeo.ALIASES: timestamp/time/fecha, method/verb,
path/url/uri, status, duration_ms/latency, session_id, user_id, ip, user_agent...). Si los nombres no
se reconocen, se describen con --mapa-campos (mapeo.py) y se lee con ese mapa.
"""
from log_parser.mapeo import ALIASES, REQUIRED, guess_mapa, read_csv_records, rows_from_records
from log_parser.tabla import to_frame


def parse_csv(log_file_path, mapa=None):
    """Lee el CSV -> (DataFrame del contrato, {"lineas", "descartadas", "unidad_duracion", "columnas"}).

    Sin mapa, adivina las columnas por el nombre; si no encuentra las obligatorias, no lee ninguna
    fila y lo dice en "faltan".
    """
    separator = mapa.get("separador") if mapa else None
    records, columns = read_csv_records(log_file_path, separator)
    info = {"lineas": len(records), "columnas": columns}
    if mapa is None:
        mapa = guess_mapa(columns)
    if mapa is None:
        found = {key for key, aliases in ALIASES.items() if {a.lower() for a in aliases} & {c.lower() for c in columns}}
        info.update({"descartadas": len(records), "unidad_duracion": None,
                     "faltan": [key for key in REQUIRED if key not in found]})
        return to_frame([]), info
    rows, discarded, unit = rows_from_records(records, mapa)
    df = to_frame(rows)
    info.update({"descartadas": discarded + len(rows) - len(df), "unidad_duracion": unit})
    return df, info
