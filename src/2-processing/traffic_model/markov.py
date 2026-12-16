
"""Markov chain of the navigation: which request follows which within a session.

Example: if in the logs, after "GET /api/accounts/{id}", 6 times a transfer comes
and 4 times the transactions are checked, the probability of each one
is 0.6 and 0.4. JMeter will use those probabilities to decide what each user does.

The function main.py uses is build_markov_model(). It combines what is seen in the logs
with what exists in the .jar (see mix()). The others are its pieces
(get_steps is also used by think_time.py).
"""

import pandas as pd

# Final state: the session ends after the current request
END = "END"
# Estimated probability of ending a session without a sessionId
DEFAULT_END_PROBABILITY = 0.1


def get_steps(df):
    """Table of requests with a session, sorted by time, with two new columns:

    - key: name of the request, e.g. "GET /api/accounts/{id}"
    - next_key: the next request of the SAME session (empty in the last one).
    """

    if "session_id" not in df.columns or df["session_id"].isna().all():
        raise ValueError(
            "The logs do not have the 'sessionId' field: without it the navigation "
            "sequences cannot be rebuilt (see README)."
        )

    # Only the requests with a session, in time order
    steps = df.dropna(subset=["session_id"])
    steps = steps.sort_values("timestamp", kind="stable").copy()

    # Identifier of each HTTP request
    steps["key"] = steps["method"] + " " + steps["endpoint"]

    # Get the next request of each session
    steps["next_key"] = steps.groupby("session_id")["key"].shift(-1)

    return steps


def table_to_dict(table):
    """Transition table -> {current: {next: value}}, without the zeros."""

    result = {}

    for source, row in table.iterrows():
        result[source] = {}

        for target, probability in row.items():
            if probability > 0:
                result[source][target] = float(probability)

    return result


def prune(probabilities, min_probability):
    """Removes the options below the threshold and normalises the remaining ones.

    If all of them are below it, the most likely one is kept.
    """

    kept = {}

    for key, probability in probabilities.items():
        if probability >= min_probability:
            kept[key] = probability

    if not kept:
        best = max(probabilities, key=probabilities.get)
        kept[best] = probabilities[best]

    total = sum(kept.values())

    result = {}

    for key, probability in kept.items():
        result[key] = probability / total

    return result


def count_from_logs(df):
    """How many times each thing happens in the logs:

    - start_counts: number of sessions that start with each request.
    - transition_counts: number of transitions between requests,
      including END at the end of each session.
    """

    # If the logs have no session ids,
    # we cannot rebuild the real transitions.
    if "session_id" not in df.columns or df["session_id"].isna().all():

        frequencies = (
            df["method"] + " " + df["endpoint"]
        ).value_counts().to_dict()

        # Use the global frequencies as the initial distribution
        start_counts = frequencies.copy()

        # Keep an END probability independent
        # of the number of requests in the logs.
        total = sum(frequencies.values())

        end_weight = (
            total * DEFAULT_END_PROBABILITY
            / (1 - DEFAULT_END_PROBABILITY)
        )

        transition_counts = {
            endpoint: {**frequencies, END: end_weight}
            for endpoint in frequencies
        }

        return start_counts, transition_counts

    # Requests with a session id
    steps = get_steps(df)

    # First request of each session
    first_requests = steps.groupby("session_id")["key"].first()
    start_counts = first_requests.value_counts().to_dict()

    # After the last request of each session comes END
    steps["next_key"] = steps["next_key"].fillna(END)

    # Count the observed transitions
    table = pd.crosstab(steps["key"], steps["next_key"])
    transition_counts = table_to_dict(table)

    # Add the requests without a session id
    without_session = df[df["session_id"].isna()]

    frequencies = (
        without_session["method"] + " " +
        without_session["endpoint"]
    ).value_counts().to_dict()

    for state, count in frequencies.items():

        # Each request without a session is considered independent
        start_counts[state] = start_counts.get(state, 0) + count

        targets = transition_counts.setdefault(state, {})
        targets[END] = targets.get(END, 0) + count

    return start_counts, transition_counts


def build_status_transitions(df):
    """Learns transitions conditioned on the HTTP response code."""

    # Without sessions or HTTP codes they cannot be learned
    # transiciones condicionadas.
    if df is None or df.empty:
        return {}

    if "session_id" not in df.columns or "status" not in df.columns:
        return {}

    if df["session_id"].isna().all():
        return {}

    steps = get_steps(df)

    steps["next_key"] = steps["next_key"].fillna(END)
    steps = steps.dropna(subset=["status"])

    result = {}

    for (state, status), group in steps.groupby(["key", "status"]):

        probabilities = (
            group["next_key"]
            .value_counts(normalize=True)
            .to_dict()
        )

        result.setdefault(state, {})[str(int(status))] = {
            target: float(probability)
            for target, probability in probabilities.items()
        }

    return result


def mix(counts, options, jar_weight):
    """Mixes what is observed in the logs with the JAR prior.

    The JAR spreads jar_weight estimated observations
    evenly among all the options.

    - Without logs: all the options have the same probability.
    - With many logs: the real observations dominate.
    - Without a JAR: only the logs are used.
    """

    invented = {}

    if options:
        for option in options:
            invented[option] = jar_weight / len(options)

    totals = {}

    for option in set(counts) | set(invented):
        totals[option] = (
            counts.get(option, 0) +
            invented.get(option, 0)
        )

    grand_total = sum(totals.values())

    if grand_total == 0:
        return {END: 1.0}

    probabilities = {}

    for option, total in totals.items():
        if total > 0:
            probabilities[option] = total / grand_total

    return probabilities


def build_markov_model(
    df=None,
    min_probability=0.0,
    max_steps=50,
    endpoints=None,
    jar_weight=1
):
    """Builds the complete navigation model from logs and/or the JAR.

    - states: all the known requests.
    - start: initial probabilities of the sessions.
    - transitions: transition probabilities between requests.
    - status_transitions: transitions conditioned on the HTTP code.
    - max_steps: limit of requests per session.

    jar_weight determines the weight of the information extracted from the JAR.
    """

    # 1. Information observed in the logs
    start_counts, transition_counts = {}, {}

    if df is not None and not df.empty:
        start_counts, transition_counts = count_from_logs(df)

    # 2. Requests extracted from the JAR
    jar_requests = []

    if endpoints:
        for e in endpoints:
            jar_requests.append(
                e["method"] + " " + e["endpoint"]
            )

    # 3. All the known requests
    states = (
        set(start_counts)
        | set(transition_counts)
        | set(jar_requests)
    )

    for targets in transition_counts.values():
        states |= set(targets) - {END}

    states = sorted(states)

    # 4. Combine the information from the logs and the JAR
    jar_start_options = jar_requests

    jar_next_options = (
        jar_requests + [END] if jar_requests else []
    )

    start = mix(
        start_counts,
        jar_start_options,
        jar_weight
    )

    transitions = {}

    for state in states:
        transitions[state] = mix(
            transition_counts.get(state, {}),
            jar_next_options,
            jar_weight
        )

    # 5. Filter the general probabilities
    start = prune(start, min_probability)

    for source in transitions:
        transitions[source] = prune(
            transitions[source],
            min_probability
        )

    # 6. Build and filter the conditioned transitions
    status_transitions = build_status_transitions(df)

    for state, statuses in status_transitions.items():
        for status, probabilities in statuses.items():
            statuses[status] = prune(
                probabilities,
                min_probability
            )

    return {
        "states": states,
        "start": start,
        "transitions": transitions,
        "status_transitions": status_transitions,
        "max_steps": max_steps,
    }
