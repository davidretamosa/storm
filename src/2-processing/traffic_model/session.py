"""Login: for apps that require "identifying yourself" before using them (like the bank one).

The bank app works like this:
    POST /api/sessions {"userId": 1}  ->  {"sessionId": "abc123", ...}
    and ALL the other requests carry the header  X-Session-Id: abc123  (otherwise, 400)

With --session (and --session-endpoint if the path is not /api/sessions), the JMeter plan makes that POST at the start of each simulated session,
saves the sessionId of the response and puts it in the header of every request.
The session requests (/api/sessions...) are removed from the model: JMeter makes them on its own,
at the start, and they must not come up at random in the middle (e.g. closing the session halfway).
"""
from traffic_model.payloads import distribution

# What each thing is called in the bank app (if another app uses other names, they are changed here)
HEADER = "X-Session-Id"       # header that carries the session on each request
USER_FIELD = "userId"         # body field of the POST that logs in
ID_FIELD = "sessionId"        # response field with the session identifier


def is_session_request(endpoint, session_endpoint):
    """'/api/sessions' and '/api/sessions/{id}' are session requests."""
    return endpoint == session_endpoint or endpoint.startswith(session_endpoint + "/")


def remove_session_requests(df, endpoints, session_endpoint):
    """Removes the session requests from the logs (table) and from the .jar (list of endpoints)."""
    if df is not None and not df.empty:
        keep = []
        for endpoint in df["endpoint"]:
            keep.append(not is_session_request(endpoint, session_endpoint))
        df = df[keep]
    if endpoints:
        kept = []
        for e in endpoints:
            if not is_session_request(e["endpoint"], session_endpoint):
                kept.append(e)
        endpoints = kept
    return df, endpoints


def build_session_config(session_endpoint, df=None, users=None):
    """What JMeter needs to log in:

    {"endpoint": "/api/sessions", "header": "X-Session-Id", "user_field": "userId",
     "id_field": "sessionId", "users": [[1, 0.5], [2, 0.5]]}

    users = with which users it logs in (they have to exist in the app):
    - those passed with --session-users (e.g. 1,2,3), if passed;
    - otherwise, the userIds that appear in the logs, with their frequency;
    - if there are none, 1.
    """
    if users:
        user_values = users
    elif df is not None and "user_id" in df.columns and df["user_id"].notna().any():
        user_values = [int(u) for u in df["user_id"].dropna()]
    else:
        user_values = [1]

    return {
        "endpoint": session_endpoint,
        "header": HEADER,
        "user_field": USER_FIELD,
        "id_field": ID_FIELD,
        "users": distribution(user_values),
    }
