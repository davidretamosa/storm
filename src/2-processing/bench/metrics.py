"""Bench metrics. Always the original log against the generated traffic.

All the functions receive `parse_logs` DataFrames (the original log and the traffic the echo server
has received) and, for the active threads, JMeter's .jtl. Distances: 0 = identical.

- endpoints:  Jensen-Shannon (base 2, between 0 and 1) between the distribution of requests per endpoint;
- slot:       Jensen-Shannon between the shapes of the time curve: the log is split into one-hour slots
              and the generated traffic into the same number of equal slots (the test lasts minutes, not hours);
              if the log does not reach two slots, NaN (there is no curve to compare);
- pauses:     seconds between consecutive requests of a session, with Wasserstein (s) and KS;
- sessions:   requests per session and duration (s), with Wasserstein and KS;
- sequences:  Jensen-Shannon between the pairs (request, next one) including session start and end;
- active threads: concurrent sessions of the log against active threads of the .jtl (mean and peak);
- first request: Jensen-Shannon between the first request of each session (fidelity bench, T-FID);
- visit type: the visit_groups groups model fitted on the original; each generated session goes to the
  closest group and the proportion of each group is compared with Jensen-Shannon (T-FID);
- body quantiles: for each numeric field of each request, the distance between quantiles 10, 25, 50,
  75 and 90, if the log carries bodies (T-FID);
- % of 2xx of the traffic (the original's appears next to each result against the echo server, T-FID).

scipy is loaded in here: only the bench needs it (it is in requirements.txt).
"""
import numpy as np
import pandas as pd

START, END = "<inici>", "<fi>"


def _scipy():
    from scipy import stats
    from scipy.spatial import distance
    return stats, distance


def requests(df, ignore=()):
    """The requests that count: without those of `ignore` (e.g. 'POST /api/sessions', outside the model)."""
    keys = df["method"] + " " + df["endpoint"]
    return df.assign(key=keys)[~keys.isin(list(ignore))].sort_values("timestamp", kind="stable")


def js_distance(a, b):
    """Jensen-Shannon (base 2) between two counts {key: n}; the missing keys are worth 0."""
    _, distance = _scipy()
    keys = sorted(set(a) | set(b))
    p = np.array([a.get(k, 0) for k in keys], dtype=float)
    q = np.array([b.get(k, 0) for k in keys], dtype=float)
    if p.sum() == 0 or q.sum() == 0:
        return float("nan")
    return float(distance.jensenshannon(p / p.sum(), q / q.sum(), base=2))


def endpoint_distance(original, generated):
    return js_distance(original["key"].value_counts().to_dict(), generated["key"].value_counts().to_dict())


def time_bins(df, bins):
    """Count of requests in `bins` equal slots between the first and the last one."""
    seconds = (df["timestamp"] - df["timestamp"].min()).dt.total_seconds().to_numpy()
    span = seconds.max() if len(seconds) and seconds.max() > 0 else 1.0
    index = np.minimum((seconds / span * bins).astype(int), bins - 1)
    return dict(zip(*np.unique(index, return_counts=True)))


def hourly_distance(original, generated):
    hours = original["timestamp"].dt.floor("h")
    bins = max(1, int((hours.max() - hours.min()) / pd.Timedelta(hours=1)) + 1)
    if bins < 2:   # a log shorter than an hour has no hourly curve: a 0 here would mean nothing
        return float("nan"), bins
    return js_distance(time_bins(original, bins), time_bins(generated, bins)), bins


def sessions(df):
    """The requests grouped by session (those without one, left out)."""
    return [group for _, group in df.dropna(subset=["session_id"]).groupby("session_id", sort=False)]


def pauses(df):
    values = []
    for group in sessions(df):
        values.extend(group["timestamp"].diff().dt.total_seconds().dropna().tolist())
    return np.array(values)


def session_lengths(df):
    return np.array([len(group) for group in sessions(df)])


def session_durations(df):
    return np.array([(g["timestamp"].max() - g["timestamp"].min()).total_seconds() for g in sessions(df)])


def bigrams(df):
    counts = {}
    for group in sessions(df):
        keys = [START, *group["key"].tolist(), END]
        for pair in zip(keys, keys[1:]):
            counts[pair] = counts.get(pair, 0) + 1
    return counts


def compare_samples(a, b):
    stats, _ = _scipy()
    if len(a) == 0 or len(b) == 0:
        return {"wasserstein": float("nan"), "ks": float("nan"), "median_original": float("nan"),
                "median_generated": float("nan")}
    return {
        "wasserstein": float(stats.wasserstein_distance(a, b)),
        "ks": float(stats.ks_2samp(a, b).statistic),
        "median_original": float(np.median(a)),
        "median_generated": float(np.median(b)),
    }


def concurrent_sessions(df):
    """Sessions open at the same time (from the first to the last request): time-weighted mean and peak."""
    events = []
    for group in sessions(df):
        events.append((group["timestamp"].min(), 1))
        events.append((group["timestamp"].max(), -1))
    if not events:
        return {"mean": float("nan"), "peak": 0}
    events.sort(key=lambda e: (e[0], -e[1]))
    level, peak, area = 0, 0, 0.0
    previous = events[0][0]
    for time, change in events:
        area += level * (time - previous).total_seconds()
        level += change
        peak = max(peak, level)
        previous = time
    total = (events[-1][0] - events[0][0]).total_seconds()
    return {"mean": area / total if total > 0 else float(peak), "peak": peak}


def active_threads(jtl, step_seconds=10):
    """Active threads in the .jtl (allThreads column): mean, peak and the timeline in stretches of `step_seconds`."""
    if jtl is None or jtl.empty:
        return {"mean": float("nan"), "peak": 0, "timeline": [], "requests_timeline": []}
    seconds = (jtl["timeStamp"] - jtl["timeStamp"].min()) / 1000.0
    step = (seconds // step_seconds).astype(int)
    timeline = jtl.groupby(step)["allThreads"].max()
    requests_per_step = jtl.groupby(step).size()
    return {
        "mean": float(jtl["allThreads"].mean()),
        "peak": int(jtl["allThreads"].max()),
        "last_request_s": float(seconds.max()),
        "timeline": [[int(i) * step_seconds, int(v)] for i, v in timeline.items()],
        "requests_timeline": [[int(i) * step_seconds, int(v)] for i, v in requests_per_step.items()],
    }


def first_requests(df):
    """{request: how many sessions start with it}."""
    counts = {}
    for group in sessions(df):
        key = group["key"].iloc[0]
        counts[key] = counts.get(key, 0) + 1
    return counts


def first_request_distance(original, generated):
    return js_distance(first_requests(original), first_requests(generated))


class VisitTypes:
    """The visit types of the original (the groups model of traffic_model/visit_groups.py).

    It is fitted once on the original with find_visit_groups, and the centre of each group is computed in
    the space where KMeans groups (each session_table column with mean 0 and deviation 1). A generated
    session goes to the group of the closest centre; the requests the original does not make do not count (they have no
    column). With a single group, the distance is 0 by construction: that is why the number of groups is given.
    """

    def __init__(self, original_df):
        from sklearn.preprocessing import StandardScaler
        from traffic_model.visit_groups import find_visit_groups, has_sessions, session_table

        self.groups_n, self.reason, self.proportions = 0, None, {}
        if not has_sessions(original_df):
            self.reason = "the original has no sessions"
            return
        groups, report = find_visit_groups(original_df)
        ids, _, matrix, self.names = session_table(original_df)
        labels = np.array([groups[i] for i in ids])
        self.scaler = StandardScaler().fit(matrix)
        scaled = self.scaler.transform(matrix)
        self.groups_n = int(labels.max()) + 1
        self.centers = np.array([scaled[labels == g].mean(axis=0) for g in range(self.groups_n)])
        self.proportions = {g: int((labels == g).sum()) for g in range(self.groups_n)}
        self.reason = report.get("one_group")

    def assign(self, generated_df):
        """{group: generated sessions that go to it}."""
        from traffic_model.visit_groups import has_sessions, session_table

        if self.groups_n == 0 or not has_sessions(generated_df):
            return {}
        _, _, matrix, names = session_table(generated_df)
        table = pd.DataFrame(matrix, columns=names).reindex(columns=self.names, fill_value=0.0)
        scaled = self.scaler.transform(table.to_numpy(dtype=float))
        nearest = ((scaled[:, None, :] - self.centers[None, :, :]) ** 2).sum(axis=2).argmin(axis=1)
        return {int(g): int((nearest == g).sum()) for g in range(self.groups_n)}

    def distance(self, generated_df):
        generated = self.assign(generated_df)
        return {"js": js_distance(self.proportions, generated) if generated else float("nan"),
                "groups": self.groups_n, "original": self.proportions, "generated": generated,
                "one_group_reason": self.reason}


QUANTILES = (10, 25, 50, 75, 90)
MIN_BODY_VALUES = 5   # with fewer values of a field, the quantiles say nothing


def body_numbers(df):
    """{(request, field): [values]} of the numeric fields of the bodies (booleans do not count)."""
    values = {}
    if "body" not in df.columns:
        return values
    for key, body in zip(df["key"], df["body"]):
        if not isinstance(body, dict):
            continue
        for field, value in body.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value == value:
                values.setdefault((key, field), []).append(float(value))
    return values


def body_quantile_distance(original, generated):
    """For each numeric field of the original (with enough values), the distance between its quantiles.

    Distance of a field = mean of |original quantile - generated quantile| over QUANTILES, divided by
    the width of the original (quantile 90 - quantile 10; if it is 0, the absolute value of the median, or 1), with a
    cap of 1: 0 = the same quantiles, 1 = nothing to do with it. A field of the original the generated traffic does not
    carry (or not often enough) is worth 1, so that not making a request does not improve the score (`missing`).
    `mean` is the mean over all the fields of the original with enough values; `mean_present`, only over those
    that appear in both.
    """
    a, b = body_numbers(original), body_numbers(generated)
    fields, missing = {}, []
    for field, values in sorted(a.items()):
        if len(values) < MIN_BODY_VALUES:
            continue
        qa = np.percentile(values, QUANTILES)
        if len(b.get(field, [])) < MIN_BODY_VALUES:
            missing.append(f"{field[0]} · {field[1]}")
            continue
        qb = np.percentile(b[field], QUANTILES)
        width = qa[-1] - qa[0] or abs(qa[2]) or 1.0
        fields[f"{field[0]} · {field[1]}"] = {
            "distance": float(min(1.0, np.mean(np.abs(qa - qb)) / width)),
            "original": [float(q) for q in qa], "generated": [float(q) for q in qb]}
    present = [f["distance"] for f in fields.values()]
    every = present + [1.0] * len(missing)
    return {"mean": float(np.mean(every)) if every else float("nan"),
            "mean_present": float(np.mean(present)) if present else float("nan"), "fields": fields,
            "missing": missing}


def pct_2xx(df):
    """% of requests with a 2xx response (NaN if the log carries no codes)."""
    if "status" not in df.columns:
        return float("nan")
    status = pd.to_numeric(df["status"], errors="coerce").dropna()
    if status.empty:
        return float("nan")
    return float(status.between(200, 299).mean() * 100)


def fidelity(original_df, generated_df, jtl=None, ignore=(), visit_types=None):
    """All the fidelity metrics of a run. `visit_types`: a VisitTypes of the original (optional)."""
    original = requests(original_df, ignore)
    generated = requests(generated_df, ignore)
    hourly, bins = hourly_distance(original, generated)
    return {
        "requests_original": int(len(original)),
        "requests_generated": int(len(generated)),
        "endpoint_js": endpoint_distance(original, generated),
        "hourly_js": hourly,
        "hourly_bins": bins,
        "pauses": compare_samples(pauses(original), pauses(generated)),
        "session_length": compare_samples(session_lengths(original), session_lengths(generated)),
        "session_duration": compare_samples(session_durations(original), session_durations(generated)),
        "sessions_original": len(sessions(original)),
        "sessions_generated": len(sessions(generated)),
        "sequence_js": js_distance(bigrams(original), bigrams(generated)),
        "concurrency_original": concurrent_sessions(original),
        "concurrency_generated": concurrent_sessions(generated),
        "active_threads": active_threads(jtl),
        "first_request_js": first_request_distance(original, generated),
        "visit_types": visit_types.distance(generated) if visit_types is not None else None,
        "body_quantiles": body_quantile_distance(original, generated),
        "pct_2xx_original": pct_2xx(original),
        "pct_2xx_generated": pct_2xx(generated),
    }


def acceptance(jtl):
    """Percentage of 2xx per sampler and in total (what the real app accepts)."""
    if jtl is None or jtl.empty:
        return {"total": float("nan"), "samples": 0, "by_sampler": {}}
    ok = jtl["responseCode"].str.startswith("2")
    by_sampler = {}
    for label, group in jtl.assign(ok=ok).groupby("label"):
        by_sampler[label] = {"samples": int(len(group)), "pct_2xx": float(group["ok"].mean() * 100),
                             "codes": group["responseCode"].value_counts().to_dict()}
    return {"total": float(ok.mean() * 100), "samples": int(len(jtl)), "by_sampler": by_sampler}


def confidence_interval(values, level=0.95):
    """Mean and confidence interval (Student's t) of a list of values."""
    stats, _ = _scipy()
    values = np.array([v for v in values if v == v], dtype=float)  # NaNs out
    if len(values) == 0:
        return {"n": 0, "mean": float("nan"), "low": float("nan"), "high": float("nan")}
    mean = float(values.mean())
    if len(values) < 2:
        return {"n": 1, "mean": mean, "low": float("nan"), "high": float("nan")}
    half = float(stats.t.ppf((1 + level) / 2, len(values) - 1) * values.std(ddof=1) / np.sqrt(len(values)))
    return {"n": int(len(values)), "mean": mean, "low": mean - half, "high": mean + half}


PROFILE_QUANTILES = tuple(range(0, 101, 5))


def _quantiles(values):
    return [float(q) for q in np.percentile(values, PROFILE_QUANTILES)] if len(values) else []


def profile(df, bins=1, ignore=()):
    """The distributions of a traffic, to plot them in the report (bench/informe_fidelitat.py).

    `bins`: how many equal slots the time is split into (the hours of the original, `hourly_bins`).
    """
    traffic = requests(df, ignore)
    if traffic.empty:
        return {"requests": 0}
    return {
        "requests": int(len(traffic)),
        "endpoints": traffic["key"].value_counts().to_dict(),
        "first_request": first_requests(traffic),
        "bigrams": {f"{a} → {b}": n for (a, b), n in bigrams(traffic).items()},
        "pauses_s": _quantiles(pauses(traffic)),
        "session_length": _quantiles(session_lengths(traffic)),
        "session_duration_s": _quantiles(session_durations(traffic)),
        "time_shape": {int(k): int(v) for k, v in time_bins(traffic, max(1, bins)).items()},
        "pct_2xx": pct_2xx(traffic),
    }
