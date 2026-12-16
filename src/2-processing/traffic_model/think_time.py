"""Pauses between requests (think time) observed in the sessions."""
import numpy as np

from traffic_model.markov import END, get_steps

# Without data we do not know how long the user waits: usual assumption in load tests,
# a random pause of 1 to 3 s (JMeter picks one of these values). Changed with --default-pause.
DEFAULT_PAUSE_MS = [1000, 1500, 2000, 2500, 3000]


def build_think_times(df, samples=20, max_ms=120_000):
    """Milliseconds between one request and the next, for each transition.

    Returns {current: {next: [ms, ms, ...]}}, e.g.
    {"GET /api/accounts/{id}": {"POST /api/transfers": [2100, 3400, ..., 18000]}}.

    `samples` quantiles of the observed pauses are kept instead of the mean:
    when simulating one is picked at random, so the real shape is respected (frequent short
    pauses and some long one). Pauses longer than `max_ms` are trimmed.
    """
    if df is None or df.empty:
        return {}

    # If the logs have no session ids,
    # we cannot compute the time between requests of the same user.
    # The default pauses configured in main.py will be used.
    if "session_id" not in df.columns or df["session_id"].isna().all():
        return {}

    steps = get_steps(df)

    # Time of the next request of the same session (like next_key, but with the time)
    steps["next_timestamp"] = steps.groupby("session_id")["timestamp"].shift(-1)

    # Time difference between consecutive requests
    steps["gap_ms"] = (
        steps["next_timestamp"] - steps["timestamp"]
    ).dt.total_seconds() * 1000

    # Correct the pause according to the meaning of the timestamp
    if "duration_ms" in steps.columns and "timestamp_kind" in steps.columns:

        # Replace infinite durations with missing values
        duration = (
            steps["duration_ms"]
            .replace([np.inf, -np.inf], np.nan)
            .clip(lower=0)
            .fillna(0)
        )

        next_duration = duration.groupby(
            steps["session_id"]
        ).shift(-1).fillna(0)

        next_kind = steps.groupby(
            "session_id"
        )["timestamp_kind"].shift(-1)

        # If the current timestamp is a start one,
        # subtract the duration of the current request.
        steps.loc[
            steps["timestamp_kind"] == "start", "gap_ms"
        ] -= duration

        # If the next timestamp is an end one,
        # subtract the duration of the next request.
        steps.loc[
            next_kind == "end", "gap_ms"
        ] -= next_duration

    # Limit the pauses to the allowed interval
    steps["gap_ms"] = steps["gap_ms"].clip(
        lower=0, upper=max_ms
    )

    # The last request of each session has no pause
    pairs = steps.dropna(subset=["next_key"])

    # For each (current, next) pair: `samples` quantiles of its pauses, from the minimum to the maximum
    quantiles = np.linspace(0, 1, samples)
    think_times = {}
    for (source, target), group in pairs.groupby(["key", "next_key"]):
        summary = group["gap_ms"].quantile(quantiles)
        if source not in think_times:
            think_times[source] = {}
        think_times[source][target] = [int(round(v)) for v in summary]
    return think_times


def add_default_pauses(
    think_times,
    model,
    default_pause_ms=DEFAULT_PAUSE_MS
):
    """Adds default pauses to the transitions without observed times,
    both general and conditioned on the HTTP code.
    """

    def add_pauses(source, targets):
        for target in targets:

            if target == END:
                continue

            if source not in think_times:
                think_times[source] = {}

            if target not in think_times[source]:
                think_times[source][target] = list(default_pause_ms)

    # Transiciones generales
    for source, targets in model["transitions"].items():
        add_pauses(source, targets)

    # Transitions conditioned on the HTTP code
    for source, statuses in model.get("status_transitions", {}).items():
        for status, targets in statuses.items():
            add_pauses(source, targets)

    return think_times
