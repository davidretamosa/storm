"""Visit groups (--visit-groups): the table of each session, the KMeans and the plan (T-2.1), the three rules
that merge and validate the groups (T-2.2), the model of each group (T-2.3) and the group picker in the .jmx (T-2.4).

The synthetic logs use made-up endpoints (/a, /b...): the improvement knows nothing about any app.
"""
import copy
import json
import math
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

import sklearn.cluster
import sklearn.metrics

from bench.jmeter import jmeter_binary
from bench.tests.support import BANKAPP, JAR, ROOT, generate, sha256
from jmx_generator.generator import CHUNK, GROUP_KEYS, TEMPLATES_DIR, _groovy_text, generate_jmx
from log_parser.parser import parse_logs
from main import pause_range
from traffic_model import visit_groups
from traffic_model.markov import END, build_markov_model, build_status_transitions
from traffic_model.think_time import DEFAULT_PAUSE_MS, add_default_pauses, build_think_times
from traffic_model.visit_groups import (
    CREATES, FLOOR, FOLDS, LENGTH, MAX_GROUPS, MIN_GROUP, MIN_STATUS_CASES, PAUSE, RATE_4XX, SAME_NAVIGATION,
    SEED, START, build_group_models, cluster_sessions, describe, describe_models, find_visit_groups,
    group_labels, heldout_gain, js_distance, keep_frequent_statuses, log_likelihood, merge_alike, navigation,
    session_table, split, status_cases,
)

T0 = datetime(2026, 10, 1, 9, 0, tzinfo=timezone.utc)


def write_log(path, sessions, without_id=()):
    """sessions: [[(method, endpoint, code, seconds since the start of the session), ...], ...], one every minute.

    The sessions in `without_id` (by position) are written without a sessionId, and a None code, without status.
    """
    lines = []
    for n, requests in enumerate(sessions):
        start = T0 + timedelta(minutes=n)
        for method, endpoint, status, seconds in requests:
            entry = {
                "timestamp": (start + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z"),
                "sessionId": f"s{n}", "userId": 1, "method": method, "endpoint": endpoint, "path": endpoint,
                "status": status, "durationMs": 5, "body": None}
            if n in without_id:
                del entry["sessionId"]
            if status is None:
                del entry["status"]
            lines.append(json.dumps(entry))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def visit(keys, pause, status=200):
    return [(*key.split(" "), status, i * pause) for i, key in enumerate(keys)]


def readers(count):
    """Visits that only read: GET /a -> GET /b, with pauses of 2 to 4 s."""
    return [visit(["GET /a", "GET /b"], 2 + n % 3) for n in range(count)]


def writers(count):
    """Visits that create: GET /a -> POST /c -> GET /b -> POST /d, with 201 and pauses of 3 to 6 s."""
    return [visit(["GET /a", "POST /c", "GET /b", "POST /d"], 3 + n % 4, status=201) for n in range(count)]


def two_kinds(shared=True):
    """30 readers and 30 creators, alternating (s0 reader, s1 creator, ...).

    With `shared`, both go through the same states (/a and /b) and a single chain mixes them (it generates
    GET /a -> GET /b -> POST /d, which nobody does); without it, they share no request."""
    if shared:
        others = writers(30)
    else:
        others = [visit(["POST /c", "GET /d", "POST /c"], 3 + n % 4, status=201) for n in range(30)]
    return [s for pair in zip(readers(30), others) for s in pair]


def one_kind_two_paces():
    """60 visits that navigate the same way (GET /a -> GET /b -> GET /c), some fast (1 s) and others slow (60 s)."""
    return [visit(["GET /a", "GET /b", "GET /c"], 1 if n % 2 else 60) for n in range(60)]


def one_random_chain(n=400, seed=1):
    """Visits from a single random chain: one type only, but with very different sequences (the
    consultancy's control: the KMeans finds groups that do not exist)."""
    rng = np.random.default_rng(seed)
    keys = ["GET /a", "GET /b", "POST /c"]
    sessions = []
    for _ in range(n):
        sequence = [keys[rng.integers(3)]]
        while rng.random() < 0.6 and len(sequence) < 12:
            sequence.append(keys[rng.integers(3)])
        sessions.append(visit(sequence, 2))
    return sessions


def groups_of(tmp_path, sessions, name="log.jsonl"):
    return find_visit_groups(parse_logs(write_log(tmp_path / name, sessions)))


# --- The table of each session ------------------------------------------------------------------------

def test_features_one_row_per_session(tmp_path):
    """One row per session, with what it does, how much, the pause, the 4xx and whether it creates something."""
    log = write_log(tmp_path / "log.jsonl", [
        [("GET", "/a", 200, 0), ("GET", "/a", 200, 2), ("POST", "/b", 201, 6)],
        [("GET", "/a", 404, 0)],
    ])
    ids, sequences, matrix, names = session_table(parse_logs(log))

    assert ids == ["s0", "s1"]
    assert sequences == {"s0": ["GET /a", "GET /a", "POST /b"], "s1": ["GET /a"]}
    first = dict(zip(names, matrix[0]))
    assert first["GET /a"] == 2
    assert first["POST /b"] == 1
    assert first[LENGTH] == 3
    assert first[CREATES] == 1
    assert first[PAUSE] == np.log1p(3)
    assert first[RATE_4XX] == 0
    second = dict(zip(names, matrix[1]))
    assert second[RATE_4XX] == 1
    assert second[PAUSE] == 0      # a single request: no pause
    assert second[CREATES] == 0

    # Order of appearance (not alphabetical: s10 goes after s9) and only 400-499 is 4xx, only 201 creates
    codes = [200, 202, 500, 499, 400]
    sessions = [visit(["GET /a"], 1)] * 11 + [[("GET", "/a", code, i) for i, code in enumerate(codes)]]
    ids, _, matrix, names = session_table(parse_logs(write_log(tmp_path / "codes.jsonl", sessions)))
    assert ids == [f"s{n}" for n in range(12)]
    last = dict(zip(names, matrix[-1]))
    assert last[RATE_4XX] == 2 / 5
    assert last[CREATES] == 0


def test_features_without_status_have_no_nan(tmp_path):
    """Without a status field (or without the column), the 4xx and the creations are 0 and there is no NaN."""
    df = parse_logs(write_log(tmp_path / "log.jsonl", [visit(["GET /a", "GET /b"], 2, status=None)] * 3))
    for table in (df, df.drop(columns=["status"])):
        _, _, matrix, names = session_table(table)
        assert not np.isnan(matrix).any()
        assert (matrix[:, names.index(RATE_4XX)] == 0).all()
        assert (matrix[:, names.index(CREATES)] == 0).all()


# --- Logs without sessions or mixed ---------------------------------------------------------------------

def test_no_sessions_makes_no_groups(tmp_path):
    """A log without sessionId (or no log) makes no groups, and does not fail."""
    sessions = two_kinds()
    df = parse_logs(write_log(tmp_path / "log.jsonl", sessions, without_id=range(len(sessions))))
    assert df["session_id"].isna().all()

    for logs in (df, None):
        groups, report = find_visit_groups(logs)
        assert groups == {}
        assert report["sessions"] == 0
        assert report["one_group"] == "the log has no sessions"
        assert describe(report) == "none (the log has no sessions); the plan is the chain's"


def test_mixed_log_groups_only_sessions(tmp_path):
    """Requests without a sessionId do not go into the clustering."""
    sessions = two_kinds()
    df = parse_logs(write_log(tmp_path / "log.jsonl", sessions, without_id=range(0, len(sessions), 5)))
    groups, report = find_visit_groups(df)

    expected = set(df["session_id"].dropna())
    assert set(groups) == expected
    assert report["sessions"] == len(expected) == len(sessions) - len(range(0, len(sessions), 5))


# --- The KMeans --------------------------------------------------------------------------------------

def test_cluster_sessions_separates_two_blobs():
    """Two well-separated point clouds: k = 2 and each cloud in its group, the same on every call."""
    rng = np.random.default_rng(1)
    matrix = np.vstack([rng.normal(0, 0.5, (20, 2)), rng.normal(10, 0.5, (20, 2))])

    labels, k, _ = cluster_sessions(matrix)
    assert k == 2
    assert len(set(labels[:20])) == 1
    assert len(set(labels[20:])) == 1
    assert labels[0] != labels[20]
    again, _, _ = cluster_sessions(matrix)
    assert list(again) == list(labels)

    noise = rng.normal(0, 1, (200, 5))
    assert list(cluster_sessions(noise)[0]) == list(cluster_sessions(noise)[0])

    # Without StandardScaler, the KMeans would split by the noise column (scale 100) and not by the one that separates (0 / 0.1)
    small = np.repeat([0.0, 0.1], 20) + rng.normal(0, 0.001, 40)
    scaled_matters = np.column_stack([small, rng.normal(0, 100, 40)])
    labels, k, _ = cluster_sessions(scaled_matters, max_groups=2)
    assert k == 2
    assert len(set(labels[:20])) == 1 and len(set(labels[20:])) == 1 and labels[0] != labels[20]


def test_cluster_sessions_picks_the_best_silhouette(tmp_path, monkeypatch):
    """All k from 2 to top are tried and the one with the highest silhouette is picked (the smallest on a tie)."""
    assert (SEED, MAX_GROUPS, visit_groups.KMEANS_RUNS, visit_groups.SILHOUETTE_SAMPLE) == (0, 8, 10, 3000)
    _, _, matrix, _ = session_table(parse_logs(write_log(tmp_path / "log.jsonl", two_kinds())))
    top = min(MAX_GROUPS, len(np.unique(matrix, axis=0)), len(matrix) - 1)

    _, k, silhouettes = cluster_sessions(matrix)
    assert list(silhouettes) == list(range(2, top + 1))
    assert all(-1 <= value <= 1 for value in silhouettes.values())
    best = max(silhouettes.values())
    assert k == min(key for key, value in silhouettes.items() if value == best)

    # Forced tie (same silhouette for every k): the smallest k. And the silhouette sample:
    # with more rows than SILHOUETTE_SAMPLE, a fixed sample; with fewer, all of them.
    calls = []
    kmeans = []
    real_kmeans = sklearn.cluster.KMeans

    # The spy is not a subclass (T-R, risk 5.6 of T-2.1): it accepts any call, positional or not,
    # records it and creates the real KMeans. A subclass with only **kwargs broke with a positional argument.
    def spy(*args, **kwargs):
        kmeans.append((args, kwargs))
        return real_kmeans(*args, **kwargs)

    monkeypatch.setattr(sklearn.cluster, "KMeans", spy)

    def flat(scaled, labels, sample_size=None, random_state=None):
        calls.append((len(scaled), sample_size, random_state))
        return 0.5

    monkeypatch.setattr(sklearn.metrics, "silhouette_score", flat)
    assert cluster_sessions(matrix)[1] == 2
    assert all(call == (len(matrix), None, SEED) for call in calls)
    assert kmeans == [((), {"n_clusters": k, "n_init": 10, "random_state": SEED}) for k in range(2, top + 1)]
    calls.clear()
    monkeypatch.setattr(visit_groups, "SILHOUETTE_SAMPLE", len(matrix))   # n == sample: all rows
    cluster_sessions(matrix)
    assert calls and all(call == (len(matrix), None, SEED) for call in calls)
    calls.clear()
    monkeypatch.setattr(visit_groups, "SILHOUETTE_SAMPLE", len(matrix) - 1)
    cluster_sessions(matrix)
    assert all(call == (len(matrix), len(matrix) - 1, SEED) for call in calls)


def test_two_clear_kinds_are_never_mixed(tmp_path):
    """Readers and creators never fall in the same group. k = 2 is not fixed: with discrete pauses the silhouette
    may prefer a bigger k (rule 1 of T-2.2 merges the groups that navigate the same way, and the text gives the
    groups that remain, not k)."""
    groups, report = groups_of(tmp_path, two_kinds())

    assert report["k"] >= 2
    assert "one_group" not in report
    kinds = {}
    for session, group in groups.items():
        kinds.setdefault(group, set()).add("reader" if int(session[1:]) % 2 == 0 else "writer")
    assert all(len(found) == 1 for found in kinds.values())
    assert describe(report) == f"{len(report['sizes'])} ({', '.join(map(str, report['sizes']))} sessions)"


def test_identical_sessions_are_one_group(tmp_path):
    """15 identical sessions: a single group, without KMeans."""
    groups, report = groups_of(tmp_path, [visit(["GET /a", "GET /b"], 2)] * 15)

    assert report["k"] == 1
    assert set(groups.values()) == {0}
    assert len(groups) == 15
    assert report["one_group"] == "all sessions are identical"
    assert describe(report) == f"1 ({report['one_group']}); the plan is the chain's"

    # With 1 or 2 (different) sessions there is no clustering: they are fewer than 2 * FOLDS (T-2.2)
    for few in ([visit(["GET /a"], 1)], [visit(["GET /a"], 1), visit(["GET /b", "POST /c"], 9, status=404)]):
        groups, report = groups_of(tmp_path, few, f"few{len(few)}.jsonl")
        assert "k" not in report
        assert report["one_group"] == f"too few sessions ({len(few)}) to validate groups"
        assert set(groups.values()) == {0}
        assert len(groups) == len(few)


def test_same_log_same_groups(tmp_path):
    """The same log always gives the same groups."""
    assert groups_of(tmp_path, two_kinds(), "a.jsonl") == groups_of(tmp_path, two_kinds(), "b.jsonl")


def test_groups_numbered_by_size(tmp_path):
    """Group 0 is the biggest: with 40 readers and 20 creators, it only has readers. The creators go
    first in the log, so that the group that appears first is not the biggest."""
    groups, report = groups_of(tmp_path, writers(20) + readers(40))

    members = [int(session[1:]) for session, group in groups.items() if group == 0]
    assert members and all(n >= 20 for n in members)
    assert report["sizes"][0] == max(report["sizes"]) == len(members)
    assert report["sizes"] == sorted(report["sizes"], reverse=True)



def test_groups_numbered_by_size_ties(tmp_path, monkeypatch):
    """If two groups have the same size, the one that appears first in the log goes first. The tie is forced
    without depending on the KMeans (T-R, risk 5.6 of T-2.1: the test required this version of scikit-learn
    to give groups of the same size): the clustering gives 30 creators (first in the log, with the highest
    number) and 30 readers, and the gate lets them through."""
    cut = {"value": 30}

    def fixed(df, ids, seed=SEED):
        # The first `cut` of the log (the creators) with label 1, the rest with 0
        labels = {session: (1 if int(session[1:]) < cut["value"] else 0) for session in ids}
        return labels, {"k": 2, "silhouettes": {2: 1.0}, "merges": [], "distinct": 2}

    monkeypatch.setattr(visit_groups, "group_labels", fixed)
    monkeypatch.setattr(visit_groups, "heldout_gain", lambda df, ids, chain: [1.0] * FOLDS)
    groups, report = groups_of(tmp_path, writers(30) + readers(30), "ties.jsonl")
    assert report["sizes"] == [30, 30]
    assert {session for session, group in groups.items() if group == 0} == {f"s{n}" for n in range(30)}

    # Control: without a tie (29 creators first, 31 readers), 0 is the biggest even if it comes later
    cut["value"] = 29
    groups, report = groups_of(tmp_path, writers(29) + readers(31), "no_tie.jsonl")
    assert report["sizes"] == [31, 29]
    assert {session for session, group in groups.items() if group == 0} == {f"s{n}" for n in range(29, 60)}


# --- The plan ----------------------------------------------------------------------------------------

def test_plan_without_sessions_is_the_chain_plan(tmp_path):
    """Without sessions (log without sessionId, or only --jar), --visit-groups leaves the plan as the chain's."""
    sessions = two_kinds()
    log = str(write_log(tmp_path / "log.jsonl", sessions, without_id=range(len(sessions))))

    for inputs in (["--logs", log], ["--jar", JAR]):
        plain = generate([*inputs, "--sin-ia"], tmp_path / "plain.jmx")
        grouped = generate([*inputs, "--sin-ia", "--visit-groups"], tmp_path / "grouped.jmx")
        assert sha256(plain) == sha256(grouped)

    # Without the flag, main.py does not load scikit-learn or create other files; with the flag, the output is the same
    # plus a single "Visit groups: ..." line, and stderr is the same as without the flag (T-R, risk 5.6 of
    # T-2.1: it used to require stderr == "", which would fail with a new pandas, numpy or scikit-learn warning from
    # the team's code, which runs with and without the flag)
    script = ("import runpy, sys; sys.argv = ['main.py', *sys.argv[1:]]; runpy.run_path('main.py', run_name='__main__'); "
              "print('SKLEARN', any(name.split('.')[0] == 'sklearn' for name in sys.modules))")

    def run(inputs, folder):
        folder.mkdir()
        result = subprocess.run([sys.executable, "-c", script, *inputs, "--output", str(folder / "plan.jmx")],
                                cwd=ROOT, env={**os.environ, "PYTHONHASHSEED": "0"}, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        assert "Traceback" not in result.stderr, result.stderr
        assert [path.name for path in folder.iterdir()] == ["plan.jmx"]
        # The "AI layer: …" summary line (D-8, Addenda 5) says "groups no" or "groups yes": it does not count;
        # nor does the improvements diagnostics line (T-L), which also says whether the groups are on
        return ([line for line in result.stdout.replace(str(folder), "<out>").splitlines()
                 if not line.startswith(("AI layer: ", "Improvements diagnostics: "))],
                result.stderr.replace(str(folder), "<out>"))

    for n, inputs in enumerate((["--logs", BANKAPP, "--session"], ["--jar", JAR], ["--logs", log])):
        off, off_stderr = run([*inputs, "--sin-ia"], tmp_path / f"off{n}")
        on, on_stderr = run([*inputs, "--sin-ia", "--visit-groups"], tmp_path / f"on{n}")
        assert on_stderr == off_stderr
        assert "SKLEARN False" in off
        assert not any("Visit groups" in line for line in off)
        extra = [line for line in on if line.startswith("Visit groups: ")]
        assert len(extra) == 1
        assert [line for line in on if line != extra[0] and not line.startswith("SKLEARN")] == \
               [line for line in off if not line.startswith("SKLEARN")]


# --- The three rules (T-2.2) ------------------------------------------------------------------------

def gate_text():
    return "the groups do not predict new visits better than a single model"


def hand_gain(df, fold=0):
    """The gain of a fold, by hand with the brief's formula: the mean, over the test sessions, of the
    mixture (logaddexp of log(weight) + log P according to each group) minus log P according to a single chain."""
    ids, sequences, _, _ = session_table(df)
    train, test = split(ids)[fold]
    labels, _ = group_labels(df, train)
    one = visit_groups.build_markov_model(df[df["session_id"].isin(train)])
    parts = []
    for group in sorted(set(labels.values())):
        members = [s for s in train if labels[s] == group]
        parts.append((len(members) / len(train), visit_groups.build_markov_model(df[df["session_id"].isin(members)])))
    return np.mean([
        np.logaddexp.reduce([np.log(w) + log_likelihood(sequences[s], m) for w, m in parts])
        - log_likelihood(sequences[s], one)
        for s in test])


def test_js_distance_known_values():
    """Base-2 Jensen-Shannon with the root (like scipy): 0 if spread the same way, 1 with nothing in common, and
    {x: 1} against {x: 1, y: 1} gives √0.311278 (computed by hand). And the pairs navigation() counts."""
    assert js_distance(Counter(x=1, y=3), Counter(x=2, y=6)) == pytest.approx(0, abs=1e-12)
    assert js_distance(Counter(x=1), Counter(y=5)) == pytest.approx(1, abs=1e-12)
    assert js_distance(Counter(x=1), Counter(x=1, y=1)) == pytest.approx(0.55792, abs=1e-5)
    assert js_distance(Counter(x=1), Counter(x=1, y=1)) == pytest.approx(math.sqrt(0.311278), abs=1e-6)
    assert js_distance(Counter(x=1, y=1), Counter(x=1)) == js_distance(Counter(x=1), Counter(x=1, y=1))

    assert navigation([["GET /a", "GET /b"], ["GET /a"]]) == Counter({
        (START, "GET /a"): 2, ("GET /a", "GET /b"): 1, ("GET /b", END): 1, ("GET /a", END): 1})


def test_one_kind_with_two_paces_merges_into_one_group(tmp_path):
    """Rule 1: splitting by pause does not change the navigation; the groups are merged into one."""
    groups, report = groups_of(tmp_path, one_kind_two_paces())

    assert set(groups.values()) == {0}
    assert any(merge["why"] == "same navigation" for merge in report["merges"])
    assert all(merge["js"] < visit_groups.SAME_NAVIGATION for merge in report["merges"])
    assert report["one_group"] == "the groups navigate the same way"
    assert "heldout_gain" not in report


def test_groups_too_small_to_validate_are_merged(tmp_path):
    """Rule 2: a rare visit (2 sessions) cannot be a group: there are no sessions left to test it."""
    odd = [visit(["DELETE /z", "GET /a", "DELETE /z", "GET /b"], 1)] * 2
    groups, report = groups_of(tmp_path, two_kinds() + odd)

    sizes = Counter(groups.values())
    assert len(sizes) == 2
    assert min(sizes.values()) >= MIN_GROUP
    assert any(merge["why"].startswith("too small") for merge in report["merges"])
    assert any(merge["why"] == "too small (2 sessions)" for merge in report["merges"])
    # The two rare ones go with some group, without breaking the readers or the creators
    assert groups["s60"] == groups["s61"]
    assert len({groups[f"s{n}"] for n in range(0, 60, 2)}) == 1
    assert len({groups[f"s{n}"] for n in range(1, 60, 2)}) == 1

    # If a single group is left and there are merges from both rules, the reason says so
    groups, report = groups_of(tmp_path, one_kind_two_paces() + odd, "both.jsonl")
    whys = {merge["why"] for merge in report["merges"]}
    assert "same navigation" in whys and "too small (2 sessions)" in whys
    assert set(groups.values()) == {0}
    assert report["one_group"] == "the groups navigate the same way or are too small"


def test_only_the_small_group_rule_gives_its_own_reason(tmp_path):
    """T-R (risks 5.3 and 5.4 of T-2.2): if only rule 2 was applied, the reason does not say "same navigation";
    and a group of 1 session is "1 session", singular."""
    odd = [visit(["DELETE /z", "GET /a", "DELETE /z", "GET /b"], 1)]
    groups, report = groups_of(tmp_path, [visit(["GET /a", "GET /b"], 2)] * 20 + odd)

    assert report["k"] == 2
    assert [merge["why"] for merge in report["merges"]] == ["too small (1 session)"]
    assert set(groups.values()) == {0}
    assert report["one_group"] == "the groups are too small"
    assert describe(report) == "1 (the groups are too small); the plan is the chain's"

    # Control: with 2 rare sessions, the plural stays
    groups, report = groups_of(tmp_path, [visit(["GET /a", "GET /b"], 2)] * 20 + odd * 2, "two.jsonl")
    assert [merge["why"] for merge in report["merges"]] == ["too small (2 sessions)"]
    assert report["one_group"] == "the groups are too small"


def empty_pseudosession_log(path, sessions, empty):
    """The write_log log with the sessions in `empty` (by position) with sessionId "" (the pseudo-session of
    the bankapp logins and logouts without --session)."""
    write_log(path, sessions)
    text = path.read_text(encoding="utf-8")
    for n in empty:
        text = text.replace(f'"sessionId": "s{n}",', '"sessionId": "",')
    path.write_text(text, encoding="utf-8")
    return path


def test_the_empty_pseudosession_is_not_a_visit(tmp_path):
    """T-R (risk 5.5 of T-2.1): the pseudo-session "" is left out of the groups, as in habitual.py."""
    logins = [visit(["POST /api/sessions", "DELETE /api/sessions/{id}"], 1)] * 5
    df = parse_logs(empty_pseudosession_log(tmp_path / "log.jsonl", two_kinds() + logins, range(60, 65)))
    assert (df["session_id"].astype("object") == "").sum() == 10

    groups, report = find_visit_groups(df)
    assert "" not in groups
    assert report["sessions"] == 60
    # The same groups as without those requests
    assert groups == groups_of(tmp_path, two_kinds(), "plain.jsonl")[0]

    # session_table does not see it either, even if it is given the whole log (T-R verifier: without this assert,
    # removing its filter was not caught by any test)
    ids, sequences, _, names = session_table(df)
    assert "" not in ids and "" not in sequences
    assert len(ids) == 60
    assert not any(name.startswith(("POST /api/sessions", "DELETE /api/sessions")) for name in names)

    # A log with only the pseudo-session has no sessions
    only = parse_logs(empty_pseudosession_log(tmp_path / "only.jsonl", readers(15), range(15)))
    assert not visit_groups.has_sessions(only)
    assert find_visit_groups(only) == ({}, {"sessions": 0, "one_group": "the log has no sessions"})


def test_one_group_because_too_few_sessions_is_not_all_equal(tmp_path, monkeypatch):
    """T-R (risk 5.1 of T-2.1): k = 1 also comes out with 2 different sessions (the silhouette needs k <= n - 1).
    Then the reason cannot be "all sessions are identical". main.py never gets there (with fewer than
    2 * FOLDS sessions there is no clustering): FOLDS is lowered to get there."""
    monkeypatch.setattr(visit_groups, "FOLDS", 1)
    different = [visit(["GET /a"], 1), visit(["GET /b", "POST /c"], 9, status=404)]
    _, report = groups_of(tmp_path, different)
    assert (report["k"], report["distinct"]) == (1, 2)
    assert report["one_group"] == "there are very few sessions to group them"

    # Control: 2 identical sessions are "all identical"
    _, report = groups_of(tmp_path, [visit(["GET /a"], 1)] * 2, "same.jsonl")
    assert (report["k"], report["distinct"]) == (1, 1)
    assert report["one_group"] == "all sessions are identical"


def test_folds_partition_the_sessions():
    """5 folds: in each one, no session is in the training and the test at the same time, and each session
    is in the test of a single fold."""
    ids = [f"s{n}" for n in range(23)]
    folds = split(ids, seed=SEED)

    assert len(folds) == FOLDS == 5
    for train, test in folds:
        assert not set(train) & set(test)
        assert sorted(train + test) == sorted(ids)
    tested = [session for _, test in folds for session in test]
    assert sorted(tested) == sorted(ids)
    assert len(tested) == len(set(tested))
    assert split(ids, seed=SEED) == folds

    # The brief's formula: order = permutation with the seed % folds; the test of fold f, order == f
    order = np.random.default_rng(SEED).permutation(len(ids)) % FOLDS
    for f, (train, test) in enumerate(folds):
        assert test == [session for session, o in zip(ids, order) if o == f]
        assert train == [session for session, o in zip(ids, order) if o != f]
    assert split(ids) == folds
    assert split(ids, seed=1) != folds


def test_gate_never_trains_on_the_visits_it_tests(tmp_path, monkeypatch):
    """The gate clusters each fold only with its training sessions (if the test ones went in, the
    groups would validate themselves)."""
    df = parse_logs(write_log(tmp_path / "log.jsonl", two_kinds()))
    ids = session_table(df)[0]
    trained = []
    original = visit_groups.group_labels

    seeds = []

    def recorder(df, ids, seed=SEED):
        trained.append(set(ids))
        seeds.append(seed)
        return original(df, ids, seed)

    monkeypatch.setattr(visit_groups, "group_labels", recorder)
    gains = heldout_gain(df, ids, {})

    folds = split(ids, SEED)
    assert len(gains) == len(trained) == 5
    for seen, (train, test) in zip(trained, folds):
        assert seen == set(train)
        assert not seen & set(test)

    # The seed: heldout_gain passes it to split and to group_labels, and group_labels to the KMeans
    trained.clear()
    seeds.clear()
    heldout_gain(df, ids, {}, seed=3)
    assert seeds == [3] * 5
    assert [set(train) for train, _ in split(ids, 3)] == trained
    clustered = []
    cluster = visit_groups.cluster_sessions
    monkeypatch.setattr(visit_groups, "cluster_sessions",
                        lambda matrix, seed=SEED, **kw: clustered.append(seed) or cluster(matrix, seed=seed, **kw))
    group_labels(df, ids, seed=7)
    assert clustered == [7]


def test_two_shared_kinds_pass_the_gate(tmp_path):
    """Positive case of the gate: two types that share states. A single chain mixes them and the groups predict
    better: 2 groups remain, the readers together and the creators together."""
    groups, report = groups_of(tmp_path, two_kinds(shared=True))

    assert len(set(groups.values())) == 2
    assert len({groups[f"s{n}"] for n in range(0, 60, 2)}) == 1      # the readers, together
    assert len({groups[f"s{n}"] for n in range(1, 60, 2)}) == 1      # the creators, together
    assert len(report["heldout_gain"]) == FOLDS
    assert np.mean(report["heldout_gain"]) > 0
    assert "one_group" not in report
    assert report["sizes"] == [30, 30]

    # The gain of fold 0, by hand (here the mixture is almost the maximum: test 7 tells them apart)
    df = parse_logs(write_log(tmp_path / "again.jsonl", two_kinds(shared=True)))
    assert report["heldout_gain"][0] == pytest.approx(hand_gain(df), abs=1e-12)


def test_one_random_chain_fails_the_gate(tmp_path):
    """Negative case of the gate (the consultancy's control): a single random chain. The KMeans and rules 1 and 2
    leave more than one group, but they do not predict new visits better: one remains."""
    groups, report = groups_of(tmp_path, one_random_chain())

    assert report["k"] > 1
    assert len(report["heldout_gain"]) == FOLDS        # the gate has acted
    assert np.mean(report["heldout_gain"]) <= 0
    assert set(groups.values()) == {0}
    assert report["one_group"] == gate_text()
    assert describe(report) == f"1 ({gate_text()}); the plan is the chain's"

    # The gains, by hand, of two folds: here the groups overlap and the mixture (logaddexp) moves away from the
    # maximum by ~0.4 per fold, so it is also checked that it is a mixture
    df = parse_logs(write_log(tmp_path / "again.jsonl", one_random_chain()))
    for fold in (0, 4):
        assert report["heldout_gain"][fold] == pytest.approx(hand_gain(df, fold), abs=1e-9)


def test_kinds_with_nothing_in_common_need_no_groups(tmp_path):
    """If two types share no request, a single chain already separates them: the groups add nothing
    (gain ~0 at the gate) and are not used."""
    groups, report = groups_of(tmp_path, two_kinds(shared=False))

    assert len(report["heldout_gain"]) == FOLDS
    assert np.mean(report["heldout_gain"]) == pytest.approx(0, abs=1e-4)
    assert set(groups.values()) == {0}
    assert report["one_group"] == gate_text()


def test_too_few_sessions_is_one_group(tmp_path):
    """With fewer than 2 * FOLDS sessions nothing can be validated: one group, without clustering."""
    groups, report = groups_of(tmp_path, two_kinds()[:6])

    assert set(groups.values()) == {0}
    assert len(groups) == 6
    assert "too few" in report["one_group"]
    assert report["one_group"] == "too few sessions (6) to validate groups"
    assert report["sizes"] == [6]
    assert "heldout_gain" not in report

    # With 2 * FOLDS = 10 sessions it already clusters (5 readers and 5 creators: rule 2 merges them)
    groups, report = groups_of(tmp_path, two_kinds()[:2 * FOLDS], "ten.jsonl")
    assert "k" in report
    assert not report["one_group"].startswith("too few")
    assert set(groups.values()) == {0}


def test_gate_uses_the_plan_chain_arguments(tmp_path, monkeypatch):
    """The gate chains are built with the plan's arguments (min_probability, endpoints, jar_weight)."""
    chain = {"min_probability": 0.05, "endpoints": [{"method": "GET", "endpoint": "/z"}], "jar_weight": 3}
    calls = []
    original = visit_groups.build_markov_model

    def recorder(df, **kwargs):
        calls.append(kwargs)
        return original(df, **kwargs)

    monkeypatch.setattr(visit_groups, "build_markov_model", recorder)
    _, report = find_visit_groups(parse_logs(write_log(tmp_path / "log.jsonl", two_kinds())), chain)

    assert "heldout_gain" in report
    assert len(calls) >= 2 * FOLDS                       # a single chain and at least one per group, per fold
    assert all(call == chain for call in calls)


def test_no_sessions_still_makes_no_groups(tmp_path, monkeypatch):
    """With the rules, a log without sessions still has no groups (and neither clusters nor goes through the gate), and in a
    mixed log the requests without sessionId go into neither the clustering nor the gate."""
    test_no_sessions_makes_no_groups(tmp_path)

    sessions = two_kinds()
    df = parse_logs(write_log(tmp_path / "none.jsonl", sessions, without_id=range(len(sessions))))

    def forbidden(*args, **kwargs):
        raise AssertionError("without sessions there is no clustering")

    with monkeypatch.context() as patch:
        for name in ("group_labels", "heldout_gain", "get_steps", "build_markov_model"):
            patch.setattr(visit_groups, name, forbidden)
        assert find_visit_groups(df) == ({}, {"sessions": 0, "one_group": "the log has no sessions"})

    # Mixed log: every even session out of each 5 without sessionId; neither the KMeans nor the gate chains see them
    mixed = parse_logs(write_log(tmp_path / "mixed.jsonl", sessions, without_id=range(0, len(sessions), 5)))
    seen = []
    original = visit_groups.build_markov_model

    def recorder(df, **kwargs):
        seen.append(bool(df["session_id"].isna().any()))
        return original(df, **kwargs)

    monkeypatch.setattr(visit_groups, "build_markov_model", recorder)
    groups, report = find_visit_groups(mixed)
    assert set(groups) == set(mixed["session_id"].dropna())
    assert seen and not any(seen)


def test_merge_alike_follows_the_rules():
    """merge_alike directly: the approved values, the strict threshold, the ties, which group keeps the
    number and the format of each merge."""
    assert (SAME_NAVIGATION, MIN_GROUP, FOLDS, FLOOR, START) == (0.2, 10, 5, 1e-6, "<inicio>")

    def groups(*members):
        """members: a list of sequences per group (group = position). Returns (labels, sequences)."""
        labels, sequences = {}, {}
        for group, seqs in enumerate(members):
            for n, sequence in enumerate(seqs):
                labels[f"g{group}-{n}"] = group
                sequences[f"g{group}-{n}"] = sequence
        return labels, sequences

    ab, ac = ["GET /a", "GET /b"], ["GET /a", "GET /c"]
    pq, pr = ["GET /p", "GET /q"], ["GET /p", "GET /r"]

    # Rule 1 with the default threshold: one visit different out of 10 (JS 0.186) is merged; two (JS 0.268) are not.
    # Same size: the lowest number stays. js is rounded to 4 decimals.
    labels, sequences = groups([ab] * 10, [ab] * 9 + [ac])
    near = js_distance(navigation([ab] * 10), navigation([ab] * 9 + [ac]))
    assert 0.18 < near < SAME_NAVIGATION
    merged, merges = merge_alike(labels, sequences)
    assert merges == [{"groups": [0, 1], "js": round(near, 4), "why": "same navigation"}]
    assert set(merged.values()) == {0}
    assert labels == groups([ab] * 10, [ab] * 9 + [ac])[0]          # the input dictionary does not change
    labels, sequences = groups([ab] * 10, [ab] * 8 + [ac] * 2)
    assert 0.26 < js_distance(navigation([ab] * 10), navigation([ab] * 8 + [ac] * 2)) < 0.4
    assert merge_alike(labels, sequences) == (labels, [])

    # The threshold is strict (lower than): at exactly distance 1 (nothing in common) with threshold 1, they are not merged
    labels, sequences = groups([ab] * 3, [pq] * 3)
    assert merge_alike(labels, sequences, threshold=1.0, min_size=0) == (labels, [])
    assert merge_alike(labels, sequences, threshold=1.0 + 1e-9, min_size=0)[1][0]["why"] == "same navigation"

    # Distance tie in rule 1: the smallest (i, j) pair first
    labels, sequences = groups([ab] * 10, [ab] * 9 + [ac], [pq] * 10, [pq] * 9 + [pr])
    _, merges = merge_alike(labels, sequences)
    assert [merge["groups"] for merge in merges] == [[0, 1], [2, 3]]

    # Rule 2: the smallest (size tie: the lowest number, 0 and not 1) goes with the closest
    # (3, at 0.46, and not 2, at 0.82, nor 1, at 1), and the big one keeps its number even if it is higher
    labels, sequences = groups([ab] * 2, [pq] * 2, [ac] * 12, [ab] * 6 + [ac] * 6)
    _, merges = merge_alike(labels, sequences)
    assert merges[0]["groups"] == [3, 0]
    assert merges[0]["why"] == "too small (2 sessions)"
    assert merges[0]["js"] == round(js_distance(navigation([ab] * 2), navigation([ab] * 6 + [ac] * 6)), 4)
    # A group with exactly min_size sessions is no longer too small
    assert merge_alike(labels, sequences, min_size=2) == (labels, [])
    # With the default minimum (MIN_GROUP = 10): 9 sessions are too few, 10 are not
    labels, sequences = groups([ab] * 9, [pq] * 20)
    assert merge_alike(labels, sequences)[1] == [{"groups": [1, 0], "js": 1.0, "why": "too small (9 sessions)"}]
    labels, sequences = groups([ab] * 10, [pq] * 20)
    assert merge_alike(labels, sequences) == (labels, [])

    # Distance tie in rule 2 (the verifier's counterexample: 1.0 and 0.9999999999999999 without
    # rounding): the small group, with nothing in common with 1 or 2, goes with 1
    tie = groups(
        [["GET /z2", "GET /z2", "GET /z1"], ["GET /z1"]],
        [["GET /a0", "GET /a2", "GET /a2", "GET /a0"], ["GET /a2", "GET /a2"], ["GET /a0"],
         ["GET /a1", "GET /a0", "GET /a2", "GET /a1"], ["GET /a0", "GET /a1"], ["GET /a1", "GET /a1"],
         ["GET /a1", "GET /a1", "GET /a0", "GET /a1"], ["GET /a1", "GET /a2", "GET /a1", "GET /a1", "GET /a0"],
         ["GET /a2", "GET /a1", "GET /a1", "GET /a2"], ["GET /a2", "GET /a1"],
         ["GET /a2", "GET /a0", "GET /a2", "GET /a0"], ["GET /a1", "GET /a0", "GET /a1", "GET /a2"]],
        [["GET /b1", "GET /b2", "GET /b2", "GET /b1", "GET /b0"], ["GET /b1", "GET /b2"],
         ["GET /b2", "GET /b1", "GET /b2", "GET /b2", "GET /b2"], ["GET /b1", "GET /b0", "GET /b1", "GET /b2", "GET /b1"],
         ["GET /b2", "GET /b2", "GET /b1", "GET /b2", "GET /b2"], ["GET /b1", "GET /b1", "GET /b0"], ["GET /b1"],
         ["GET /b0", "GET /b2", "GET /b1", "GET /b0"], ["GET /b1", "GET /b0", "GET /b1", "GET /b1", "GET /b0"],
         ["GET /b2", "GET /b2", "GET /b0"], ["GET /b2", "GET /b1", "GET /b1", "GET /b2", "GET /b1"], ["GET /b1", "GET /b2"]],
    )
    _, merges = merge_alike(*tie)
    assert merges[0] == {"groups": [1, 0], "js": 1.0, "why": "too small (2 sessions)"}


def test_log_likelihood_counts_start_steps_and_end():
    """log P(session): the start, each step and the step to END, always with + FLOOR (also what has been seen)."""
    model = {"start": {"GET /a": 1.0},
             "transitions": {"GET /a": {"GET /b": 0.5, END: 0.5}, "GET /b": {END: 1.0}}}

    assert log_likelihood(["GET /a", "GET /b"], model) == pytest.approx(
        np.log(1 + FLOOR) + np.log(0.5 + FLOOR) + np.log(1 + FLOOR), abs=1e-12)
    assert log_likelihood(["GET /a"], model) == pytest.approx(np.log(1 + FLOOR) + np.log(0.5 + FLOOR), abs=1e-12)
    # A state the model does not have: neither start nor transitions, without failing
    assert log_likelihood(["GET /z"], model) == pytest.approx(2 * np.log(FLOOR), abs=1e-9)
    assert log_likelihood(["GET /a", "GET /z"], model) == pytest.approx(
        np.log(1 + FLOOR) + np.log(FLOOR) + np.log(FLOOR), abs=1e-9)


def test_gate_decides_by_the_mean(tmp_path, monkeypatch):
    """The gate judges the mean of the 5 folds: > 0 keeps the groups; <= 0 (exactly 0 included), a single group."""
    df = parse_logs(write_log(tmp_path / "log.jsonl", two_kinds()))
    for gains, kept in (([1.0, -0.1, -0.1, -0.1, -0.1], True),   # mean > 0 even if the minimum and the median are not
                        ([0.005] * 5, True),                      # little, but > 0
                        ([0.0] * 5, False),                       # exactly 0: it does not predict better
                        ([-1.0, 0.1, 0.1, 0.1, 0.1], False)):     # mean < 0 even if the median is not
        monkeypatch.setattr(visit_groups, "heldout_gain", lambda *args, **kwargs: list(gains))
        groups, report = find_visit_groups(df)
        assert report["heldout_gain"] == gains
        if kept:
            assert len(set(groups.values())) == 2 and "one_group" not in report
        else:
            assert set(groups.values()) == {0} and report["one_group"] == gate_text()


# --- One model per group (T-2.3) --------------------------------------------------------------------

PLAIN_CHAIN = {"min_probability": 0.0, "endpoints": None, "jar_weight": 1}   # main.py's default arguments
FIVE_KEYS = {"weight", "start", "transitions", "status_transitions", "think_time_ms"}


def two_kinds_same_status(reading=30, writing=30, status=200):
    """`reading` readers (GET /a -> GET /b) and `writing` that do GET /a -> POST /c -> GET /b -> POST /d, all with
    the same code and alternating like two_kinds() (the leftovers, at the end). With 30 and 30, after GET /a with 200
    the general chain gives GET /b 0.5 and POST /c 0.5: the code does not separate the two types."""
    readers_ = [visit(["GET /a", "GET /b"], 2 + n % 3, status=status) for n in range(reading)]
    writers_ = [visit(["GET /a", "POST /c", "GET /b", "POST /d"], 3 + n % 4, status=status) for n in range(writing)]
    both = min(reading, writing)
    rest = readers_[both:] + writers_[both:]
    return [s for pair in zip(readers_, writers_) for s in pair] + rest


def same_status_df(tmp_path, name="same.jsonl", without_id=(), **kinds):
    return parse_logs(write_log(tmp_path / name, two_kinds_same_status(**kinds), without_id=without_id))


def by_hand(df, reading=15):
    """The groups made by hand: the `reading` readers (s0, s2, ...) in group 1 and the rest in 0."""
    readers_ = {f"s{n}" for n in range(0, 2 * reading, 2)}
    return {session: int(session in readers_) for session in df["session_id"].dropna().unique()}


def test_status_cases_count_like_the_chain(tmp_path):
    """The cases of each (state, code) pair are counted as in build_status_transitions: same keys."""
    df = same_status_df(tmp_path)
    cases = status_cases(df)
    assert cases["GET /a"]["200"] == 60
    assert cases["POST /c"]["200"] == 30
    chain = build_status_transitions(df)
    assert set(cases) == set(chain)
    assert all(set(cases[state]) == set(chain[state]) for state in chain)

    # Several codes, rows without status (they do not count) and a session without sessionId (it does not count)
    sessions = [[("GET", "/a", 200, 0), ("GET", "/a", 404, 1), ("POST", "/b", None, 2)]] * 4
    df = parse_logs(write_log(tmp_path / "mixed.jsonl", sessions, without_id=[3]))
    assert status_cases(df) == {"GET /a": {"200": 3, "404": 3}}
    chain = build_status_transitions(df)
    assert set(chain) == {"GET /a"} and set(chain["GET /a"]) == {"200", "404"}

    # Without sessions, without status or without a log: nothing
    assert status_cases(None) == {}
    no_ids = two_kinds_same_status(4, 4)
    assert status_cases(parse_logs(write_log(tmp_path / "no_ids.jsonl", no_ids, without_id=range(8)))) == {}
    assert status_cases(same_status_df(tmp_path, "no_status.jsonl", reading=4, writing=4, status=None)) == {}
    assert status_cases(df.drop(columns="status")) == {}


def test_keep_frequent_statuses_boundary():
    """19 cases are not enough and 20 are; a state without any code is dropped; the received dictionary does not change."""
    assert MIN_STATUS_CASES == 20
    transitions = {"GET /a": {"200": {"GET /b": 0.7, END: 0.3}, "404": {END: 1.0}},
                   "GET /b": {"500": {END: 1.0}},
                   "GET /c": {"200": {END: 1.0}}}
    cases = {"GET /a": {"200": 20, "404": 19}, "GET /b": {"500": 3}}     # GET /c has no cases: 0
    before = copy.deepcopy(transitions)

    kept = keep_frequent_statuses(transitions, cases)
    assert kept == {"GET /a": {"200": {"GET /b": 0.7, END: 0.3}}}
    assert transitions == before
    kept["GET /a"]["200"]["GET /b"] = 0          # the new one shares nothing with the one it receives
    assert transitions == before

    every = keep_frequent_statuses(transitions, cases, min_cases=19)
    assert every == {"GET /a": {"200": {"GET /b": 0.7, END: 0.3}, "404": {END: 1.0}}}
    every["GET /a"]["999"] = {}                  # nor does it share the state's dictionary (here all of them stay)
    every["GET /a"]["404"][END] = 0
    every["otro"] = {}
    assert transitions == before
    assert keep_frequent_statuses(transitions, {}) == {}
    assert keep_frequent_statuses({}, cases) == {}


def test_group_status_transitions_are_the_groups_own(tmp_path):
    """The 16-17 problem: each group carries its own transitions per code, not the general ones."""
    df = same_status_df(tmp_path)
    groups, report = find_visit_groups(df, PLAIN_CHAIN)
    assert report["sizes"] == [30, 30], report
    assert {s for s, g in groups.items() if g == groups["s0"]} == {f"s{n}" for n in range(0, 60, 2)}

    model = build_markov_model(df)
    parts = build_group_models(df, groups, model, PLAIN_CHAIN, DEFAULT_PAUSE_MS)
    reading, writing = parts[groups["s0"]], parts[groups["s1"]]
    assert reading["status_transitions"]["GET /a"]["200"] == {"GET /b": 1.0}
    assert writing["status_transitions"]["GET /a"]["200"] == {"POST /c": 1.0}
    assert model["status_transitions"]["GET /a"]["200"] == {"GET /b": 0.5, "POST /c": 0.5}


def test_small_group_falls_back_to_its_general(tmp_path):
    """A group of 15 readers does not reach 20 cases: without transitions per code, it uses its general transitions,
    which are its own (after GET /a, only GET /b). With 20 readers, they already carry their own."""
    df = same_status_df(tmp_path, reading=15)
    model = build_markov_model(df)
    parts = build_group_models(df, by_hand(df), model, PLAIN_CHAIN, DEFAULT_PAUSE_MS)
    assert parts[1]["status_transitions"] == {}
    assert parts[1]["start"] == {"GET /a": 1.0}
    assert parts[1]["transitions"] == {"GET /a": {"GET /b": 1.0}, "GET /b": {END: 1.0}}
    assert set(model["transitions"]["GET /a"]) == {"GET /b", "POST /c"}       # the general one of everybody, not its own
    assert parts[0]["status_transitions"]["GET /a"]["200"] == {"POST /c": 1.0}  # 30 cases: it stays

    df = same_status_df(tmp_path, "twenty.jsonl", reading=20)
    parts = build_group_models(df, by_hand(df, 20), build_markov_model(df), PLAIN_CHAIN, DEFAULT_PAUSE_MS)
    assert parts[1]["status_transitions"]["GET /a"] == {"200": {"GET /b": 1.0}}

    # The start is also the group's: if the readers start with GET /e, theirs is only GET /e
    sessions = [[("GET", "/e", 200, 0), ("GET", "/b", 200, 2)] if n % 2 == 0 and n < 30 else s
                for n, s in enumerate(two_kinds_same_status(reading=15))]
    df = parse_logs(write_log(tmp_path / "starts.jsonl", sessions))
    model = build_markov_model(df)
    parts = build_group_models(df, by_hand(df), model, PLAIN_CHAIN, DEFAULT_PAUSE_MS)
    assert parts[1]["start"] == {"GET /e": 1.0}
    assert parts[0]["start"] == {"GET /a": 1.0}
    assert model["start"] == pytest.approx({"GET /a": 30 / 45, "GET /e": 15 / 45})

    # The cases are counted over the requests, before pruning: 20 readers where one leaves after
    # GET /a (END 0.05, which --min-probability 0.1 removes) still have 20 cases of GET /a with 200
    sessions = two_kinds_same_status(reading=20)
    sessions[0] = visit(["GET /a"], 2)
    df = parse_logs(write_log(tmp_path / "pruned.jsonl", sessions))
    chain = {**PLAIN_CHAIN, "min_probability": 0.1}
    model = build_markov_model(df, 0.1)
    parts = build_group_models(df, by_hand(df, 20), model, chain, DEFAULT_PAUSE_MS)
    assert status_cases(df[df["session_id"].isin({f"s{n}" for n in range(0, 40, 2)})])["GET /a"] == {"200": 20}
    assert parts[1]["status_transitions"]["GET /a"] == {"200": {"GET /b": 1.0}}


@pytest.mark.parametrize("min_probability, endpoints, jar_weight, max_steps, pause", [
    (0.0, None, 1, 50, DEFAULT_PAUSE_MS),
    (0.05, [{"method": "GET", "endpoint": "/a"}, {"method": "GET", "endpoint": "/z"}], 3, 7, [0]),
    (0.0, [{"method": "GET", "endpoint": "/a"}, {"method": "GET", "endpoint": "/z"}], 3, 7, [0]),
], ids=["defecto", "jar", "jar-sin-poda"])
def test_group_models_are_the_chain_on_group_sessions(tmp_path, min_probability, endpoints, jar_weight, max_steps,
                                                       pause):
    """Each group is main.py's chain (build_markov_model + build_think_times + add_default_pauses) with the
    plan's arguments, over the group's sessions."""
    df = same_status_df(tmp_path)
    chain = {"min_probability": min_probability, "endpoints": endpoints, "jar_weight": jar_weight}
    groups, _ = find_visit_groups(df, chain)
    model = build_markov_model(df, min_probability, max_steps, endpoints=endpoints, jar_weight=jar_weight)
    parts = build_group_models(df, groups, model, chain, pause)
    assert len(parts) == len(set(groups.values())) == 2

    for number, part in enumerate(parts):
        df_group = df[df["session_id"].isin({s for s, g in groups.items() if g == number})]
        expected = build_markov_model(df_group, min_probability, max_steps, endpoints=endpoints, jar_weight=jar_weight)
        assert part["start"] == expected["start"]
        assert part["transitions"] == expected["transitions"]
        assert part["think_time_ms"] == add_default_pauses(build_think_times(df_group), expected, pause)
        assert part["status_transitions"] == keep_frequent_statuses(expected["status_transitions"],
                                                                    status_cases(df_group))
        if endpoints:
            # The .jar reaches each group, and GET /z (which nobody uses) carries the default pause
            assert part["transitions"]["GET /z"] == pytest.approx({"GET /a": 1 / 3, "GET /z": 1 / 3, END: 1 / 3})
            assert part["think_time_ms"]["GET /z"] == {"GET /a": [0], "GET /z": [0]}
            assert part["transitions"]["GET /a"] != parts[1 - number]["transitions"]["GET /a"]
            if min_probability == 0:
                # Without pruning the weight of the .jar shows: 3 made-up cases split evenly between GET /a, GET /z and END,
                # plus the group's 30 after GET /a
                assert part["transitions"]["GET /a"]["GET /z"] == pytest.approx(1 / 33)


def test_every_group_has_the_five_keys(tmp_path):
    """The five keys always, also with an empty status_transitions (if it were missing, the group would inherit the
    general ones in T-2.4)."""
    for name, status in (("with.jsonl", 200), ("without.jsonl", None)):
        df = same_status_df(tmp_path, name, reading=15, status=status)
        parts = build_group_models(df, by_hand(df), build_markov_model(df), PLAIN_CHAIN, DEFAULT_PAUSE_MS)
        assert len(parts) == 2
        for part in parts:
            assert set(part) == FIVE_KEYS
        assert parts[1]["status_transitions"] == {}
        if status is None:
            assert parts[0]["status_transitions"] == {}


def test_weights_sum_to_one_and_match_sizes(tmp_path):
    """Each weight is the share of the grouped sessions that its group has; rows without a session do not count."""
    df = same_status_df(tmp_path, reading=15)
    parts = build_group_models(df, by_hand(df), build_markov_model(df), PLAIN_CHAIN, DEFAULT_PAUSE_MS)
    assert [part["weight"] for part in parts] == pytest.approx([30 / 45, 15 / 45])
    assert sum(part["weight"] for part in parts) == pytest.approx(1)

    # Mixed log: the last session (a creator) has no sessionId and goes into no group or weight
    df = same_status_df(tmp_path, "mixed.jsonl", reading=15, without_id=[44])
    groups = by_hand(df)
    assert len(groups) == 44
    parts = build_group_models(df, groups, build_markov_model(df), PLAIN_CHAIN, DEFAULT_PAUSE_MS)
    assert [part["weight"] for part in parts] == pytest.approx([29 / 44, 15 / 44])
    assert sum(part["weight"] for part in parts) == pytest.approx(1)
    for number, part in enumerate(parts):
        alone = build_markov_model(df[df["session_id"].isin({s for s, g in groups.items() if g == number})])
        assert part["start"] == alone["start"] == {"GET /a": 1.0}
        assert part["transitions"] == alone["transitions"]

    df = same_status_df(tmp_path, "even.jsonl")
    groups, report = find_visit_groups(df, PLAIN_CHAIN)
    parts = build_group_models(df, groups, build_markov_model(df), PLAIN_CHAIN, DEFAULT_PAUSE_MS)
    assert [part["weight"] for part in parts] == [size / sum(report["sizes"]) for size in report["sizes"]]


def test_group_states_must_fit_the_global_model(tmp_path, monkeypatch):
    """A group with a state the general model does not have is an error (the plan's Switch is a single one)."""
    df = same_status_df(tmp_path, reading=15)
    groups = by_hand(df)
    model = build_markov_model(df)
    build_group_models(df, groups, model, PLAIN_CHAIN, DEFAULT_PAUSE_MS)      # no error
    for number in (0, 1):
        df_group = df[df["session_id"].isin({s for s, g in groups.items() if g == number})]
        assert set(build_markov_model(df_group)["states"]) <= set(model["states"])

    original = visit_groups.build_markov_model

    def with_a_new_state(*args, **kwargs):
        result = original(*args, **kwargs)
        result["states"] = sorted([*result["states"], "GET /nou"])
        return result

    monkeypatch.setattr(visit_groups, "build_markov_model", with_a_new_state)
    with pytest.raises(ValueError) as error:
        build_group_models(df, groups, model, PLAIN_CHAIN, DEFAULT_PAUSE_MS)
    assert str(error.value) == ("a group has states that are not in the general model: "
                                "the plan's Switch would not find them")


def test_main_prints_the_group_models(tmp_path, monkeypatch):
    """main.py with --visit-groups writes the models line below the groups line, and passes them the
    plan's arguments; with two groups, the .jmx carries the group picker (T-2.4)."""
    log = str(write_log(tmp_path / "log.jsonl", two_kinds_same_status()))
    env = {**os.environ, "PYTHONHASHSEED": "0"}
    result = subprocess.run([sys.executable, "main.py", "--logs", log, "--sin-ia", "--visit-groups",
                             "--output", str(tmp_path / "grouped.jmx")],
                            cwd=ROOT, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    first = lines.index("Visit groups: 2 (30, 30 sessions)")
    assert lines[first + 1] == "  2 group models; states with their own distribution per code (at least 20 cases): 2, 4"
    assert sum("group models" in line for line in lines) == 1
    two_codes = {"GET /a": {"200": {END: 1.0}, "404": {END: 1.0}}, "GET /b": {"200": {END: 1.0}}}
    assert describe_models([{"status_transitions": two_codes}, {"status_transitions": {}}]) == \
        "2 group models; states with their own distribution per code (at least 20 cases): 2, 0"
    assert sha256(generate(["--logs", log, "--sin-ia"], tmp_path / "plain.jmx")) != sha256(tmp_path / "grouped.jmx")
    assert (tmp_path / "grouped.jmx").read_text(encoding="utf-8").count('testname="Pick visit group"') == 1

    # The arguments main.py gives build_group_models (in the same process, with a spy)
    import runpy
    seen = []
    real = visit_groups.build_group_models

    def spy(df, groups, model, chain, default_pause_ms):
        seen.append((len(df), groups, model["max_steps"], chain, default_pause_ms))
        return real(df, groups, model, chain, default_pause_ms)

    monkeypatch.setattr(visit_groups, "build_group_models", spy)
    monkeypatch.chdir(ROOT)
    monkeypatch.setattr(sys, "argv", ["main.py", "--logs", log, "--visit-groups", "--jar", JAR,
                                      "--min-probability", "0.05", "--jar-weight", "3", "--max-steps", "7",
                                      "--default-pause", "0-2", "--output", str(tmp_path / "spy.jmx")])
    runpy.run_path("main.py", run_name="__main__")
    assert len(seen) == 1
    rows, groups, max_steps, chain, pause = seen[0]
    assert rows == len(parse_logs(log))
    assert set(groups) == {f"s{n}" for n in range(60)}
    assert max_steps == 7
    assert chain["min_probability"] == 0.05 and chain["jar_weight"] == 3
    assert {(e["method"], e["endpoint"]) for e in chain["endpoints"]}      # the .jar's
    assert pause == [0, 500, 1000, 1500, 2000]


# --- The .jmx group picker (T-2.4) ----------------------------------------------------------

PICKER = "Pick visit group"
FIRST = "Pick first request"
NEXT = "Pick next request (Markov)"
REFERENCE = "bench/data/bankapp_vall_pic_3h.jsonl"
HARNESS = ROOT / "tests" / "visit_groups_walk.groovy"
JMETER = jmeter_binary()
needs_jmeter = pytest.mark.skipif(not JMETER.exists(), reason=f"no JMeter at {JMETER} (nor in $JMETER_BIN)")
# main.py's default arguments (--min-probability, --max-steps, --jar-weight and --default-pause)
MAIN_DEFAULTS = {"min_probability": 0.0, "max_steps": 50, "jar_weight": 1, "default_pause": "1-3"}
LITERAL = re.compile(r"'''((?:\\.|[^\\'])*)'''")
JOIN = "].join()"


def jsr223_scripts(plan):
    """The script of each JSR223 in the plan, by its testname."""
    root = ET.parse(plan).getroot()
    return {element.get("testname"): element.findtext("stringProp[@name='script']")
            for element in root.iter() if element.tag.startswith("JSR223")}


def unescape(literal):
    """The value of a Groovy '''...''' literal escaped as in the generator (\\\\ and \\')."""
    return re.sub(r"\\(.)", r"\1", literal, flags=re.S)


def groovy_value(expression):
    """The text an expression ['''...''', '''...'''].join() is worth: checks there is nothing else."""
    assert expression.startswith("[") and expression.endswith(JOIN), expression[:80]
    inner = expression[1:-len(JOIN)]
    chunks = LITERAL.findall(inner)
    assert ", ".join(f"'''{chunk}'''" for chunk in chunks) == inner
    return chunks, "".join(unescape(chunk) for chunk in chunks)


def embedded_literal(script):
    """The general model expression that markov_common.groovy embeds at the start of each script.

    It is a '''...''' literal or, if the model is big, ['''...''', '''...'''].join('') (jmx_generator/generator.py, _groovy).
    """
    start = script.index("parseText(") + len("parseText(")
    return script[start:script.index(")\n    vars.putObject(\"stormModel\", model)")]


def model_text(expression):
    """The text the model expression is worth, in either of the two forms: checks there is nothing else."""
    if not expression.startswith("["):
        match = LITERAL.fullmatch(expression)
        assert match, expression[:80]
        return unescape(match.group(1))
    assert expression.endswith("].join('')"), expression[-80:]
    inner = expression[1:-len("].join('')")]
    chunks = LITERAL.findall(inner)
    assert ", ".join(f"'''{chunk}'''" for chunk in chunks) == inner
    return "".join(unescape(chunk) for chunk in chunks)


def embedded_model(script):
    return json.loads(model_text(embedded_literal(script)))


def picker_expression(script):
    start = script.index("def data = new JsonSlurper().parseText(") + len("def data = new JsonSlurper().parseText(")
    return script[start:script.index(")\n    def models = data.groups.collect")]


def picker_groups(script):
    """The JSON of the picker groups: {"weights": [...], "groups": [...]}."""
    return json.loads(groovy_value(picker_expression(script))[1])


def close(a, b, path="$"):
    """a and b equal, with the numbers to 1e-12."""
    if isinstance(a, dict):
        assert isinstance(b, dict) and set(a) == set(b), path
        for key in a:
            close(a[key], b[key], f"{path}.{key}")
    elif isinstance(a, list):
        assert isinstance(b, list) and len(a) == len(b), path
        for n, (x, y) in enumerate(zip(a, b)):
            close(x, y, f"{path}[{n}]")
    elif isinstance(a, (int, float)) and not isinstance(a, bool):
        assert isinstance(b, (int, float)) and abs(a - b) <= 1e-12, (path, a, b)
    else:
        assert a == b, (path, a, b)


def same_status_log(tmp_path, name="same.jsonl", **kinds):
    return str(write_log(tmp_path / name, two_kinds_same_status(**kinds)))


def plans(tmp_path, inputs, name="plan"):
    """The plan without --visit-groups and with it."""
    plain = generate([*inputs, "--sin-ia"], tmp_path / f"{name}_plain.jmx")
    grouped = generate([*inputs, "--sin-ia", "--visit-groups"], tmp_path / f"{name}_grouped.jmx")
    return plain, grouped


def new_session_tree(root):
    """The hashTree of "New session": the one right after the TestAction."""
    for parent in root.iter():
        children = list(parent)
        for n, child in enumerate(children):
            if child.get("testname") == "New session":
                assert children[n + 1].tag == "hashTree"
                return children[n + 1]
    raise AssertionError("the plan has no \"New session\"")


WALK_SEED = 1   # the Groovy bench seed: the same plan and the same seed give the same visits


def walk(plan, folder, sessions, code="200", seed=WALK_SEED):
    """Makes `sessions` visits with the Groovy bench and the plan scripts; returns walks.jsonl.

    The randomness of the scripts is fixed by `seed` (the bench swaps ThreadLocalRandom for a Random with the seed),
    so that the tests that look at each group's share of visits do not fail by chance (T-R, risk 5.2 of T-2.4).
    """
    scripts = jsr223_scripts(plan)
    folder.mkdir()
    for name, testname in (("pick", PICKER), ("start", FIRST), ("next", NEXT)):
        (folder / f"{name}.groovy").write_text(scripts[testname], encoding="utf-8")
    lib = JMETER.parent.parent / "lib"
    result = subprocess.run(["java", "-cp", f"{lib}/*:{lib}/ext/ApacheJMeter_core.jar", "groovy.ui.GroovyMain",
                             str(HARNESS), str(folder), str(sessions), code, str(seed)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    walks = [json.loads(line) for line in (folder / "walks.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(walks) == sessions
    return walks


def check_walks(walks, general, data, code="200", shares=True):
    """Each visit follows its group's model: the share of visits is the weight, it starts with one of the group's starts
    without a pause, each step is possible in the group (per code if there is one), the pause is one of the group's and the index the
    of the general model."""
    weights, parts = data["weights"], data["groups"]
    counts = Counter(w["group"] for w in walks)
    assert set(counts) <= set(range(len(parts)))
    for group, weight in enumerate(weights if shares else []):
        assert abs(counts[group] / len(walks) - weight) <= 0.03, (group, counts[group], weight)
    for w in walks:
        part, steps = parts[w["group"]], w["steps"]
        if not steps:
            assert w["skipped"]
            continue
        assert part["start"].get(steps[0][0], 0) > 0
        assert steps[0][1] == 0
        for state, _, index in steps:
            assert index == general["states"].index(state)
        distributions = []
        for state, _, _ in steps:
            distributions.append(part["status_transitions"].get(state, {}).get(code)
                                 or part["transitions"].get(state) or {END: 1})
        for (state, _, _), (following, pause, _), distribution in zip(steps, steps[1:], distributions):
            assert distribution.get(following, 0) > 0, (w["group"], state, following)
            pauses = part["think_time_ms"].get(state, {}).get(following)
            assert (pause in pauses) if pauses else pause == 0, (state, following, pause)
        # How it ends: the group allows END, max_steps is reached or a request without an id is skipped
        assert w["skipped"] or len(steps) >= general["max_steps"] or distributions[-1].get(END, 0) > 0
    return counts


def small_inputs():
    """A small hand-made model to call generate_jmx directly."""
    model = {"states": ["GET /a", "GET /b"], "start": {"GET /a": 1.0},
             "transitions": {"GET /a": {"GET /b": 1.0}, "GET /b": {END: 1.0}}, "status_transitions": {},
             "max_steps": 10}
    think_times = {"GET /a": {"GET /b": [1000, 2000]}}
    profile = {"vusers": 2, "ramp_up_seconds": 1, "duration_seconds": 10}
    return model, think_times, profile


def test_plan_without_groups_is_the_chain_plan(tmp_path):
    """Negative: with a single group (or none), --visit-groups does not change a single byte of the plan."""
    log_paces = str(write_log(tmp_path / "paces.jsonl", one_kind_two_paces()))
    log_random = str(write_log(tmp_path / "random.jsonl", one_random_chain()))
    sessions = two_kinds_same_status()
    log_no_id = str(write_log(tmp_path / "no_id.jsonl", sessions, without_id=range(len(sessions))))
    for n, inputs in enumerate((["--logs", log_paces], ["--logs", log_random], ["--logs", log_no_id],
                                ["--jar", JAR])):
        plain, grouped = plans(tmp_path, inputs, name=f"p{n}")
        assert sha256(plain) == sha256(grouped), inputs
        assert PICKER not in grouped.read_text(encoding="utf-8")


def test_plan_adds_only_the_group_picker(tmp_path):
    """With two groups, the plan is the chain's plus a single element, before "Pick first request"."""
    plain, grouped = plans(tmp_path, ["--logs", same_status_log(tmp_path)])
    root = ET.parse(grouped).getroot()
    pickers = [e for e in root.iter("JSR223PreProcessor") if e.get("testname") == PICKER]
    assert len(pickers) == 1
    assert sum(e.get("testname") == PICKER for e in root.iter()) == 1

    tree = new_session_tree(root)
    children = list(tree)
    assert [c.get("testname") for c in children if c.tag != "hashTree"] == [PICKER, FIRST]
    assert children[0].get("testname") == PICKER and children[1].tag == "hashTree" and len(children[1]) == 0
    # The picker is declared like "Pick first request" (groovy, cache...): otherwise JMeter rejects it on each
    # visit without stopping the test and the visit goes on with the general model
    first = children[2]
    assert first.get("testname") == FIRST
    for element in (children[0], first):
        assert element.get("guiclass") == "TestBeanGUI" and element.get("testclass") == "JSR223PreProcessor"
    props = lambda element: [(e.get("name"), e.text) for e in element.findall("stringProp") if e.get("name") != "script"]
    assert props(children[0]) == props(first)
    assert dict(props(children[0])) == {"scriptLanguage": "groovy", "parameters": None, "filename": None,
                                        "cacheKey": "true"}
    tree.remove(children[0])
    tree.remove(children[1])
    assert ET.canonicalize(ET.tostring(root, encoding="unicode"), strip_text=True) == \
        ET.canonicalize(from_file=str(plain), strip_text=True)


def test_picker_carries_the_group_models(tmp_path):
    """The picker JSON is the weights and the models of build_group_models with main.py's arguments, and
    the embedded general model is the same as the one in "Pick first request"."""
    chain = {"min_probability": MAIN_DEFAULTS["min_probability"], "endpoints": None,
             "jar_weight": MAIN_DEFAULTS["jar_weight"]}
    # With 40 readers and 20 creators the weights are different (2/3 and 1/3), written by hand
    for name, kinds, weights in (("same", {}, [0.5, 0.5]), ("uneven", {"reading": 40, "writing": 20}, [2 / 3, 1 / 3])):
        log = same_status_log(tmp_path, name=f"{name}.jsonl", **kinds)
        grouped = generate(["--logs", log, "--visit-groups"], tmp_path / f"{name}.jmx")
        scripts = jsr223_scripts(grouped)

        df = parse_logs(log)
        model = build_markov_model(df, chain["min_probability"], MAIN_DEFAULTS["max_steps"],
                                   endpoints=None, jar_weight=chain["jar_weight"])
        groups, _ = find_visit_groups(df, chain)
        parts = build_group_models(df, groups, model, chain, pause_range(MAIN_DEFAULTS["default_pause"]))
        expected = {"weights": [p["weight"] for p in parts],
                    "groups": [{key: p[key] for key in GROUP_KEYS} for p in parts]}
        assert len(parts) == 2
        data = picker_groups(scripts[PICKER])
        close(data, json.loads(json.dumps(expected)))
        close(data["weights"], weights)

    # The general model: the same literal in the picker and in "Pick first request", and it is main.py's
    assert embedded_literal(scripts[PICKER]) == embedded_literal(scripts[FIRST])
    general = embedded_model(scripts[FIRST])
    close(general["start"], model["start"])
    close(general["transitions"], model["transitions"])
    assert general["states"] == model["states"]

    # The rest of the picker is the template, with the expression instead of the marker
    template = (TEMPLATES_DIR / "visit_group.groovy").read_text(encoding="utf-8")
    assert scripts[PICKER].endswith(template.replace("__GROUPS_JSON__", picker_expression(scripts[PICKER])))
    common = (TEMPLATES_DIR / "markov_common.groovy").read_text(encoding="utf-8")
    assert scripts[PICKER].startswith(common.split("__MODEL_JSON__")[0])


def test_picker_groups_have_their_own_status_transitions(tmp_path):
    """16-17 regression: each group carries its status_transitions; otherwise putAll would leave the general ones, which
    next_request.groovy checks first, and the readers would do GET /a -> POST /c."""
    grouped = generate(["--logs", same_status_log(tmp_path), "--visit-groups"], tmp_path / "grouped.jmx")
    scripts = jsr223_scripts(grouped)
    data = picker_groups(scripts[PICKER])
    assert len(data["groups"]) == 2
    for part in data["groups"]:
        assert set(part) == set(GROUP_KEYS)
    readers_ = [part for part in data["groups"]
                if part["status_transitions"].get("GET /a", {}).get("200") == {"GET /b": 1.0}]
    assert len(readers_) == 1
    general = embedded_model(scripts[FIRST])
    close(general["status_transitions"]["GET /a"]["200"], {"GET /b": 0.5, "POST /c": 0.5})


def test_groovy_text_survives_quotes_backslashes_and_size():
    """Edge case: triple quotes, backslashes, double quotes, é, an emoji and $, in 4 chunks."""
    piece = "a'''b\\c\"d é 😀 $x ${y} \\' '"
    text = (piece * (3 * CHUNK // len(piece) + 2))[:3 * CHUNK + 7]
    assert len(text) == 3 * CHUNK + 7
    chunks, value = groovy_value(_groovy_text(text))
    assert len(chunks) == 4
    assert value == text
    # Empty: a single empty chunk
    assert _groovy_text("") == "[''''''].join()"
    assert groovy_value(_groovy_text(""))[1] == ""
    # Each chunk starts and ends on a CHUNK-character piece of the text
    assert [unescape(chunk) for chunk in chunks] == [text[i:i + CHUNK] for i in range(0, len(text), CHUNK)]


def test_generate_jmx_without_groups_is_unchanged(tmp_path):
    """Negative: visit_groups missing, None or [] write the same file, byte for byte."""
    model, think_times, profile = small_inputs()
    paths = [tmp_path / f"{name}.jmx" for name in ("absent", "none", "empty")]
    generate_jmx(copy.deepcopy(model), think_times, profile, str(paths[0]))
    generate_jmx(copy.deepcopy(model), think_times, profile, str(paths[1]), visit_groups=None)
    generate_jmx(copy.deepcopy(model), think_times, profile, str(paths[2]), visit_groups=[])
    assert paths[0].read_bytes() == paths[1].read_bytes() == paths[2].read_bytes()
    assert PICKER not in paths[0].read_text(encoding="utf-8")


def test_plan_keeps_one_thread_group_and_vusers(tmp_path):
    """Negative: a single Thread Group and the same -Jvusers with groups and without."""
    plain, grouped = plans(tmp_path, ["--logs", same_status_log(tmp_path)])
    threads = []
    for plan in (plain, grouped):
        root = ET.parse(plan).getroot()
        groups = list(root.iter("ThreadGroup"))
        assert len(groups) == 1
        threads.append(groups[0].findtext("stringProp[@name='ThreadGroup.num_threads']"))
    assert threads[0] == threads[1]
    assert threads[1].startswith("${__P(vusers,")


def test_templates_still_read_the_model_from_the_thread():
    """Contract with the templates that are not touched: they read the model from stormModel before the embedded one."""
    common = (TEMPLATES_DIR / "markov_common.groovy").read_text(encoding="utf-8")
    start = (TEMPLATES_DIR / "session_start.groovy").read_text(encoding="utf-8")
    following = (TEMPLATES_DIR / "next_request.groovy").read_text(encoding="utf-8")
    assert 'def model = vars.getObject("stormModel")\nif (model == null) {' in common
    assert "goTo(pick(model.start))" in start
    assert following.index("model.status_transitions") < following.index("model.transitions[current]")
    assert "model.think_time_ms[current]" in following
    assert following.count("Thread.sleep(pauseMs)") == 1


@needs_jmeter
def test_groovy_sessions_follow_their_group(tmp_path):
    """Real Groovy: each visit uses the start, the transitions (per code) and the pauses of its group, and
    no reader visit does GET /a -> POST /c."""
    grouped = generate(["--logs", same_status_log(tmp_path), "--visit-groups"], tmp_path / "grouped.jmx")
    scripts = jsr223_scripts(grouped)
    data = picker_groups(scripts[PICKER])
    general = embedded_model(scripts[FIRST])
    walks = walk(grouped, tmp_path / "walk", 4000)
    counts = check_walks(walks, general, data)
    assert set(counts) == {0, 1}

    readers_group = next(n for n, part in enumerate(data["groups"])
                         if part["status_transitions"].get("GET /a", {}).get("200") == {"GET /b": 1.0})
    reader_walks = [w for w in walks if w["group"] == readers_group]
    assert reader_walks
    for w in reader_walks:
        states = [state for state, _, _ in w["steps"]]
        assert ("GET /a", "POST /c") not in set(zip(states, states[1:])), states
    # The others do (the control: the bench sees the difference)
    other = [w for w in walks if w["group"] != readers_group]
    assert any(("GET /a", "POST /c") in set(zip(s, s[1:])) for s in ([x for x, _, _ in w["steps"]] for w in other))

    # With a code that has no distribution of its own (404), the group's transitions rule (not the general ones)
    assert all("404" not in statuses for part in data["groups"] for statuses in part["status_transitions"].values())
    walks_404 = walk(grouped, tmp_path / "walk404", 2000, code="404")
    check_walks(walks_404, general, data, code="404", shares=False)
    for w in walks_404:
        if w["group"] == readers_group:
            states = [state for state, _, _ in w["steps"]]
            assert ("GET /a", "POST /c") not in set(zip(states, states[1:])), states


@needs_jmeter
def test_groovy_sessions_on_the_reference_log(tmp_path):
    """The same with the reference log (--session --session-users 1,2,3) and 2,000 visits."""
    plain, grouped = plans(tmp_path, ["--logs", REFERENCE, "--session", "--session-users", "1,2,3"])
    scripts = jsr223_scripts(grouped)
    if PICKER not in scripts:
        assert sha256(plain) == sha256(grouped), "a single group in the reference log: the plan is the chain's"
        return
    data = picker_groups(scripts[PICKER])
    general = embedded_model(scripts[FIRST])
    assert len(data["groups"]) > 1
    walks = walk(grouped, tmp_path / "walk", 2000)
    counts = check_walks(walks, general, data)
    assert set(counts) == set(range(len(data["groups"])))
    # Deterministic (T-R): with the same seed, the same 2,000 visits; with another, others
    assert walk(grouped, tmp_path / "again", 2000) == walks
    assert walk(grouped, tmp_path / "other", 2000, seed=WALK_SEED + 1) != walks


@needs_jmeter
def test_groovy_compiles_a_groups_json_over_64k(tmp_path):
    """Edge case: a groups JSON of more than 70,000 characters goes in chunks, compiles and makes 200 visits, with the
    group's pauses (3-4 s), not those of the general model (1-2 s)."""
    model, think_times, profile = small_inputs()
    count = 600
    group = {"weight": 1 / count, "start": {"GET /a": 1.0},
             "transitions": {"GET /a": {"GET /b": 1.0}, "GET /b": {END: 1.0}},
             "status_transitions": {}, "think_time_ms": {"GET /a": {"GET /b": [3000, 4000]}}}
    plan = tmp_path / "big.jmx"
    generate_jmx(model, think_times, profile, str(plan), visit_groups=[copy.deepcopy(group) for _ in range(count)])
    scripts = jsr223_scripts(plan)
    chunks, value = groovy_value(picker_expression(scripts[PICKER]))
    assert len(value) > 70_000
    assert len(chunks) == math.ceil(len(value) / CHUNK) > 7
    walks = walk(plan, tmp_path / "walk", 200)
    for w in walks:
        assert not w["skipped"]
        assert [(state, index) for state, _, index in w["steps"]] == [("GET /a", 0), ("GET /b", 1)]
        assert w["steps"][0][1] == 0 and w["steps"][1][1] in (3000, 4000)
    assert len({w["group"] for w in walks}) > 50


def test_picker_json_is_ascii_and_needs_its_keys(tmp_path):
    """The groups JSON is pure ASCII; a group without status_transitions makes the generator blow up (KeyError);
    the marker is searched for after the embedded model, and without a marker in the template, ValueError."""
    model, think_times, profile = small_inputs()
    # A state with é and an emoji, and the marker text inside the general model
    model = {**model, "note": "__GROUPS_JSON__"}
    group = {"weight": 1.0, "start": {"GET /a": 1.0}, "transitions": {"GET /a": {"GET /b": 1.0}},
             "status_transitions": {"GET /a": {"200": {"GET /b": 1.0}}},
             "think_time_ms": {"GET /a": {"GET /b": [1000]}}, "extra": "no va al JSON"}
    group["transitions"]["GET /caf\u00e9 \U0001F600"] = {END: 1.0}
    plan = tmp_path / "ascii.jmx"
    generate_jmx(copy.deepcopy(model), think_times, profile, str(plan), visit_groups=[group, group])
    script = jsr223_scripts(plan)[PICKER]
    expression = picker_expression(script)
    assert expression.isascii()
    data = picker_groups(script)
    assert data["groups"][0]["transitions"]["GET /caf\u00e9 \U0001F600"] == {END: 1.0}
    assert set(data["groups"][0]) == set(GROUP_KEYS)
    assert embedded_model(script)["note"] == "__GROUPS_JSON__"

    for missing in GROUP_KEYS:
        broken = {key: value for key, value in group.items() if key != missing}
        with pytest.raises(KeyError):
            generate_jmx(copy.deepcopy(model), think_times, profile, str(tmp_path / "broken.jmx"),
                         visit_groups=[broken])

    from jmx_generator import generator
    real = generator._groovy
    try:
        generator._groovy = lambda script, model_json: real("session_start.groovy", model_json)
        with pytest.raises(ValueError):
            generator._visit_group_script("{}", [group])
    finally:
        generator._groovy = real


def test_embedded_model_reads_a_model_in_pieces(tmp_path):
    """A general model longer than MAX_LITERAL_CHARS goes in chunks (['''...''', ...].join(''), _groovy in
    jmx_generator/generator.py): embedded_model recovers it identical, with ' and \\ split between chunks."""
    from jmx_generator.generator import MAX_LITERAL_CHARS
    model, think_times, profile = small_inputs()
    # The quotes and backslashes are repeated until the limit is passed: the cuts fall on them
    note = ("a'b''' c\\d \\' é\U0001F600 " * (MAX_LITERAL_CHARS // 10))
    model = {**model, "note": note}
    plan = tmp_path / "pieces.jmx"
    generate_jmx(copy.deepcopy(model), think_times, profile, str(plan))
    script = jsr223_scripts(plan)[FIRST]
    expression = embedded_literal(script)
    assert expression.startswith("[") and expression.endswith("].join('')")
    assert len(LITERAL.findall(expression)) > 1                     # it really goes in chunks
    general = embedded_model(script)
    assert general["note"] == note
    assert general["states"] == model["states"]
