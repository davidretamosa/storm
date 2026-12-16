"""AI layer (IA-07): infer the sessions of the requests that come in the log without a session_id.

Without session_id the chain loses the Markov memory, the pauses, the number of users, the visit groups
and the hourly curve. Here the sessions are rebuilt from a key (who makes the request) and from the
time between requests:

- It only infers in logs WITHOUT ANY real session (empty session_id in every row: None, NaN or blank
  text). In a log with some session, nothing is touched, with any key (decision of the hub, 04-12):
  in a mixed log, making up sessions for those who have none would change the team's plan without having measured it.
- The key is the user_id. If no empty row carries it and the DataFrame has client_ip, the key is
  client_ip + user_agent. Without a key, the row is left without a session.
- For each key, in time order, a new session starts after a gap of more than gap_minutes
  or with a login request (POST to one of the login_endpoints).
- The ids are deterministic: inf-<key>-<n>, with n = 1, 2, ... per key.
- Warning (it changes nothing): a key with sessions of more than SHARED_FACTOR times the median of requests per
  inferred session is possibly a shared user (e.g. a load testing account), and its sessions
  may merge concurrent visits.
"""
import hashlib

import pandas as pd

DEFAULT_LOGIN_ENDPOINTS = ("/api/sessions",)
SHARED_FACTOR = 10
SHARED_WARNING = "possible shared user: the inferred sessions may merge concurrent visits"


def _is_empty(series):
    """True on the rows without a session: None, NaN or blank text."""
    return series.isna() | series.map(lambda value: isinstance(value, str) and not value.strip())


def _present(series):
    """True where there is a key: not None, not NaN, not blank text (a userId "" is not a user)."""
    return ~_is_empty(series)


def _user_key(value):
    """The user_id as stable text: 12.0 -> '12'."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _ip_key(ip, agent):
    """client_ip + a short summary of the user_agent (the whole text is long and has spaces)."""
    agent = "" if agent is None or (isinstance(agent, float) and pd.isna(agent)) else str(agent)
    return f"{ip}+{hashlib.sha1(agent.encode('utf-8')).hexdigest()[:8]}"


def _choose_key(df, empty):
    """(name of the key, Series with the key of EACH row or None), or (None, None) if there is no key.

    The key is chosen for the whole log, looking at the empty rows: user_id if any carries it; otherwise, client_ip.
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
    """Fills in the session_id of the rows that do not have it. Returns (df, report).

    The report: filled (filled rows), sessions (created sessions), key (the key used or None),
    not_inferred (empty rows left without a session), reason (why, if nothing has been inferred) and
    shared_keys (keys with some session of more than SHARED_FACTOR times the median of requests per session).
    If no row is filled, the df returned is the same object, not a copy.
    """
    report = {"filled": 0, "sessions": 0, "key": None, "not_inferred": 0, "reason": None, "shared_keys": []}
    if df is None or df.empty:
        report["reason"] = "empty log"
        return df, report
    if "session_id" in df.columns:
        empty = _is_empty(df["session_id"])
    else:
        empty = pd.Series(True, index=df.index)
    if not empty.any():
        report["reason"] = "every request carries a session"
        return df, report
    if not empty.all():
        report["not_inferred"] = int(empty.sum())
        report["reason"] = "the log already has sessions: they are only inferred in a log without any"
        return df, report

    key_name, keys = _choose_key(df, empty)
    if key_name is None:
        report["not_inferred"] = int(empty.sum())
        report["reason"] = "the requests without a session carry neither user_id nor client_ip"
        return df, report
    report["key"] = key_name
    keys = keys.dropna()
    report["not_inferred"] = int(empty.sum()) - len(keys)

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
    """A line with the infer_sessions report, for main.py's summary."""
    if report["filled"] == 0:
        return f"none ({report['reason']}; {report['not_inferred']} requests without a session)"
    text = (f"{report['filled']} requests in {report['sessions']} sessions (key {report['key']}); "
            f"{report['not_inferred']} requests without a key are left without a session")
    shared = report.get("shared_keys") or []
    if shared:
        shown = ", ".join(shared[:5]) + (", ..." if len(shared) > 5 else "")
        text += f". WARNING, {SHARED_WARNING} ({len(shared)} keys: {shown})"
    return text
