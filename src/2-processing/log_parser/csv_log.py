"""CSV with a header (only with --lector-universal).

The columns are recognised by their usual names (mapeo.ALIASES: timestamp/time/fecha, method/verb,
path/url/uri, status, duration_ms/latency, session_id, user_id, ip, user_agent...). If the names are not
recognised, they are described with --mapa-campos (mapeo.py) and read with that map.
"""
from log_parser.mapeo import ALIASES, REQUIRED, guess_mapa, read_csv_records, rows_from_records
from log_parser.tabla import to_frame


def parse_csv(log_file_path, mapa=None):
    """Reads the CSV -> (contract DataFrame, {"lineas", "descartadas", "unidad_duracion", "columnas"}).

    Without a map, it guesses the columns by name; if it does not find the required ones, it reads no
    row and says so in "faltan".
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
