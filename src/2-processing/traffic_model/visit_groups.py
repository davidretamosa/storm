"""Visit groups: types of session that look alike (those that only read, those that create things...).

Each log session is described by a row of numbers (which requests it makes and how many times,
how many in total, how long the pause between them is, which share ends in 4xx and whether it creates something).
Then the rows are grouped with KMeans (scikit-learn), trying from 2 to MAX_GROUPS groups and
keeping the number that gives the highest silhouette (how well separated the groups are).

Then three rules are applied, so as not to keep groups that are no use:
1. two groups that navigate the same way (their pairs of consecutive requests look alike) are merged;
2. a group with fewer than MIN_GROUP sessions cannot be validated: it is merged with the one most like it;
3. the validation gate: with 4 out of every 5 folds the groups and one chain per group are built, and with
   the remaining fold it checks whether the groups predict the new visits better than a single chain.
   If on average they do not, a single group is kept.

With more than one group, build_group_models() builds a model for each one (start, transitions, pauses and
transitions per HTTP code) with the same functions as the chain, but only with the sessions of the
group. The transitions per code are only kept if they have at least MIN_STATUS_CASES cases.

The function main.py uses (by default; turned off with --no-visit-groups or --sin-ia) is find_visit_groups(), and describe() is the text
it writes. If the log has no sessions no groups are made: the plan is the chain's. The pseudo-session ""
(empty sessionId) does not count as a session, as in traffic_model/habitual.py.
"""
from collections import Counter
from itertools import combinations

import numpy as np
import pandas as pd

from traffic_model.markov import END, build_markov_model, get_steps
from traffic_model.think_time import add_default_pauses, build_think_times

SEED = 0                 # fixed seed: the same log always gives the same groups
MAX_GROUPS = 8           # k from 2 to 8
KMEANS_RUNS = 10         # KMeans n_init
SILHOUETTE_SAMPLE = 3000 # from here on, the silhouette is computed on a fixed sample
SAME_NAVIGATION = 0.2    # two groups navigate the same way if the distance is lower
MIN_GROUP = 10           # with fewer sessions a group cannot be validated
FOLDS = 5                # folds of the validation gate
FLOOR = 1e-6             # minimum probability of a never-seen transition, the same for every model
START = "<inicio>"       # session start, to count the (start, first request) pairs

# Minimum cases for a group to use its own distribution per HTTP code (state, code);
# with fewer, the group uses its general distribution. 20 = 5 cases per option (the classic rule of the
# chi-squared test) x 4 options, the maximum number of next requests of a state in the reference
# log. With 20 cases, the standard error of each probability is at most 0.11.
MIN_STATUS_CASES = 20

# Table columns that are not requests (between <> so they do not clash with "GET /a")
LENGTH = "<longitud>"
PAUSE = "<pausa_log>"
RATE_4XX = "<taxa_4xx>"
CREATES = "<crea>"


def _session_rows(df):
    """True on the rows that have a session: session_id not null and not empty.

    The pseudo-session "" (the bankapp logins and logouts without --session) is not a visit: it is left out,
    as in habitual.concurrency_curve. If it were included, it would be a group of a single "session" with all those
    requests.
    """
    ids = df["session_id"]
    return ids.notna() & (ids.astype("object") != "")


def has_sessions(df):
    """True if the log has at least one request with a non-empty sessionId (without raising anything otherwise)."""
    return (
        df is not None
        and not df.empty
        and "session_id" in df.columns
        and bool(_session_rows(df).any())
    )


def session_table(df):
    """One row of numbers per session. Only called if has_sessions(df).

    Returns (ids, sequences, matrix, names):
    - ids: the session_ids, in order of appearance;
    - sequences: {session: ["GET /a", "POST /b", ...]}, in time order;
    - matrix: numpy float, one row per session (in the order of ids) and one column per name in names;
    - names: one column per request (how many times it is made, in alphabetical order) and then
      <longitud>, <pausa_log>, <taxa_4xx> y <crea>.
    """
    # Requests without a sessionId are left out, and so is the pseudo-session "" (get_steps only drops nulls)
    steps = get_steps(df[_session_rows(df)])
    ids = list(steps["session_id"].unique())
    by_session = steps.groupby("session_id", sort=False)

    sequences = {session: list(keys) for session, keys in by_session["key"]}

    # How many times each session makes each request
    counts = pd.crosstab(steps["session_id"], steps["key"]).reindex(ids).sort_index(axis=1)

    # Number of requests
    length = by_session.size().reindex(ids)

    # Mean pause between consecutive requests, raw (the duration is not subtracted here: it only serves
    # to tell slow visits from fast ones). Negatives to 0; with a single request, 0.
    gaps = by_session["timestamp"].diff().dt.total_seconds().clip(lower=0)
    pause = np.log1p(gaps.groupby(steps["session_id"], sort=False).mean().reindex(ids).fillna(0))

    # Responses: share in 4xx and whether any creates something (201). A null status is not 4xx.
    if "status" in steps.columns:
        status = pd.to_numeric(steps["status"], errors="coerce")
    else:
        status = pd.Series(np.nan, index=steps.index)
    is_4xx = status.between(400, 499).astype(float)
    is_201 = (status == 201).astype(float)
    rate_4xx = is_4xx.groupby(steps["session_id"], sort=False).mean().reindex(ids).fillna(0)
    creates = is_201.groupby(steps["session_id"], sort=False).max().reindex(ids).fillna(0)

    table = counts.copy()
    table[LENGTH] = length
    table[PAUSE] = pause
    table[RATE_4XX] = rate_4xx
    table[CREATES] = creates
    table = table.fillna(0)

    names = list(table.columns)
    matrix = table.to_numpy(dtype=float)
    return ids, sequences, matrix, names


def cluster_sessions(matrix, seed=SEED, max_groups=MAX_GROUPS):
    """Groups the rows with KMeans and picks the number of groups k by silhouette.

    Tries k from 2 to top = min(max_groups, distinct rows, rows - 1) (the silhouette needs 2 <= k <= n - 1)
    and keeps the k with the highest silhouette; on a tie, the smallest.
    Returns (labels, k, silhouettes), with silhouettes = {k: silhouette}. If it cannot group
    (top < 2), everything is one group: (zeros, 1, {}).
    """
    # Inside the function: with groups turned off (--no-visit-groups or --sin-ia), main.py does not load scikit-learn
    from sklearn.cluster import KMeans
    from sklearn.metrics import silhouette_score
    from sklearn.preprocessing import StandardScaler

    n = len(matrix)
    top = min(max_groups, len(np.unique(matrix, axis=0)), n - 1)
    if top < 2:
        return np.zeros(n, dtype=int), 1, {}

    # Each column with mean 0 and deviation 1, so that none weighs more just because of its scale
    scaled = StandardScaler().fit_transform(matrix)
    sample = SILHOUETTE_SAMPLE if n > SILHOUETTE_SAMPLE else None

    labels_by_k = {}
    silhouettes = {}
    for k in range(2, top + 1):
        labels = KMeans(n_clusters=k, n_init=KMEANS_RUNS, random_state=seed).fit_predict(scaled)
        labels_by_k[k] = labels
        silhouettes[k] = float(silhouette_score(scaled, labels, sample_size=sample, random_state=seed))

    # The one with the highest silhouette; on a tie, the smallest k
    best = max(silhouettes, key=lambda k: (silhouettes[k], -k))
    return labels_by_k[best], best, silhouettes


def navigation(sequences):
    """How many times each pair of consecutive requests appears, with the start and end of each session.

    sequences: lists of keys ("GET /a", ...). Each one counts the pairs of [START, *session, END].
    """
    counts = Counter()
    for sequence in sequences:
        keys = [START, *sequence, END]
        counts.update(zip(keys, keys[1:]))
    return counts


def js_distance(a, b):
    """Jensen-Shannon distance (base 2, from 0 to 1) between two counts.

    It is the square root of the divergence (the base-2 jensenshannon distance the bench uses):
    0 if they are spread the same way, 1 if they have nothing in common.
    """
    keys = sorted(set(a) | set(b))
    p = np.array([a.get(key, 0) for key in keys], dtype=float)
    q = np.array([b.get(key, 0) for key in keys], dtype=float)
    p, q = p / p.sum(), q / q.sum()
    m = (p + q) / 2

    def kl(x):
        seen = x > 0
        return float(np.sum(x[seen] * np.log2(x[seen] / m[seen])))

    # max(0, ...): rounding cannot give the root of a negative number
    return float(np.sqrt(max((kl(p) + kl(q)) / 2, 0.0)))


def merge_alike(labels, sequences, threshold=SAME_NAVIGATION, min_size=MIN_GROUP):
    """Rules 1 and 2: merges groups, one at a time, until none applies.

    labels: {session: group}; sequences: {session: [keys]}. Returns (labels, merges).
    1. "same navigation": the pair of groups (i, j), i < j, with the lowest navigation distance, if it is lower
       than `threshold` (on a tie, the smallest pair);
    2. "too small": otherwise, the smallest group (on a tie, the lowest number), if it has
       fewer than `min_size` sessions, with the group it is closest to (on a tie, the lowest number).
    In each merge the big group keeps its number (on a tie, the lowest number) and the small one joins it.
    """
    labels = dict(labels)
    merges = []
    while True:
        groups = sorted(set(labels.values()))
        if len(groups) < 2:
            return labels, merges

        members = {group: [session for session, label in labels.items() if label == group] for group in groups}
        sizes = {group: len(members[group]) for group in groups}
        counts = {group: navigation(sequences[session] for session in members[group]) for group in groups}
        # Rounded to 12 decimals: two equal distances (e.g. 1 with nothing in common) can come out as
        # 1.0 and 0.9999999999999999 depending on the order of the sums, and the tie has to count as a tie
        distance = {(i, j): round(js_distance(counts[i], counts[j]), 12) for i, j in combinations(groups, 2)}

        # Rule 1: the pair that navigates most alike
        js, i, j = min((d, i, j) for (i, j), d in distance.items())
        if js < threshold:
            why = "same navigation"
        else:
            # Rule 2: the smallest group, if it does not reach the minimum, with the closest one
            small = min(groups, key=lambda group: (sizes[group], group))
            if sizes[small] >= min_size:
                return labels, merges
            js, other = min((distance[tuple(sorted((small, group)))], group) for group in groups if group != small)
            i, j = small, other
            why = f"too small ({sizes[small]} {'session' if sizes[small] == 1 else 'sessions'})"

        # The big one keeps the number; if they have the same size, the lowest number
        if sizes[i] > sizes[j] or (sizes[i] == sizes[j] and i < j):
            keep, gone = i, j
        else:
            keep, gone = j, i
        for session in members[gone]:
            labels[session] = keep
        merges.append({"groups": [int(keep), int(gone)], "js": round(js, 4), "why": why})


def group_labels(df, ids, seed=SEED):
    """The clustering (KMeans) and rules 1 and 2, only with the sessions in `ids`.

    The table columns come only from those sessions: nothing from the others.
    Returns ({session: group}, {"k", "silhouettes", "merges", "distinct"}), with distinct = how many distinct
    rows the table has (for the reason of a single group: with k = 1 and more than one distinct row, the
    sessions are not identical, there are very few).
    """
    sub = df[df["session_id"].isin(set(ids))]
    names_ids, sequences, matrix, _ = session_table(sub)
    found, k, silhouettes = cluster_sessions(matrix, seed=seed)
    labels = {session: int(label) for session, label in zip(names_ids, found)}
    labels, merges = merge_alike(labels, sequences)
    distinct = int(len(np.unique(matrix, axis=0)))
    return labels, {"k": k, "silhouettes": silhouettes, "merges": merges, "distinct": distinct}


def log_likelihood(sequence, model):
    """log P(session) according to a build_markov_model chain: the start and each step, up to END.

    Always with .get and + FLOOR: a test session can go through a state the model does not have.
    """
    total = np.log(model["start"].get(sequence[0], 0.0) + FLOOR)
    for current, following in zip(sequence, [*sequence[1:], END]):
        total += np.log(model["transitions"].get(current, {}).get(following, 0.0) + FLOOR)
    return float(total)


def split(ids, seed=SEED, folds=FOLDS):
    """[(training, test), ...], one per fold: each session is in the test of a single fold
    and never in its training."""
    order = np.random.default_rng(seed).permutation(len(ids)) % folds
    return [
        ([session for session, f in zip(ids, order) if f != fold],
         [session for session, f in zip(ids, order) if f == fold])
        for fold in range(folds)
    ]


def heldout_gain(df, ids, chain, seed=SEED, folds=FOLDS):
    """The validation gate (rule 3): how much better the groups predict the visits they have not seen
    than a single chain, per fold (mean log-likelihood per visit; > 0 means they help).

    The groups and the chains are built only with the training part of each fold. chain are the
    build_markov_model arguments of the plan (min_probability, endpoints, jar_weight), so that the chains being
    validated are like the ones that will go into the plan.
    """
    _, sequences, _, _ = session_table(df[df["session_id"].isin(set(ids))])
    gains = []
    for train, test in split(ids, seed, folds):
        labels, _ = group_labels(df, train, seed)
        one = build_markov_model(df[df["session_id"].isin(set(train))], **chain)

        models, weights = [], []
        for group in sorted(set(labels.values())):
            members = {session for session, label in labels.items() if label == group}
            models.append(build_markov_model(df[df["session_id"].isin(members)], **chain))
            weights.append(len(members) / len(train))

        # Mixture: a group is picked by its weight and its chain is followed
        gain = []
        for session in test:
            mixture = np.logaddexp.reduce([np.log(weight) + log_likelihood(sequences[session], model)
                                           for weight, model in zip(weights, models)])
            gain.append(mixture - log_likelihood(sequences[session], one))
        gains.append(float(np.mean(gain)))
    return gains


def find_visit_groups(df, chain=None):
    """The visit groups of the log, after the three rules: (groups, report).

    - groups: {session_id: group}, with the groups numbered from 0 (the biggest) onwards;
      if two have the same size, the one that appears first in the log goes first.
    - report: {"sessions", "sizes"}; if it has clustered, also "k", "silhouettes", "merges"
      (the merges of rules 1 and 2) and "distinct" (the distinct rows of the table); if it went through the gate, "heldout_gain" (the gain of
      each fold); and, with one group or none, "one_group" (the reason).

    `chain` are the build_markov_model arguments of the plan, for the validation gate.
    It writes nothing; describe() makes the text.
    """
    if not has_sessions(df):
        return {}, {"sessions": 0, "one_group": "the log has no sessions"}

    # The sessions in order of appearance (as in session_table): without the pseudo-session ""
    ids = list(get_steps(df[_session_rows(df)])["session_id"].unique())
    report = {"sessions": len(ids)}

    if len(ids) < 2 * FOLDS:
        labels = dict.fromkeys(ids, 0)
        report["one_group"] = f"too few sessions ({len(ids)}) to validate groups"
    else:
        labels, info = group_labels(df, ids)
        report.update(info)
        if len(set(labels.values())) > 1:
            report["heldout_gain"] = heldout_gain(df, ids, chain or {})
            if np.mean(report["heldout_gain"]) <= 0:
                labels = dict.fromkeys(ids, 0)
                report["one_group"] = "the groups do not predict new visits better than a single model"
        elif info["k"] == 1:
            # k = 1 comes out with a single distinct row (all identical) or with very few sessions (the silhouette
            # needs k <= sessions - 1): with 2 different sessions they are not identical
            if info["distinct"] <= 1:
                report["one_group"] = "all sessions are identical"
            else:
                report["one_group"] = "there are very few sessions to group them"
        elif all(merge["why"] == "same navigation" for merge in info["merges"]):
            report["one_group"] = "the groups navigate the same way"
        elif all(merge["why"].startswith("too small") for merge in info["merges"]):
            report["one_group"] = "the groups are too small"
        else:
            report["one_group"] = "the groups navigate the same way or are too small"

    # Renumber: 0 the biggest group; on a tie, the one that comes first in ids
    found = [labels[session] for session in ids]
    first_seen = {}
    for position, label in enumerate(found):
        first_seen.setdefault(label, position)
    sizes_by_label = {label: found.count(label) for label in first_seen}
    order = sorted(first_seen, key=lambda label: (-sizes_by_label[label], first_seen[label]))
    number = {label: n for n, label in enumerate(order)}

    groups = {session: number[label] for session, label in zip(ids, found)}
    report["sizes"] = [sizes_by_label[label] for label in order]
    return groups, report


def describe(report):
    """The text main.py writes after "Visit groups: "."""
    if report["sessions"] == 0:
        return "none (the log has no sessions); the plan is the chain's"
    if "one_group" in report:
        return f"1 ({report['one_group']}); the plan is the chain's"
    sizes = ", ".join(str(size) for size in report["sizes"])
    return f"{len(report['sizes'])} ({sizes} sessions)"


# --- One model per group (T-2.3) ---------------------------------------------------------------------

def status_cases(df):
    """How many cases each (state, HTTP code) pair has: {state: {"200": n, ...}}.

    They are counted as in build_status_transitions (markov.py): the requests with a session and with
    a status, before any filter. {} if the log has no sessions or no status column.
    """
    if not has_sessions(df) or "status" not in df.columns:
        return {}
    steps = get_steps(df)
    steps["next_key"] = steps["next_key"].fillna(END)
    steps = steps.dropna(subset=["status"])
    cases = {}
    for (state, status), n in steps.groupby(["key", "status"]).size().items():
        cases.setdefault(state, {})[str(int(status))] = int(n)
    return cases


def keep_frequent_statuses(status_transitions, cases, min_cases=MIN_STATUS_CASES):
    """A new dictionary with only the (state, code) pairs that have at least `min_cases` cases.

    It does not change the one it receives. A state left without any code is dropped: in JMeter, that state uses
    the general transitions of the model (next_request.groovy), the group's when the model is the group's.
    """
    kept = {}
    for state, statuses in status_transitions.items():
        frequent = {status: dict(probabilities) for status, probabilities in statuses.items()
                    if cases.get(state, {}).get(status, 0) >= min_cases}
        if frequent:
            kept[state] = frequent
    return kept


def build_group_models(df, groups, model, chain, default_pause_ms):
    """One model per group, in the order of the group numbers (0, 1, ...).

    - df: main.py's df_logs; groups: the one from find_visit_groups; model: main.py's general model;
    - chain: the build_markov_model arguments of the plan; default_pause_ms: the default pause.

    Each group is built with the same functions and the same arguments as main.py's general model,
    but only with the requests of its sessions (those without a session go into no group).
    Each item always has the five keys: weight (the group's share of sessions), start,
    transitions, status_transitions (only the pairs with MIN_STATUS_CASES cases or more, {} if none
    is left) and think_time_ms. The states, the bodies, the correlation, the session and max_steps do not go in the
    group: they are the general model's.
    """
    parts = []
    for group in sorted(set(groups.values())):
        members = {session for session, number in groups.items() if number == group}
        df_group = df[df["session_id"].isin(members)]
        group_model = build_markov_model(df_group, chain["min_probability"], model["max_steps"],
                                         endpoints=chain["endpoints"], jar_weight=chain["jar_weight"])
        think = add_default_pauses(build_think_times(df_group), group_model, default_pause_ms)
        status = keep_frequent_statuses(group_model["status_transitions"], status_cases(df_group))
        # The plan's Switch is a single one, built with the states of the general model
        if not set(group_model["states"]) <= set(model["states"]):
            raise ValueError("a group has states that are not in the general model: "
                             "the plan's Switch would not find them")
        parts.append({
            "weight": len(members) / len(groups),
            "start": group_model["start"],
            "transitions": group_model["transitions"],
            "status_transitions": status,
            "think_time_ms": think,
        })
    return parts


def describe_models(parts):
    """The text main.py writes below "Visit groups: ..." when there are group models."""
    counts = ", ".join(str(len(part["status_transitions"])) for part in parts)
    return (f"{len(parts)} group models; states with their own distribution per code "
            f"(at least {MIN_STATUS_CASES} cases): {counts}")
