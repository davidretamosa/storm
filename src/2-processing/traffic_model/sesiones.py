"""Capa de IA (IA-07): inferir las sesiones de las peticiones que el log trae sin session_id.

Sin session_id la cadena pierde la memoria de Markov, las pausas, el número de usuarios, los grupos de visita
y la curva horaria. Aquí se reconstruyen las sesiones a partir de una clave (quién hace la petición) y del
tiempo entre peticiones:

- Solo se rellenan las filas con session_id vacío (None, NaN o texto en blanco): las demás no se tocan.
- La clave es el user_id. Si ninguna fila vacía lo trae y el DataFrame tiene client_ip, la clave es
  client_ip + user_agent. Sin clave, la fila se queda sin sesión.
- Una clave que ya tiene sesiones reales en el log no se infiere: sus filas vacías son peticiones de lado
  (login, logout) y se quedan sin sesión, como estaban. Con la clave client_ip, si el log ya trae alguna
  sesión real no se infiere nada.
- Para cada clave, en orden de tiempo, empieza una sesión nueva tras un hueco de más de gap_minutes
  o con una petición de login (POST a uno de los login_endpoints).
- Los ids son deterministas: inf-<clave>-<n>, con n = 1, 2, ... por clave.
- Aviso (no cambia nada): una clave con sesiones de más de SHARED_FACTOR veces la mediana de peticiones por
  sesión inferida es posiblemente un usuario compartido (p. ej. una cuenta de pruebas de carga), y sus sesiones
  pueden juntar visitas concurrentes.
"""
import hashlib

import pandas as pd

DEFAULT_LOGIN_ENDPOINTS = ("/api/sessions",)
SHARED_FACTOR = 10
SHARED_WARNING = "posible usuario compartido: las sesiones inferidas pueden juntar visitas concurrentes"


def _is_empty(series):
    """True en las filas sin sesión: None, NaN o texto en blanco."""
    return series.isna() | series.map(lambda value: isinstance(value, str) and not value.strip())


def _present(series):
    """True donde hay una clave: ni None, ni NaN, ni texto en blanco (un userId "" no es un usuario)."""
    return ~_is_empty(series)


def _user_key(value):
    """El user_id como texto estable: 12.0 -> '12'."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _ip_key(ip, agent):
    """client_ip + un resumen corto del user_agent (el texto entero es largo y con espacios)."""
    agent = "" if agent is None or (isinstance(agent, float) and pd.isna(agent)) else str(agent)
    return f"{ip}+{hashlib.sha1(agent.encode('utf-8')).hexdigest()[:8]}"


def _choose_key(df, empty):
    """(nombre de la clave, Serie con la clave de CADA fila o None), o (None, None) si no hay clave.

    La clave se elige para todo el log, mirando las filas vacías: user_id si alguna lo trae; si no, client_ip.
    """
    if "user_id" in df.columns and _present(df.loc[empty, "user_id"]).any():
        users = df["user_id"]
        keys = [_user_key(v) if ok else None for v, ok in zip(users, _present(users))]
        return "user_id", pd.Series(keys, index=df.index, dtype=object)
    if "client_ip" in df.columns and _present(df.loc[empty, "client_ip"]).any():
        ips = df["client_ip"]
        agents = df["user_agent"] if "user_agent" in df.columns else [None] * len(ips)
        keys = [_ip_key(ip, agent) if ok else None for ip, agent, ok in zip(ips, agents, _present(ips))]
        return "client_ip+user_agent", pd.Series(keys, index=df.index, dtype=object)
    return None, None


def infer_sessions(df, gap_minutes=30, login_endpoints=DEFAULT_LOGIN_ENDPOINTS):
    """Rellena el session_id de las filas que no lo tienen. Devuelve (df, informe).

    El informe: filled (filas rellenadas), sessions (sesiones creadas), key (la clave usada o None),
    not_inferred (filas vacías que se quedan sin sesión), keys_with_sessions (de ellas, las que no se infieren
    porque su clave ya tiene sesiones reales), reason (por qué, si no se ha inferido nada) y
    shared_keys (claves con alguna sesión de más de SHARED_FACTOR veces la mediana de peticiones por sesión).
    Si no se rellena ninguna fila, el df que se devuelve es el mismo objeto, sin copiar.
    """
    report = {"filled": 0, "sessions": 0, "key": None, "not_inferred": 0, "reason": None, "shared_keys": [],
              "keys_with_sessions": 0}
    if df is None or df.empty:
        report["reason"] = "log vacío"
        return df, report
    if "session_id" in df.columns:
        empty = _is_empty(df["session_id"])
    else:
        empty = pd.Series(True, index=df.index)
    if not empty.any():
        report["reason"] = "todas las peticiones traen sesión"
        return df, report

    key_name, keys = _choose_key(df, empty)
    if key_name is None:
        report["not_inferred"] = int(empty.sum())
        report["reason"] = "las peticiones sin sesión no traen user_id ni client_ip"
        return df, report
    report["key"] = key_name
    # Con la clave IP (más débil que el usuario), en un log que ya trae alguna sesión real no se inventa ninguna
    # (decisión de la central, 04-12): la IA-07 es para los logs sin sesiones
    if key_name == "client_ip+user_agent" and not empty.all():
        report["not_inferred"] = int(empty.sum())
        report["reason"] = "con la clave client_ip, el log ya trae sesiones"
        return df, report
    # Una clave que ya tiene sesiones reales en el log no se infiere: sus filas vacías son peticiones de lado
    # (login, logout) y se quedan como estaban (decisión de la central, 04-12, R2 del verificador)
    with_sessions = set(keys[~empty].dropna())
    keys = keys[empty].dropna()
    report["keys_with_sessions"] = int(keys.isin(with_sessions).sum())
    keys = keys[~keys.isin(with_sessions)]
    report["not_inferred"] = int(empty.sum()) - len(keys)
    if keys.empty:
        report["reason"] = f"ninguna fila vacía con {key_name} sin sesiones reales"
        return df, report

    logins = set(login_endpoints or ())
    rows = pd.DataFrame({
        "key": keys,
        "timestamp": df.loc[keys.index, "timestamp"],
        "login": (df.loc[keys.index, "method"].astype(str).str.upper() == "POST")
                 & df.loc[keys.index, "endpoint"].isin(logins),
        "order": range(len(keys)),
    })
    rows = rows.sort_values(["key", "timestamp", "order"], kind="stable")
    gap = pd.Timedelta(minutes=gap_minutes)
    new_key = rows["key"] != rows["key"].shift()
    new_gap = rows["timestamp"].diff() > gap
    starts = new_key | new_gap | rows["login"]
    number = starts.astype(int).groupby(rows["key"]).cumsum()
    ids = "inf-" + rows["key"] + "-" + number.astype(str)

    df = df.copy()
    if "session_id" not in df.columns:
        df["session_id"] = None
    df["session_id"] = df["session_id"].astype(object)
    df.loc[ids.index, "session_id"] = ids
    report["filled"] = len(ids)
    report["sessions"] = int(starts.sum())
    sizes = ids.value_counts()
    long_sessions = set(sizes[sizes > SHARED_FACTOR * sizes.median()].index)
    report["shared_keys"] = sorted(set(rows.loc[ids.isin(long_sessions), "key"]))
    return df, report


def describe_inference(report):
    """Una línea con el informe de infer_sessions, para el resumen de main.py."""
    if report["filled"] == 0:
        return f"ninguna ({report['reason']}; {report['not_inferred']} peticiones sin sesión)"
    kept = report.get("keys_with_sessions", 0)
    text = (f"{report['filled']} peticiones en {report['sessions']} sesiones (clave {report['key']}); "
            f"{report['not_inferred'] - kept} peticiones sin clave se quedan sin sesión")
    if kept:
        text += f"; {kept} de claves con sesiones reales se quedan como estaban"
    shared = report.get("shared_keys") or []
    if shared:
        shown = ", ".join(shared[:5]) + (", ..." if len(shared) > 5 else "")
        text += f". AVISO, {SHARED_WARNING} ({len(shared)} claves: {shown})"
    return text
