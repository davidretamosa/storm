"""Mètriques del banc. Sempre el log original contra el trànsit generat.

Totes les funcions reben DataFrames de `parse_logs` (el log original i el trànsit que ha rebut el servidor
eco) i, per als fils actius, el .jtl de JMeter. Distàncies: 0 = idèntic.

- endpoints:  Jensen-Shannon (base 2, entre 0 i 1) entre el repartiment de peticions per endpoint;
- franja:     Jensen-Shannon entre la forma de la corba temporal: el log es parteix en franges d'una hora
              i el trànsit generat en el mateix nombre de franges iguals (la prova dura minuts, no hores);
              si el log no arriba a dues franges, NaN (no hi ha corba per comparar);
- pauses:     segons entre peticions consecutives d'una sessió, amb Wasserstein (s) i KS;
- sessions:   peticions per sessió i durada (s), amb Wasserstein i KS;
- seqüències: Jensen-Shannon entre els parells (petició, següent) incloent-hi l'inici i el final de sessió;
- fils actius: sessions simultànies del log contra fils actius del .jtl (mitjana i pic);
- primera petició: Jensen-Shannon entre la primera petició de cada sessió (banc de fidelitat, T-FID);
- tipus de visita: el model de grups de visit_groups ajustat sobre l'original; cada sessió generada va al grup
  més proper i es compara la proporció de cada grup amb Jensen-Shannon (T-FID);
- quantils dels bodies: per a cada camp numèric de cada petició, la distància entre els quantils 10, 25, 50,
  75 i 90, si el log porta bodies (T-FID);
- % de 2xx del trànsit (el de l'original surt al costat de cada resultat contra l'eco, T-FID).

scipy es carrega aquí dins: només el banc el necessita (és al requirements.txt).
"""
import numpy as np
import pandas as pd

START, END = "<inici>", "<fi>"


def _scipy():
    from scipy import stats
    from scipy.spatial import distance
    return stats, distance


def requests(df, ignore=()):
    """Les peticions que compten: sense les de `ignore` (p. ex. 'POST /api/sessions', fora del model)."""
    keys = df["method"] + " " + df["endpoint"]
    return df.assign(key=keys)[~keys.isin(list(ignore))].sort_values("timestamp", kind="stable")


def js_distance(a, b):
    """Jensen-Shannon (base 2) entre dos recomptes {clau: n}; les claus que falten valen 0."""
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
    """Recompte de peticions en `bins` franges iguals entre la primera i l'última."""
    seconds = (df["timestamp"] - df["timestamp"].min()).dt.total_seconds().to_numpy()
    span = seconds.max() if len(seconds) and seconds.max() > 0 else 1.0
    index = np.minimum((seconds / span * bins).astype(int), bins - 1)
    return dict(zip(*np.unique(index, return_counts=True)))


def hourly_distance(original, generated):
    hours = original["timestamp"].dt.floor("h")
    bins = max(1, int((hours.max() - hours.min()) / pd.Timedelta(hours=1)) + 1)
    if bins < 2:   # un log de menys d'una hora no té corba horària: un 0 aquí no voldria dir res
        return float("nan"), bins
    return js_distance(time_bins(original, bins), time_bins(generated, bins)), bins


def sessions(df):
    """Les peticions agrupades per sessió (les que no en tenen, fora)."""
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
    """Sessions obertes alhora (de la primera a l'última petició): mitjana ponderada pel temps i pic."""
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
    """Fils actius al .jtl (columna allThreads): mitjana, pic i la línia de temps per trams de `step_seconds`."""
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
    """{petició: quantes sessions comencen amb ella}."""
    counts = {}
    for group in sessions(df):
        key = group["key"].iloc[0]
        counts[key] = counts.get(key, 0) + 1
    return counts


def first_request_distance(original, generated):
    return js_distance(first_requests(original), first_requests(generated))


class VisitTypes:
    """Els tipus de visita de l'original (el model de grups de traffic_model/visit_groups.py).

    S'ajusta una vegada sobre l'original amb find_visit_groups, i el centre de cada grup es calcula en
    l'espai on agrupa el KMeans (cada columna de session_table amb mitjana 0 i desviació 1). Una sessió
    generada va al grup del centre més proper; les peticions que l'original no fa no compten (no tenen
    columna). Amb un sol grup, la distància és 0 per construcció: per això es diu quants grups hi ha.
    """

    def __init__(self, original_df):
        from sklearn.preprocessing import StandardScaler
        from traffic_model.visit_groups import find_visit_groups, has_sessions, session_table

        self.groups_n, self.reason, self.proportions = 0, None, {}
        if not has_sessions(original_df):
            self.reason = "l'original no té sessions"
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
        """{grup: sessions generades que hi van}."""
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
MIN_BODY_VALUES = 5   # amb menys valors d'un camp, els quantils no diuen res


def body_numbers(df):
    """{(petició, camp): [valors]} dels camps numèrics dels bodies (els booleans no compten)."""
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
    """Per a cada camp numèric de l'original (amb prou valors), la distància entre els seus quantils.

    Distància d'un camp = mitjana de |quantil original - quantil generat| sobre QUANTILES, dividida per
    l'amplada de l'original (quantil 90 - quantil 10; si és 0, el valor absolut de la mediana, o 1), amb un
    topall d'1: 0 = els mateixos quantils, 1 = res a veure. Un camp de l'original que el trànsit generat no
    porta (o no prou vegades) val 1, perquè deixar de fer una petició no millori la nota (`missing`).
    `mean` és la mitjana sobre tots els camps de l'original amb prou valors; `mean_present`, només sobre els
    que surten als dos.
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
    """% de peticions amb resposta 2xx (NaN si el log no porta codis)."""
    if "status" not in df.columns:
        return float("nan")
    status = pd.to_numeric(df["status"], errors="coerce").dropna()
    if status.empty:
        return float("nan")
    return float(status.between(200, 299).mean() * 100)


def fidelity(original_df, generated_df, jtl=None, ignore=(), visit_types=None):
    """Totes les mètriques de fidelitat d'una execució. `visit_types`: un VisitTypes de l'original (opcional)."""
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
    """Percentatge de 2xx per sampler i en total (el que la app real accepta)."""
    if jtl is None or jtl.empty:
        return {"total": float("nan"), "samples": 0, "by_sampler": {}}
    ok = jtl["responseCode"].str.startswith("2")
    by_sampler = {}
    for label, group in jtl.assign(ok=ok).groupby("label"):
        by_sampler[label] = {"samples": int(len(group)), "pct_2xx": float(group["ok"].mean() * 100),
                             "codes": group["responseCode"].value_counts().to_dict()}
    return {"total": float(ok.mean() * 100), "samples": int(len(jtl)), "by_sampler": by_sampler}


def confidence_interval(values, level=0.95):
    """Mitjana i interval de confiança (t de Student) d'una llista de valors."""
    stats, _ = _scipy()
    values = np.array([v for v in values if v == v], dtype=float)  # fora els NaN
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
    """Les distribucions d'un trànsit, per dibuixar-les a l'informe (bench/informe_fidelitat.py).

    `bins`: en quantes franges iguals es parteix el temps (les hores de l'original, `hourly_bins`).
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
