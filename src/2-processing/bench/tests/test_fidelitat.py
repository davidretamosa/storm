"""The fidelity bench (T-FID brief): split, naive plan, new dimensions, orchestrator and report.

None of these tests launches JMeter: the test with JMeter is the short test of the workshop report.
"""
import json
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from bench import fidelitat, informe_fidelitat, ingenu, metrics, particio
from bench.tests.support import LOG, ROOT
from log_parser.parser import parse_logs


def line(session, endpoint="/a", method="GET", second=0, body=None, status=200):
    moment = datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=second)
    return json.dumps({"timestamp": moment.isoformat().replace("+00:00", "Z"), "sessionId": session,
                       "method": method, "endpoint": endpoint, "path": endpoint, "status": status,
                       "body": body}) + "\n"


def frame(lines, tmp_path, name="log.jsonl"):
    path = tmp_path / name
    path.write_text("".join(lines), encoding="utf-8")
    return parse_logs(str(path))


# --- split ------------------------------------------------------------------------------------------------

def test_a_session_never_splits(tmp_path):
    lines = [line(f"s{i % 40}", second=i) for i in range(400)] + [line(None, second=i) for i in range(60)]
    first, second, report = particio.split_lines(lines, 0.7, seed=3)
    sessions_first = {json.loads(x)["sessionId"] for x in first} - {None}
    sessions_second = {json.loads(x)["sessionId"] for x in second} - {None}
    assert not sessions_first & sessions_second
    assert len(first) + len(second) == len(lines)
    assert report["sessions"] == 40 and report["lines_without_session"] == 60
    # the lines without a session are spread one by one: some come out in both parts
    assert any(json.loads(x)["sessionId"] is None for x in first)
    assert any(json.loads(x)["sessionId"] is None for x in second)


def test_same_seed_same_split_and_order_does_not_matter():
    lines = [line(f"s{i % 30}", second=i) for i in range(300)]
    a = particio.split_lines(lines, 0.5, seed=7)[0]
    b = particio.split_lines(list(reversed(lines)), 0.5, seed=7)[0]
    assert sorted(a) == sorted(b)
    assert particio.split_lines(lines, 0.5, seed=8)[0] != a


def test_fraction_is_about_right():
    lines = [line(f"s{i}") for i in range(2000)]
    report = particio.split_lines(lines, 0.7, seed=0)[2]
    assert 0.66 < report["sessions_first"] / report["sessions"] < 0.74


def test_fraction_must_be_between_zero_and_one():
    with pytest.raises(ValueError):
        particio.split_lines([line("s")], 1.0)


def test_unreadable_lines_count_as_without_session():
    assert particio.line_sessions(["not json\n", line("x"), line("")]) == [None, "x", ""]


# --- naive plan ---------------------------------------------------------------------------------------------

def test_naive_log_is_random_with_fixed_pauses(tmp_path):
    lines = [line(f"s{i % 5}", "/a", second=i) for i in range(50)] + \
            [line(f"s{i % 5}", "/b", "POST", second=100 + i, body={"n": i}) for i in range(5)] + \
            [line(f"s{i % 5}", "/api/sessions", "POST", second=200 + i) for i in range(5)]
    df = frame(lines, tmp_path)
    rows, endpoints = ingenu.synthetic_rows(df, seed=0, sessions=400, exclude=["POST /api/sessions"])
    assert endpoints == ["GET /a", "POST /b"]
    out = pd.DataFrame(rows)
    assert set(out["method"] + " " + out["endpoint"]) == {"GET /a", "POST /b"}
    # at random with the same probability: /b, which in the log is 1 out of 11, here is half
    share_b = (out["endpoint"] == "/b").mean()
    assert 0.45 < share_b < 0.55
    # fixed 2 s pauses inside each session
    times = pd.to_datetime(out["timestamp"])
    gaps = times.groupby(out["sessionId"]).diff().dropna().dt.total_seconds()
    assert set(gaps) == {ingenu.PAUSE_S}
    # no empty session (the first step cannot end) and none longer than MAX_STEPS
    lengths = out.groupby("sessionId").size()
    assert len(lengths) == 400 and lengths.max() <= ingenu.MAX_STEPS
    # the bodies are copied from the log
    assert out.loc[out["endpoint"] == "/b", "body"].map(lambda b: isinstance(b, dict)).all()


def test_naive_plan_is_made_by_main_without_ai(tmp_path):
    plan = ingenu.build(ROOT / LOG, tmp_path / "ingenu.jmx", seed=0)
    assert plan["command"].endswith("--sin-ia --output ingenu.jmx")
    assert (tmp_path / "ingenu.jmx").exists()
    again = ingenu.build(ROOT / LOG, tmp_path / "ingenu2.jmx", seed=0)
    assert again["sha256"] == plan["sha256"]


# --- new dimensions -----------------------------------------------------------------------------------------

def test_first_request(tmp_path):
    df = metrics.requests(frame([line("a", "/x", second=0), line("a", "/y", second=1), line("b", "/y", second=2)],
                                tmp_path))
    assert metrics.first_requests(df) == {"GET /x": 1, "GET /y": 1}
    assert metrics.first_request_distance(df, df) == pytest.approx(0, abs=1e-9)


def test_body_quantiles(tmp_path):
    original = [line(f"s{i}", "/t", "POST", i, {"amount": float(i), "flag": True}) for i in range(20)]
    df = metrics.requests(frame(original, tmp_path))
    same = metrics.body_quantile_distance(df, df)
    assert same["mean"] == pytest.approx(0) and list(same["fields"]) == ["POST /t · amount"]   # not the boolean
    shifted = metrics.requests(frame([line(f"s{i}", "/t", "POST", i, {"amount": i + 19.0}) for i in range(20)],
                                     tmp_path, "b.jsonl"))
    # quantiles shifted 9 over a width (q90 - q10) of 15.2; shifted 19, the cap of 1
    shifted_9 = metrics.requests(frame([line(f"s{i}", "/t", "POST", i, {"amount": i + 9.0}) for i in range(20)],
                                       tmp_path, "b9.jsonl"))
    assert metrics.body_quantile_distance(df, shifted_9)["mean"] == pytest.approx(9 / 15.2)
    assert metrics.body_quantile_distance(df, shifted)["mean"] == 1
    nothing = metrics.requests(frame([line("s", "/t", "POST", 0, None)], tmp_path, "c.jsonl"))
    result = metrics.body_quantile_distance(df, nothing)
    # not making the request does not improve the score: the missing field is worth 1
    assert result["missing"] == ["POST /t · amount"] and result["mean"] == 1 and np.isnan(result["mean_present"])


def test_pct_2xx(tmp_path):
    df = frame([line("a", status=200), line("a", status=404), line("a", status=201), line("a", status=500)],
               tmp_path)
    assert metrics.pct_2xx(df) == 50


def test_visit_types_same_traffic_is_zero(tmp_path, monkeypatch):
    """The bench logic (centres and closest group), with the original's groups fixed: if find_visit_groups
    decided them, its validation gate could leave a single group with such a small log."""
    from traffic_model import visit_groups

    monkeypatch.setattr(visit_groups, "find_visit_groups",
                        lambda df, chain=None: ({s: int(s.startswith("w")) for s in df["session_id"].unique()},
                                                {"sessions": 60}))
    lines = []
    for i in range(60):   # two very different visit types
        if i % 2:
            lines += [line(f"r{i}", "/read", second=i * 100 + k) for k in range(8)]
        else:
            lines += [line(f"w{i}", "/write", "POST", i * 100 + k * 30, status=201) for k in range(2)]
    df = metrics.requests(frame(lines, tmp_path))
    types = metrics.VisitTypes(df)
    assert types.groups_n == 2 and types.proportions == {0: 30, 1: 30}
    same = types.distance(df)
    assert same["js"] == pytest.approx(0, abs=1e-9)
    only_readers = df[df["session_id"].str.startswith("r")]
    assert types.distance(only_readers)["js"] > 0.3


def test_visit_types_without_sessions(tmp_path):
    df = metrics.requests(frame([line(None, "/x")], tmp_path))
    types = metrics.VisitTypes(df)
    assert types.groups_n == 0 and np.isnan(types.distance(df)["js"])


def test_fidelity_has_the_new_dimensions():
    df = parse_logs(str(ROOT / LOG))
    result = metrics.fidelity(df, df, visit_types=metrics.VisitTypes(metrics.requests(df)))
    for key in ("first_request_js", "body_quantiles", "pct_2xx_original", "pct_2xx_generated", "visit_types"):
        assert key in result
    assert result["first_request_js"] == pytest.approx(0, abs=1e-9)
    assert result["visit_types"]["js"] == pytest.approx(0, abs=1e-9)


def test_profile(tmp_path):
    df = frame([line("a", "/x", second=0), line("a", "/y", second=4), line("b", "/x", second=10)], tmp_path)
    p = metrics.profile(df, bins=2)
    assert p["endpoints"] == {"GET /x": 2, "GET /y": 1}
    assert p["pauses_s"][0] == 4 and len(p["pauses_s"]) == len(metrics.PROFILE_QUANTILES)
    assert sum(p["time_shape"].values()) == 3


# --- orchestrator and report --------------------------------------------------------------------------------

def test_port_in_the_workshop_range():
    assert fidelitat.port_in_range() in fidelitat.PORTS


def test_plan_vusers(tmp_path):
    plan = tmp_path / "p.jmx"
    plan.write_text('<stringProp name="ThreadGroup.num_threads">${__P(vusers,7)}</stringProp>')
    assert fidelitat.plan_vusers(plan) == 7


def test_bench_without_jmeter_end_to_end(tmp_path):
    """Without runs (--runs 0): the split, the 3 plans, the ceiling, the summary and the HTML."""
    report = fidelitat.main(["--log", LOG, "--contra", "eco", "--runs", "0", "--sostre", "2",
                             "--out", str(tmp_path)])
    assert set(report["plans"]) == set(fidelitat.LABELS)
    assert report["properties"]["vusers"] == report["plans"]["amb_ia"]["vusers_del_pla"]
    assert report["summary"]["sostre"]["endpoint_js"]["n"] == 2
    assert "perfecte" not in report["summary"] and report["perfecte"]["sessions"] == 0   # without runs
    assert report["original"]["eco_note"] == fidelitat.ECO_NOTE
    saved = json.loads((tmp_path / "resum.json").read_text(encoding="utf-8"))
    assert saved["partition"]["seed"] == 0
    html = (tmp_path / "informe_fidelitat.html").read_text(encoding="utf-8")
    assert html.index("Prediction") < html.index("Traffic light")
    assert "Ceiling" in html
    assert "Mode: without the hourly curve" in html and report["curva_horaria"] is False


def test_semaphore_colours():
    ceiling = {"n": 20, "mean": 0.02, "low": 0.018, "high": 0.022}
    assert informe_fidelitat.light("endpoint_js", {"n": 5, "mean": 0.03}, ceiling) == informe_fidelitat.GREEN
    assert informe_fidelitat.light("endpoint_js", {"n": 5, "mean": 0.06}, ceiling) == informe_fidelitat.AMBER
    assert informe_fidelitat.light("endpoint_js", {"n": 5, "mean": 0.5}, ceiling) == informe_fidelitat.RED
    assert informe_fidelitat.light("endpoint_js", {"n": 0}, ceiling) == ""
    # with the perfect one higher than the ceiling, the reference is the perfect one
    perfect = {"n": 20, "mean": 0.06, "low": 0.055, "high": 0.065}
    assert informe_fidelitat.light("endpoint_js", {"n": 5, "mean": 0.06}, ceiling, perfect) == informe_fidelitat.GREEN


def test_report_renders_with_runs():
    ci = lambda m: {"n": 5, "mean": m, "low": m - 0.01, "high": m + 0.01}
    profile = {"endpoints": {"GET /a": 3, "GET /b": 1}, "first_request": {"GET /a": 1}, "bigrams": {},
               "pauses_s": list(range(21)), "session_length": list(range(21)),
               "session_duration_s": list(range(21)), "time_shape": {0: 2, 1: 2}, "pct_2xx": 100.0}
    report = {"log": "x.jsonl", "contra": "eco", "prediction": fidelitat.PREDICTION, "names": fidelitat.NAMES,
              "dimensions": [[k, n] for k, n, _ in fidelitat.DIMENSIONS], "split": 0.7, "seed": 0,
              "summary": {label: {k: ci(v) for k, _, _ in fidelitat.DIMENSIONS}
                          for label, v in (("ingenu", 0.3), ("sense_ia", 0.1), ("amb_ia", 0.05), ("sostre", 0.02))},
              "profiles": {name: profile for name in ("original", "ingenu", "sense_ia", "amb_ia")},
              "original": {"pct_no_2xx_log": 0.0, "pct_2xx_prova": 100.0, "eco_note": fidelitat.ECO_NOTE}}
    html = informe_fidelitat.render(report)
    assert html.count("<svg") >= 6
    assert ">yes<" in html and fidelitat.ECO_NOTE.replace("`", "&#x60;")[:20] in html


def test_ignored_requests_are_out_of_the_comparison_and_of_the_naive_plan(tmp_path):
    lines = [line(None, "/api/login", "POST", second=i) for i in range(10)] + \
            [line(f"s{i % 5}", "/a", second=20 + i) for i in range(30)]
    log = tmp_path / "v1.jsonl"
    log.write_text("".join(lines), encoding="utf-8")
    report = fidelitat.main(["--log", str(log), "--contra", "eco", "--runs", "0", "--sostre", "1",
                             "--ignorar", "POST /api/login", "--out", str(tmp_path / "out")])
    assert report["original"]["ignored"] == ["POST /api/login"]
    assert report["plans"]["ingenu"]["endpoints"] == ["GET /a"]
    assert "GET /api/login" not in report["profiles"]["original"]["endpoints"]
    assert set(report["profiles"]["original"]["endpoints"]) == {"GET /a"}


def test_perfect_reference_uses_real_sessions_of_the_training_part(tmp_path):
    report = fidelitat.main(["--log", LOG, "--contra", "eco", "--runs", "0", "--sostre", "3",
                             "--perfecte-sessions", "5", "--curva-horaria", "--out", str(tmp_path)])
    assert report["perfecte"] == {"sessions": 5, "runs": 3}
    assert report["properties"]["curva_horaria"] == 1 and report["properties"]["rampup"] == 0
    assert report["summary"]["perfecte"]["endpoint_js"]["n"] == 3
    assert "Perfect" in (tmp_path / "informe_fidelitat.html").read_text(encoding="utf-8")


def test_perfect_sample_is_only_training_sessions(tmp_path):
    train = frame([line(f"t{i}", "/a", second=i) for i in range(10)], tmp_path, "t.jsonl")
    test = frame([line(f"p{i}", "/a", second=i) for i in range(10)], tmp_path, "p.jsonl")
    results = fidelitat.perfect(train, test, 4, 2, 0, [], None)
    assert [r["sessions"] for r in results] == [4, 4]
    assert results[0]["fidelity"]["sessions_generated"] == 4
    assert results[0]["fidelity"]["endpoint_js"] == pytest.approx(0, abs=1e-9)


def test_stop_server_that_ignores_sigint():
    """The turn launches in the background and the child inherits SIGINT ignored: _stop has to stop it all the same."""
    import subprocess
    import sys
    import time

    from bench.run import _stop

    child = subprocess.Popen([sys.executable, "-c",
                              "import signal, time; signal.signal(signal.SIGINT, signal.SIG_IGN); time.sleep(60)"])
    time.sleep(0.5)
    started = time.time()
    _stop(child, timeout=1)
    assert child.poll() is not None
    assert time.time() - started < 10


def test_bankapp_health_check_is_ignored(tmp_path):
    """The bankapp logs the GET /actuator/health it is waited on to start: it is not traffic."""
    report = fidelitat.main(["--log", LOG, "--contra", "bankapp", "--bankapp-jar", str(tmp_path / "no_cal.jar"),
                             "--runs", "0", "--sostre", "0", "--plan-args=--session", "--out", str(tmp_path)])
    assert fidelitat.HEALTH in report["original"]["ignored"]
    assert "eco_note" not in report["original"]


def test_non_2xx_row_only_against_the_echo():
    profile = {"endpoints": {"GET /a": 1}, "first_request": {"GET /a": 1}, "bigrams": {}, "pauses_s": [1],
               "session_length": [1], "session_duration_s": [1], "time_shape": {0: 1}, "pct_2xx": 100.0}
    ci = {"n": 1, "mean": 0.1}
    report = {"log": "x.jsonl", "prediction": fidelitat.PREDICTION, "names": fidelitat.NAMES,
              "dimensions": [[k, n] for k, n, _ in fidelitat.DIMENSIONS], "split": 0.7, "seed": 0,
              "summary": {label: {k: ci for k, _, _ in fidelitat.DIMENSIONS} for label in fidelitat.LABELS},
              "profiles": {name: profile for name in ("original", *fidelitat.LABELS)},
              "original": {"pct_no_2xx_log": 12.5, "pct_2xx_prova": 87.5, "eco_note": fidelitat.ECO_NOTE}}
    eco = informe_fidelitat.render({**report, "contra": "eco"})
    assert "<th>% non-2xx of the original" in eco and eco.count("<td>12.5 %</td>") + eco.count("<td>12,5 %</td>") == 3
    bankapp = informe_fidelitat.render({**report, "contra": "bankapp"})
    assert "<th>% non-2xx of the original" not in bankapp
