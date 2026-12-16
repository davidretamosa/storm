"""How much load to simulate: how many virtual users, how long it takes to start them and how long it lasts."""
import pandas as pd

# Without logs there is no data on how many people use the app: small default value
# (do not bring down the lab, and have several users at once). Changed with -Jvusers.
DEFAULT_VUSERS = 10


def peak_concurrent_sessions(df):
    """Maximum number of sessions open AT THE SAME TIME in the log (the busiest moment).

    Each session is open from its first request until the last one. Time is walked through
    adding 1 when a session starts and subtracting 1 when it ends; the maximum is the peak.
    """
    sessions = df.dropna(subset=["session_id"]).groupby("session_id")["timestamp"].agg(["min", "max"])

    starts = pd.DataFrame({"time": sessions["min"], "change": 1})
    ends = pd.DataFrame({"time": sessions["max"], "change": -1})

    # In time order; if they coincide, starts first (a session of a single request counts)
    events = pd.concat([starts, ends]).sort_values(["time", "change"], ascending=[True, False])
    return int(events["change"].cumsum().max())


def predict_traffic_scale(df, ramp_up_seconds=60, duration_seconds=300):
    """Virtual users = peak of sessions at the same time in the log: the plan reproduces the worst real moment.

    The peak is used and not the total of sessions: the total grows with the length of the log
    (a one-day log would give thousands of users), the peak only depends on the busiest moment.
    For stress tests (more load than the real one) it is changed when launching JMeter: -Jvusers=
    (also -Jrampup= -Jduration=).
    """
    if df is None or df.empty or "session_id" not in df or df["session_id"].isna().all():
        vusers = DEFAULT_VUSERS
    else:
        vusers = max(1, peak_concurrent_sessions(df))
    return {
        "vusers": vusers,
        "ramp_up_seconds": ramp_up_seconds,
        "duration_seconds": duration_seconds,
    }
