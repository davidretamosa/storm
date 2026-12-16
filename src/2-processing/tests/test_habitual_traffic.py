"""Usual traffic (T-1 chain of the AI layer). T-1.1: the net pauses build_think_times already makes."""
import hashlib
import json
import re
import socket
from datetime import datetime
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import escape

import pandas as pd
import pytest

import bench.jmeter
from bench.tests.support import INPUTS, generate, sha256
from jmx_generator.generator import hourly_curve_script
from log_parser.parser import parse_logs
from traffic_model.habitual import (
    CURVE_PROPERTY, concurrency_curve, error_rates, reference_durations, side_file_path, write_side_file,
)
from traffic_model.payloads import build_path_params
from traffic_model.session import remove_session_requests
from traffic_model.status_filter import successful_rows
from traffic_model.think_time import build_think_times

# src/2-processing, to read the sample logs from any folder
ROOT = Path(__file__).resolve().parents[1]
SAMPLE_LOG = ROOT / "samples" / "access_sample.log"
BANKAPP_LOG = ROOT.parent / "1-input" / "java-app-mock" / "logs" / "bankapp.jsonl"
REFERENCE_LOG = ROOT / "bench" / "data" / "bankapp_vall_pic_3h.jsonl"

# testname of the hourly curve TestAction in the plan (T-1.4)
CURVE_TESTNAME = "STORM-AI: hourly curve"

# Reference instant of the synthetic tables: "second" counts the seconds from here
ORIGIN = pd.Timestamp("2026-01-01T00:00:00Z")


def steps_table(rows):
    """Synthetic request table, with the columns build_think_times reads.

    Each row is a dictionary with "second" (seconds since ORIGIN) and "endpoint" (e.g. "/a"),
    required, and optionally "session", "method", "duration" and "kind"
    (by default "s", "GET", None and "end"). For a row without a session or without a kind,
    None is passed explicitly.
    """
    defaults = {"session": "s", "method": "GET", "duration": None, "kind": "end"}
    filled = [{**defaults, **row} for row in rows]
    return pd.DataFrame({
        "session_id": [row["session"] for row in filled],
        "timestamp": pd.to_datetime(
            [ORIGIN + pd.Timedelta(seconds=row["second"]) for row in filled], utc=True
        ),
        "method": [row["method"] for row in filled],
        "endpoint": [row["endpoint"] for row in filled],
        "duration_ms": pd.Series([row["duration"] for row in filled], dtype=float),
        "timestamp_kind": [row["kind"] for row in filled],
    })


def pause(df, source="GET /a", target="GET /b"):
    """Pauses (quantiles) of the source -> target transition, with 2 samples."""
    return build_think_times(df, samples=2)[source][target]


def test_net_pause_start_then_end():
    # Start of /a + its duration = end of /a; end of /b - its duration = start of /b
    df = steps_table([
        {"second": 0, "endpoint": "/a", "duration": 200, "kind": "start"},
        {"second": 2, "endpoint": "/b", "duration": 300},
    ])
    assert pause(df) == [1500, 1500]


def test_net_pause_end_then_start():
    # End of /a and start of /b: the gap is already the pause, nothing is subtracted
    df = steps_table([
        {"second": 0, "endpoint": "/a", "duration": 200},
        {"second": 2, "endpoint": "/b", "duration": 300, "kind": "start"},
    ])
    assert pause(df) == [2000, 2000]


def test_net_pause_uses_the_next_request_of_the_same_session():
    # The sessions overlap in time: each pause subtracts the duration of the next one of ITS session
    df = steps_table([
        {"second": 0, "endpoint": "/a", "duration": 100},
        {"second": 1, "endpoint": "/x", "duration": 900, "session": "t"},
        {"second": 2, "endpoint": "/b", "duration": 300},
        {"second": 5, "endpoint": "/y", "duration": 50, "session": "t"},
    ])
    think = build_think_times(df, samples=2)
    assert think["GET /a"]["GET /b"] == [1700, 1700]
    assert think["GET /x"]["GET /y"] == [3950, 3950]


def test_net_pause_negative_duration_does_not_lengthen():
    # A negative duration counts as 0: it does not make the pause longer
    df = steps_table([
        {"second": 0, "endpoint": "/a", "duration": 200},
        {"second": 2, "endpoint": "/b", "duration": -500},
    ])
    assert pause(df) == [2000, 2000]


def test_net_pause_missing_duration_subtracts_nothing():
    df = steps_table([
        {"second": 0, "endpoint": "/a", "duration": 200},
        {"second": 2, "endpoint": "/b"},
    ])
    assert pause(df) == [2000, 2000]


def test_net_pause_is_never_negative():
    # The duration of /b is longer than the gap: the pause stays at 0
    df = steps_table([
        {"second": 0, "endpoint": "/a", "duration": 200},
        {"second": 2, "endpoint": "/b", "duration": 5000},
    ])
    assert pause(df) == [0, 0]


def test_net_pause_unknown_kind_subtracts_nothing():
    # Without knowing whether the time is a start or an end one, the gap is not corrected
    df = steps_table([
        {"second": 0, "endpoint": "/a", "duration": 200, "kind": None},
        {"second": 2, "endpoint": "/b", "duration": 300, "kind": None},
    ])
    assert pause(df) == [2000, 2000]


def test_net_pause_is_capped_after_subtracting():
    # 300000 - 300 = 299700, which is still above the 120 s cap
    df = steps_table([
        {"second": 0, "endpoint": "/a", "duration": 200},
        {"second": 300, "endpoint": "/b", "duration": 300},
    ])
    assert pause(df) == [120000, 120000]


def test_net_pause_unsorted_input():
    # The rows arrive unsorted: they are sorted by time before computing the gap
    df = steps_table([
        {"second": 2, "endpoint": "/b", "duration": 300},
        {"second": 0, "endpoint": "/a", "duration": 200},
    ])
    assert pause(df) == [1700, 1700]


def test_net_pause_ignores_rows_without_session():
    # The request without a session does not get in between /a and /b
    df = steps_table([
        {"second": 0, "endpoint": "/a", "duration": 200},
        {"second": 1, "endpoint": "/z", "duration": 999, "session": None},
        {"second": 2, "endpoint": "/b", "duration": 300},
    ])
    assert pause(df) == [1700, 1700]


def test_net_pause_without_duration_column():
    # Negative control: without the duration column there is no correction
    df = steps_table([
        {"second": 0, "endpoint": "/a"},
        {"second": 2, "endpoint": "/b"},
    ]).drop(columns=["duration_ms"])
    assert pause(df) == [2000, 2000]


@pytest.mark.parametrize("kind, expected", [
    (None, [1700, 1700]),         # without timestampKind: the bank format is an end one
    ("end", [1700, 1700]),
    ("start", [1800, 1800]),
    ("unknown", [2000, 2000]),
])
def test_net_pause_from_a_jsonl_log(tmp_path, kind, expected):
    # End-to-end positive control: from the .jsonl to the pause, going through parse_logs
    lines = []
    for timestamp, endpoint, duration in [
        ("2026-10-01T09:00:00.000Z", "/a", 200),
        ("2026-10-01T09:00:02.000Z", "/b", 300),
    ]:
        entry = {
            "timestamp": timestamp,
            "sessionId": "s",
            "method": "GET",
            "endpoint": endpoint,
            "path": endpoint,
            "status": 200,
            "durationMs": duration,
        }
        if kind is not None:
            entry["timestampKind"] = kind
        lines.append(json.dumps(entry))
    log_file = tmp_path / "pausas.jsonl"
    log_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    assert pause(parse_logs(log_file)) == expected


def test_net_pause_missing_current_duration_subtracts_nothing():
    # The time of /a is a start one but its duration is not known: it counts as 0
    df = steps_table([
        {"second": 0, "endpoint": "/a", "kind": "start"},
        {"second": 2, "endpoint": "/b", "duration": 300, "kind": "start"},
    ])
    assert pause(df) == [2000, 2000]


def test_net_pause_uses_the_next_kind_of_the_same_session():
    # The next row in time belongs to session t (start), but the next one
    # of session s is /b (end): the duration of /b is subtracted
    df = steps_table([
        {"second": 0, "endpoint": "/a", "duration": 100},
        {"second": 1, "endpoint": "/x", "duration": 900, "session": "t", "kind": "start"},
        {"second": 2, "endpoint": "/b", "duration": 300},
        {"second": 5, "endpoint": "/y", "duration": 50, "session": "t", "kind": "start"},
    ])
    think = build_think_times(df, samples=2)
    assert think["GET /a"]["GET /b"] == [1700, 1700]
    assert think["GET /x"]["GET /y"] == [3100, 3100]


def test_net_pause_from_an_otel_log_with_start_time(tmp_path):
    # OTel with startTimeUnixNano: the time is a start one, the duration of /a is subtracted
    start = pd.Timestamp("2026-10-01T09:00:00Z").value  # nanosegundos Unix
    lines = []
    for offset_ms, endpoint, duration_ms in [(0, "/a", 200), (2000, "/b", 300)]:
        begin = start + offset_ms * 1_000_000
        lines.append(json.dumps({
            "startTimeUnixNano": str(begin),
            "endTimeUnixNano": str(begin + duration_ms * 1_000_000),
            "attributes": {
                "http.request.method": "GET",
                "http.route": endpoint,
                "session.id": "s",
            },
        }))
    log_file = tmp_path / "pausas_otel.jsonl"
    log_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    df = parse_logs(log_file)
    assert list(df["timestamp_kind"]) == ["start", "start"]
    assert pause(df) == [1800, 1800]


# ---------------------------------------------------------------------------
# T-1.2: the path {id}s, only from 2xx requests (--habitual-traffic)
# ---------------------------------------------------------------------------

# sha256 of traffic_model/status_filter.py (with LF line endings): T-3.1 creates the same file, byte for byte
STATUS_FILTER_SHA256 = "788813b0b90ffab7ca1e58d5be03e655fa85a9c15e94401ea6f59ae7efc046dd"


def requests_table(rows):
    """Synthetic request table: each row is (method, endpoint, path, status).

    The `status` column is numeric, as parse_logs leaves it (a None stays as NaN).
    """
    df = pd.DataFrame(rows, columns=["method", "endpoint", "path", "status"])
    df["status"] = pd.to_numeric(df["status"], errors="coerce")
    return df


def split_plan(path, drop_curve=False):
    """Splits a .jmx into (rest, models): the text of the plan without the models, and the models.

    In each Groovy script with the embedded model (parseText('''...''') or, if it is big,
    parseText(['''...''', ...].join(''))), the JSON is unescaped
    (the reverse of jmx_generator/generator.py), loaded with json.loads and __MODEL__ is left in the text.
    With drop_curve, the hourly curve TestAction (T-1.4) and the hashTree after it are removed first.
    """
    root = ET.parse(path).getroot()
    if drop_curve:
        found = [(parent, list(parent).index(child)) for parent in root.iter() for child in parent
                 if child.tag == "TestAction" and child.get("testname") == CURVE_TESTNAME]
        for parent, index in found:
            action, tree = list(parent)[index:index + 2]
            parent.remove(tree)
            parent.remove(action)
    models = []
    for prop in root.iter("stringProp"):
        if prop.get("name") != "script" or not prop.text:
            continue
        match = EMBEDDED_MODEL.search(prop.text)
        if not match:
            continue
        # A '''...''' literal or, if the model is big, ['''...''', '''...'''].join(''): each literal with \ and ' escaped
        chunks = GROOVY_LITERAL.findall(match.group(1))
        models.append(json.loads("".join(re.sub(r"\\(.)", r"\1", chunk, flags=re.S) for chunk in chunks)))
        prop.text = prop.text[:match.start()] + "parseText('''__MODEL__''')" + prop.text[match.end():]
    return ET.tostring(root, encoding="unicode"), models


GROOVY_LITERAL = re.compile(r"'''((?:\\.|[^\\'])*)'''")
# parseText( + a literal, or a list of literals joined with .join(''), + )
EMBEDDED_MODEL = re.compile(r"parseText\(('''(?:\\.|[^\\'])*'''|\[(?:'''(?:\\.|[^\\'])*'''(?:, )?)+\]\.join\(''\))\)",
                            re.S)


def test_successful_rows_keeps_2xx_and_unknown():
    # The limits of the 2xx range: 199 and 300-303 are not good responses either
    statuses = [199, 200, 204, 299, 300, 301, 302, 303, 304, 400, 404, 500, None]
    df = requests_table([("GET", "/a", "/a", s) for s in statuses])
    kept = successful_rows(df)["status"].tolist()
    assert kept[:3] == [200, 204, 299]
    assert len(kept) == 4 and pd.isna(kept[3])


def test_successful_rows_without_status_returns_the_log():
    # Negative control: if there are no response codes, nothing is filtered (same object)
    without_column = pd.DataFrame({"method": ["GET"], "endpoint": ["/a"], "path": ["/a"]})
    assert successful_rows(without_column) is without_column
    empty_column = requests_table([("GET", "/a", "/a", None), ("GET", "/b", "/b", None)])
    assert successful_rows(empty_column) is empty_column
    assert successful_rows(None) is None


def test_successful_rows_does_not_change_its_input():
    df = requests_table([("GET", "/a", "/a", 200), ("GET", "/a", "/a", 500), ("GET", "/a", "/a", None)])
    before = df.copy()
    successful_rows(df)
    pd.testing.assert_frame_equal(df, before)


def test_status_filter_is_the_shared_file():
    content = (ROOT / "traffic_model" / "status_filter.py").read_bytes()
    assert hashlib.sha256(content).hexdigest() == STATUS_FILTER_SHA256


def test_path_params_only_2xx_drops_failed_ids():
    df = requests_table([("GET", "/a/{id}", "/a/1", 200), ("GET", "/a/{id}", "/a/2", 404)])
    assert build_path_params(df, only_2xx=True)["GET /a/{id}"]["id"] == [["1", 1.0]]
    assert build_path_params(df, only_2xx=False)["GET /a/{id}"]["id"] == [["1", 0.5], ["2", 0.5]]


def test_path_params_only_2xx_304_is_a_failure():
    # To learn ids, a 304 does not count as a good response
    df = requests_table([("GET", "/a/{id}", "/a/1", 200), ("GET", "/a/{id}", "/a/2", 304)])
    assert build_path_params(df, only_2xx=True)["GET /a/{id}"]["id"] == [["1", 1.0]]


def test_path_params_only_2xx_keeps_lines_without_status():
    # Without a code it is not known whether it failed: the line stays
    df = requests_table([
        ("GET", "/a/{id}", "/a/1", 200),
        ("GET", "/a/{id}", "/a/2", None),
        ("GET", "/a/{id}", "/a/3", 404),
    ])
    assert build_path_params(df, only_2xx=True)["GET /a/{id}"]["id"] == [["1", 0.5], ["2", 0.5]]


def test_path_params_only_2xx_keeps_a_request_without_any_2xx():
    # If no line of the request is 2xx, it stays whole (otherwise, it would disappear from the plan).
    # There are other requests with 2xx (one with the same path and another method): the rule is per
    # request, not over the whole log, and each request learns only from its own lines
    df = requests_table([
        ("POST", "/b/{id}", "/b/1", 400),
        ("POST", "/b/{id}", "/b/2", 400),
        ("GET", "/b/{id}", "/b/7", 200),
        ("GET", "/c", "/c", 200),
    ])
    params = build_path_params(df, only_2xx=True)
    assert params["POST /b/{id}"]["id"] == [["1", 0.5], ["2", 0.5]]
    assert params["GET /b/{id}"]["id"] == [["7", 1.0]]


def test_path_params_only_2xx_on_the_sample_log():
    # Positive control: in the sample log, 3 withdrawals with 400 stop counting
    df = parse_logs(SAMPLE_LOG)
    request = "POST /api/accounts/{id}/withdraw"
    everything = build_path_params(df, only_2xx=False)[request]["id"]
    assert [value for value, _ in everything] == ["5", "4", "2"]
    assert [p for _, p in everything] == pytest.approx([2 / 3, 2 / 9, 1 / 9])
    accepted = dict(build_path_params(df, only_2xx=True)[request]["id"])
    assert accepted == pytest.approx({"5": 2 / 3, "2": 1 / 6, "4": 1 / 6})


@pytest.mark.parametrize("log_file", [SAMPLE_LOG, BANKAPP_LOG], ids=["sample", "bankapp"])
def test_path_params_default_is_unchanged(log_file):
    df = parse_logs(log_file)
    assert build_path_params(df) == build_path_params(df, only_2xx=False)


@pytest.mark.parametrize("name", ["logs", "logs+jar", "logs+jar+session", "bankapp+session"])
def test_flag_changes_only_path_params(tmp_path, name):
    plain = generate(INPUTS[name], tmp_path / "sin.jmx")
    habitual = generate(INPUTS[name] + ["--habitual-traffic"], tmp_path / "con.jmx")
    plain_rest, plain_models = split_plan(plain)
    habitual_rest, habitual_models = split_plan(habitual, drop_curve=True)

    # (a) without the models (or the T-1.4 hourly curve), the plan is identical
    assert plain_models and len(plain_models) == len(habitual_models)
    assert plain_rest == habitual_rest
    for before, after in zip(plain_models, habitual_models):
        # (b) the models only differ in path_params
        assert set(before) == set(after)
        assert {key for key in before if before[key] != after[key]} == {"path_params"}
        # (c) and path_params does change
        assert before["path_params"] != after["path_params"]


def test_flag_without_logs_changes_nothing(tmp_path):
    plain = generate(INPUTS["jar"], tmp_path / "sin.jmx")
    habitual = generate(INPUTS["jar"] + ["--habitual-traffic"], tmp_path / "con.jmx")
    assert sha256(plain) == sha256(habitual)


# --- T-1.3: <plan>.jmx.ai.json (durations, errors and the hourly curve) ---

def durations_table(values, method="GET", endpoint="/a"):
    """Synthetic table of a single request with these durations (ms); a None stays as NaN."""
    df = pd.DataFrame({"method": method, "endpoint": endpoint, "duration_ms": values})
    df["duration_ms"] = pd.to_numeric(df["duration_ms"], errors="coerce")
    return df


def sessions_table(rows):
    """Synthetic request table: each row is (session_id, second), with second since ORIGIN."""
    return pd.DataFrame({
        "session_id": [session for session, _ in rows],
        "timestamp": [ORIGIN + pd.Timedelta(seconds=second) for _, second in rows],
        "method": "GET",
        "endpoint": "/a",
    })


def test_reference_durations_by_hand():
    df = durations_table(list(range(1, 21)))
    assert reference_durations(df) == {"GET /a": {"requests": 20, "p50_ms": 10.5, "p95_ms": pytest.approx(19.05)}}


def test_reference_durations_skip_unknown_and_negative():
    # An unknown duration is not known; a negative one is a log error: neither of them counts
    result = reference_durations(durations_table([10, None, -5, 30]))["GET /a"]
    assert result["requests"] == 2
    assert result["p50_ms"] == pytest.approx(20.0)


def test_reference_durations_zero_counts_with_three_decimals():
    # A duration of 0 ms is valid (>= 0); the p50 of [0, 1.234] has 3 decimals
    result = reference_durations(durations_table([0, 1.234]))["GET /a"]
    assert result["requests"] == 2
    assert result["p50_ms"] == pytest.approx(0.617)


def test_reference_durations_without_durations():
    # Negative control: without the column, or with the column empty, there is no table
    without_column = pd.DataFrame({"method": ["GET"], "endpoint": ["/a"]})
    assert reference_durations(without_column) == {}
    assert reference_durations(durations_table([None, None])) == {}
    assert reference_durations(None) == {}


def test_error_rates_by_hand():
    df = requests_table([("GET", "/a", "/a", s) for s in [200] * 7 + [404] * 2 + [503, None]])
    result = error_rates(df)["GET /a"]
    assert result["requests"] == 10
    assert result["4xx"] == pytest.approx(0.2)
    assert result["5xx"] == pytest.approx(0.1)


def test_error_rates_without_status():
    without_column = pd.DataFrame({"method": ["GET"], "endpoint": ["/a"]})
    assert error_rates(without_column) == {}
    assert error_rates(requests_table([("GET", "/a", "/a", None)])) == {}
    assert error_rates(None) == {}


def test_curve_valley_peak_valley():
    # One session all the time and two more in the middle third: valley, peak, valley.
    # The lines without a session before do not count: the curve starts at the first session
    df = sessions_table([(None, -600), ("", -300), ("a", 0), ("a", 1800),
                         ("b", 600), ("b", 1200), ("c", 600), ("c", 1200)])
    curve = concurrency_curve(df)
    assert curve["values"] == pytest.approx([1 / 3, 1.0, 1 / 3], abs=1e-4)
    assert curve["slice_seconds"] == pytest.approx(600)
    assert curve["start"] == ORIGIN.isoformat()


@pytest.mark.parametrize("seconds, slices", [(599, 1), (601, 2), (3601, 7)])
def test_curve_last_slice_is_not_a_residue(seconds, slices):
    # The slots are readjusted to cover the log exactly: the last one is not an almost empty piece
    curve = concurrency_curve(sessions_table([("a", 0), ("a", seconds)]))
    assert len(curve["values"]) == slices
    assert curve["values"] == pytest.approx([1.0] * slices)
    assert curve["slice_seconds"] == pytest.approx(seconds / slices)


def test_curve_long_log_widens_the_slices():
    # 3 days of log are more than 288 slots of 10 min: the slots get wider
    curve = concurrency_curve(sessions_table([("a", 0), ("a", 3 * 24 * 3600)]))
    assert len(curve["values"]) == 288
    assert curve["slice_seconds"] == pytest.approx(3 * 24 * 3600 / 288)


def test_curve_empty_session_does_not_count():
    # The pseudo-session "" (login and logout without a session) would be open from the first line to the last:
    # if it counted, the second slot would be worth ~0.5
    df = sessions_table([("a", 0), ("a", 600), ("b", 1199), ("b", 1200), ("", 0), ("", 1200)])
    values = concurrency_curve(df)["values"]
    assert len(values) == 2
    assert values[0] == 1.0
    assert values[1] < 0.01


def test_no_sessions_no_curve():
    # The mode without sessions: without sessions there is no curve
    without_column = pd.DataFrame({"timestamp": [ORIGIN, ORIGIN + pd.Timedelta(seconds=60)]})
    assert concurrency_curve(without_column) is None
    assert concurrency_curve(sessions_table([(None, 0), (None, 60)])) is None
    assert concurrency_curve(sessions_table([("", 0), ("", 60)])) is None
    assert concurrency_curve(None) is None


def test_curve_of_the_reference_log():
    # Positive control: the reference log has a valley, a peak and a valley of one hour each
    df, _ = remove_session_requests(parse_logs(REFERENCE_LOG), None, "/api/sessions")
    curve = concurrency_curve(df)
    values = curve["values"]
    assert len(values) == 18
    assert curve["slice_seconds"] == pytest.approx(599.3, abs=0.05)
    assert all(v >= 0.9 for v in values[6:12])
    assert all(v <= 0.36 for v in values[:6] + values[12:])
    assert max(values) == 1.0
    # The time of the first session (without the session requests)
    assert curve["start"] == "2026-10-28T19:23:58.601296+00:00"


def test_the_sample_log_figures():
    # The figures of the sample log (table in point 3 of the brief)
    df = parse_logs(SAMPLE_LOG)
    withdraw = error_rates(df)["POST /api/accounts/{id}/withdraw"]
    assert withdraw["requests"] == 9
    assert withdraw["4xx"] == pytest.approx(0.3333)
    curve = concurrency_curve(df)
    assert curve["slice_seconds"] == pytest.approx(561.6, abs=0.05)
    assert curve["values"] == pytest.approx([0.5008, 0.386, 1.0, 0.854])


def test_side_file_path():
    assert side_file_path("output/plan.jmx") == Path("output/plan.jmx.ai.json")


def test_side_file_with_the_flag(tmp_path):
    plan = generate(INPUTS["bankapp+session"] + ["--habitual-traffic"], tmp_path / "plan.jmx")
    content = json.loads(side_file_path(plan).read_text(encoding="utf-8"))
    # "diagnostico" is added by main.py (T-L) after write_side_file
    assert list(content) == ["flag", "curve_property", "curve", "reference_durations", "error_rates", "diagnostico"]
    assert content["flag"] == "--habitual-traffic"
    assert content["curve_property"] == "-Jcurva_horaria=1"
    assert len(content["curve"]["values"]) == 51
    assert content["curve"]["slice_seconds"] == pytest.approx(590.5, abs=0.05)
    assert content["curve"]["values"][0] == 1.0
    assert content["error_rates"]["POST /api/transfers"] == {
        "requests": 29, "4xx": pytest.approx(0.0345), "5xx": 0.0}
    assert content["reference_durations"]["GET /api/accounts/{id}"] == {
        "requests": 187, "p50_ms": pytest.approx(59.0), "p95_ms": pytest.approx(115.7)}
    # Durations and errors come from the whole log as read, also from the session requests
    assert "POST /api/sessions" in content["reference_durations"]
    assert "POST /api/sessions" in content["error_rates"]


def test_curve_comes_from_the_log_without_session_requests(tmp_path):
    # The session DELETE of "b" carries its sessionId and would stretch it to the end: without it, "b" lasts 1 s
    line = ('{{"timestamp":"2026-01-01T00:{minute}:00Z","sessionId":"{session}","userId":1,"method":"{method}",'
            '"endpoint":"{endpoint}","path":"{path}","status":200,"durationMs":5}}')
    rows = [("00", "a", "GET", "/api/x", "/api/x"), ("00", "b", "GET", "/api/x", "/api/x"),
            ("10", "a", "GET", "/api/x", "/api/x"), ("20", "a", "GET", "/api/x", "/api/x"),
            ("20", "b", "DELETE", "/api/sessions/{id}", "/api/sessions/b")]
    log = tmp_path / "log.jsonl"
    log.write_text("\n".join(
        line.format(minute=m, session=s, method=me, endpoint=e, path=pa) for m, s, me, e, pa in rows) + "\n",
        encoding="utf-8")
    plan = generate(["--logs", str(log), "--session", "--habitual-traffic"], tmp_path / "plan.jmx")
    content = json.loads(side_file_path(plan).read_text(encoding="utf-8"))
    assert content["curve"]["values"] == pytest.approx([1.0, 0.9983])
    # the durations do come from the whole log, with the session DELETE
    assert "DELETE /api/sessions/{id}" in content["reference_durations"]


def test_side_file_without_logs(tmp_path):
    plan = generate(INPUTS["jar"] + ["--habitual-traffic"], tmp_path / "plan.jmx")
    content = json.loads(side_file_path(plan).read_text(encoding="utf-8"))
    assert content["curve"] is None
    assert content["curve_property"] is None
    assert content["reference_durations"] == {}
    assert content["error_rates"] == {}


@pytest.mark.parametrize("name", list(INPUTS))
def test_no_side_file_without_the_flag(tmp_path, name):
    # Negative control: without the flag no .ai.json is written
    folder = tmp_path / "sin"
    generate(INPUTS[name], folder / "plan.jmx")
    assert list(folder.rglob("*.ai.json")) == []
    assert (folder / "plan.jmx").exists()


def test_write_side_file_writes_utf8_json(tmp_path):
    # Without a curve: curve and curve_property set to null; the JSON ends with a newline
    path = write_side_file(tmp_path / "p.jmx", None, None)
    text = path.read_text(encoding="utf-8")
    assert path == tmp_path / "p.jmx.ai.json"
    assert text.endswith("}\n")
    assert json.loads(text)["curve_property"] is None


# --- T-1.4: the hourly curve in the plan, off unless -Jcurva_horaria=1 ---

CURVE_VALUES = re.compile(r"double\[\] curve = \[(.*?)\] as double\[\]")


def curve_values_of(script):
    """The curve values embedded in the timer script."""
    return [float(v) for v in CURVE_VALUES.search(script).group(1).split(",")]


def thread_group_children(path):
    """The children of the hashTree that follows the plan's Thread Group, in order."""
    root = ET.parse(path).getroot()
    for parent in root.iter("hashTree"):
        children = list(parent)
        for index, child in enumerate(children):
            if child.tag == "ThreadGroup":
                return list(children[index + 1])
    raise AssertionError("the plan has no Thread Group")


def test_hourly_curve_script_carries_the_values():
    script = hourly_curve_script([1.0, 0.25, 0.0, 0.5])
    assert "double[] curve = [1.0, 0.25, 0.0, 0.5] as double[]" in script
    assert "Math.floor" in script
    assert "ctx.getThread().stop()" in script
    assert "__CURVE_VALUES__" not in script


def test_the_script_reads_the_property_of_the_side_file(tmp_path):
    # The property name is the same in the plan and in the .ai.json: if it changes in only one of them, this fails
    script = hourly_curve_script([1.0])
    assert f'props.getProperty("{CURVE_PROPERTY}", "0").trim() != "1"' in script
    plan = generate(INPUTS["bankapp+session"] + ["--habitual-traffic"], tmp_path / "plan.jmx")
    content = json.loads(side_file_path(plan).read_text(encoding="utf-8"))
    assert content["curve_property"] == f"-J{CURVE_PROPERTY}=1"


def test_the_curve_goes_right_before_the_new_session(tmp_path):
    plan = generate(INPUTS["bankapp+session"] + ["--habitual-traffic"], tmp_path / "plan.jmx")
    children = thread_group_children(plan)
    actions = [(i, c) for i, c in enumerate(children) if c.tag == "TestAction"]
    curve = [(i, c) for i, c in actions if c.get("testname") == CURVE_TESTNAME]
    assert len(curve) == 1
    index = curve[0][0]
    # The next TestAction is "New session": the wait goes before picking the first request
    following = [c for i, c in actions if i > index]
    assert following[0].get("testname") == "New session"
    timers = list(children[index + 1].iter("JSR223Timer"))
    assert children[index + 1].tag == "hashTree" and len(timers) == 1
    # And right next to it (T-R, risk of T-1.4): after the curve hashTree there is nothing else before
    # «New session», not even an element that is not a TestAction
    assert children[index + 2].tag == "TestAction"
    assert children[index + 2].get("testname") == "New session"
    script = next(p.text for p in timers[0] if p.get("name") == "script")
    content = json.loads(side_file_path(plan).read_text(encoding="utf-8"))
    assert len(content["curve"]["values"]) == 51
    assert curve_values_of(script) == content["curve"]["values"]


def test_no_curve_without_sessions(tmp_path):
    # Negative control: a log without sessionId (the mode without sessions) has no curve, neither in the plan nor in the .ai.json
    line = ('{{"timestamp":"2026-01-01T00:{minute}:00Z","userId":1,"method":"GET",'
            '"endpoint":"/api/x","path":"/api/x","status":200,"durationMs":5}}')
    log = tmp_path / "log.jsonl"
    log.write_text("\n".join(line.format(minute=m) for m in ("00", "10", "20")) + "\n", encoding="utf-8")
    plan = generate(["--logs", str(log), "--habitual-traffic"], tmp_path / "plan.jmx")
    assert CURVE_TESTNAME not in plan.read_text(encoding="utf-8")
    content = json.loads(side_file_path(plan).read_text(encoding="utf-8"))
    assert content["curve"] is None


# Real JMeter: a minimal plan of 4 threads and 24 s, with the curve timer and a 200 ms sample
MINIMAL_PLAN = """<?xml version="1.0" encoding="UTF-8"?>
<jmeterTestPlan version="1.2" properties="5.0" jmeter="5.6.3">
  <hashTree>
    <TestPlan guiclass="TestPlanGui" testclass="TestPlan" testname="Curva horaria"/>
    <hashTree>
      <ThreadGroup guiclass="ThreadGroupGui" testclass="ThreadGroup" testname="Hilos">
        <stringProp name="ThreadGroup.on_sample_error">continue</stringProp>
        <elementProp name="ThreadGroup.main_controller" elementType="LoopController" guiclass="LoopControlPanel" testclass="LoopController">
          <boolProp name="LoopController.continue_forever">false</boolProp>
          <intProp name="LoopController.loops">-1</intProp>
        </elementProp>
        <stringProp name="ThreadGroup.num_threads">4</stringProp>
        <stringProp name="ThreadGroup.ramp_time">0</stringProp>
        <boolProp name="ThreadGroup.scheduler">true</boolProp>
        <stringProp name="ThreadGroup.duration">24</stringProp>
        <stringProp name="ThreadGroup.delay">0</stringProp>
      </ThreadGroup>
      <hashTree>
        <TestAction guiclass="TestActionGui" testclass="TestAction" testname="Curva">
          <intProp name="ActionProcessor.action">1</intProp>
          <intProp name="ActionProcessor.target">0</intProp>
          <stringProp name="ActionProcessor.duration">0</stringProp>
        </TestAction>
        <hashTree>
          <JSR223Timer guiclass="TestBeanGUI" testclass="JSR223Timer" testname="Wait for the slot">
            <stringProp name="scriptLanguage">groovy</stringProp>
            <stringProp name="parameters"></stringProp>
            <stringProp name="filename"></stringProp>
            <stringProp name="cacheKey">true</stringProp>
            <stringProp name="script">{script}</stringProp>
          </JSR223Timer>
          <hashTree/>
        </hashTree>
        <JSR223Sampler guiclass="TestBeanGUI" testclass="JSR223Sampler" testname="marca">
          <stringProp name="scriptLanguage">groovy</stringProp>
          <stringProp name="parameters"></stringProp>
          <stringProp name="filename"></stringProp>
          <stringProp name="cacheKey">true</stringProp>
          <stringProp name="script">Thread.sleep(200)</stringProp>
        </JSR223Sampler>
        <hashTree/>
      </hashTree>
    </hashTree>
  </hashTree>
</jmeterTestPlan>
"""

needs_jmeter = pytest.mark.skipif(not bench.jmeter.jmeter_binary().exists(), reason="no JMeter")


def assert_clean_log(log):
    # If the Groovy does not compile, the timer fails but the threads go on: only jmeter.log says so
    text = Path(log).read_text(encoding="utf-8", errors="replace")
    errors = [line for line in text.splitlines() if " ERROR " in line or "ScriptException" in line]
    assert errors == []


def run_minimal_plan(tmp_path, values, properties=None):
    """Launches the minimal plan with this curve; returns (JTL, path of jmeter.log)."""
    plan = tmp_path / "curva.jmx"
    plan.write_text(MINIMAL_PLAN.replace("{script}", escape(hourly_curve_script(values))), encoding="utf-8")
    jtl, log = tmp_path / "curva.jtl", tmp_path / "jmeter.log"
    code, output = bench.jmeter.run(plan, jtl, log, properties)
    assert code == 0, output
    assert_clean_log(log)
    return bench.jmeter.read_jtl(jtl), log


def thread_number(name):
    """Thread k (0, 1, ...) is the one whose threadName ends in -{k+1}."""
    return int(str(name).rsplit("-", 1)[1]) - 1


TEST_START = re.compile(r"^(\S+ \S+) INFO o\.a\.j\.e\.StandardJMeterEngine: Running the test!", re.M)


def jmeter_start_ms(log):
    """Start time of the test (ms since 1970): the «Running the test!» line of jmeter.log.

    It is the timer's clock (getTestStartTime). The first sample arrives later: between 0.5 and 2.5 s
    depending on the machine load, and that is why it is no use as the origin.
    """
    stamp = TEST_START.search(Path(log).read_text(encoding="utf-8", errors="replace")).group(1)
    return datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S,%f").timestamp() * 1000


def working_threads_by_window(df, log, windows=4):
    """Threads with some sample in each window: window j goes from j·6 + 2 to j·6 + 4 s since the start of the test.

    The origin is the timer's clock (jmeter_start_ms); the 2 s window is in the middle of each 6 s slot.
    """
    t0 = jmeter_start_ms(log)
    seconds = (df["timeStamp"] - t0) / 1000.0
    return [{thread_number(n) for n in df.loc[(seconds >= j * 6 + 2) & (seconds <= j * 6 + 4), "threadName"]}
            for j in range(windows)]


@needs_jmeter
def test_real_jmeter_curve_is_off_by_default(tmp_path):
    df, log = run_minimal_plan(tmp_path, [1, 0.25, 0, 0.5])
    assert working_threads_by_window(df, log) == [{0, 1, 2, 3}] * 4


@needs_jmeter
def test_real_jmeter_follows_the_curve(tmp_path):
    df, log = run_minimal_plan(tmp_path, [1, 0.25, 0, 0.5], {CURVE_PROPERTY: "1"})
    assert working_threads_by_window(df, log) == [{0, 1, 2, 3}, {0}, set(), {0, 1}]


@needs_jmeter
def test_real_jmeter_border_thread(tmp_path):
    # 0.4 × 4 threads = 1.6: thread 0 always, thread 1 with probability 0.6 (the decimal part), threads 2 and 3 never
    df, _ = run_minimal_plan(tmp_path, [0.4] * 8, {CURVE_PROPERTY: "1"})
    counts = df["threadName"].map(thread_number).value_counts()
    assert counts.get(2, 0) == 0 and counts.get(3, 0) == 0
    assert counts.get(0, 0) > 0
    assert 0 < counts.get(1, 0) < 0.75 * counts[0]


GUARD = "if (durationMs <= 0) {\n    return 0L   // without a duration there is nothing to compress the log into\n}"


def test_the_guard_without_duration_stays_in_the_script():
    """T-R (R3 of the T-1.4 verifier): why the `durationMs <= 0` guard of hourly_curve.groovy is there.

    The timer goes inside the plan and the plan can be launched with a Thread Group without a duration (scheduler
    off, by iterations: edited by hand or in another scenario). There getDuration() is 0: without the guard,
    sliceMs would be 0, elapsed / 0 infinite, and each thread would stop without making any visit. With the guard, the
    curve does not act and the plan makes its iterations. With the main.py plans (scheduler=true) it never gets there:
    JMeter 5.6.3 rejects -Jduration=0 before the Groovy runs («Invalid duration 0»).

    It is not removed or commented out in the Groovy: the script is embedded in the default plan, and any text change
    would change the .jmx of the reference log. This test and test_real_jmeter_without_duration_the_curve_
    does_nothing are its documentation and its safety net.
    """
    script = hourly_curve_script([1.0, 0.5])
    assert GUARD in script
    # It goes before the first division by the duration
    assert script.index(GUARD) < script.index("double sliceMs = durationMs / (double) curve.length")


@needs_jmeter
def test_real_jmeter_without_duration_the_curve_does_nothing(tmp_path):
    """The guard works: a Thread Group by iterations (scheduler off, without a duration), 2 threads x 5
    iterations and the curve on: the 2 threads make their 5 visits. Without the guard (mutation M9 of the
    T-1.4 verifier, `if (false)`), none."""
    plan_text = (MINIMAL_PLAN
                 .replace('<intProp name="LoopController.loops">-1</intProp>',
                          '<intProp name="LoopController.loops">5</intProp>')
                 .replace('<stringProp name="ThreadGroup.num_threads">4</stringProp>',
                          '<stringProp name="ThreadGroup.num_threads">2</stringProp>')
                 .replace('<boolProp name="ThreadGroup.scheduler">true</boolProp>',
                          '<boolProp name="ThreadGroup.scheduler">false</boolProp>')
                 .replace('<stringProp name="ThreadGroup.duration">24</stringProp>',
                          '<stringProp name="ThreadGroup.duration"></stringProp>'))
    assert plan_text.count('"ThreadGroup.scheduler">false<') == 1 and 'loops">5<' in plan_text

    def run(script, folder):
        folder.mkdir()
        plan = folder / "curva.jmx"
        plan.write_text(plan_text.replace("{script}", escape(script)), encoding="utf-8")
        jtl, log = folder / "curva.jtl", folder / "jmeter.log"
        code, output = bench.jmeter.run(plan, jtl, log, {CURVE_PROPERTY: "1"})
        assert code == 0, output
        assert_clean_log(log)
        # Without any sample, JMeter may leave the JTL empty (without a header)
        if not jtl.exists() or not jtl.read_text(encoding="utf-8").strip():
            return {}
        df = bench.jmeter.read_jtl(jtl)
        return {} if df.empty else df["threadName"].map(thread_number).value_counts().to_dict()

    script = hourly_curve_script([1, 0.25, 0, 0.5])
    assert run(script, tmp_path / "guard") == {0: 5, 1: 5}
    # Control: without the guard, the threads stop without visits (the bench sees the difference)
    mutated = script.replace("if (durationMs <= 0) {", "if (false) {")
    assert mutated != script
    assert run(mutated, tmp_path / "mutated") == {}


def free_closed_port():
    """A free port on 127.0.0.1 where nobody listens."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@needs_jmeter
def test_real_jmeter_accepts_the_plan(tmp_path):
    # The main.py --habitual-traffic plan, with the curve on, against a closed port
    line = ('{{"timestamp":"2026-01-01T00:00:0{second}Z","sessionId":"{session}","userId":1,"method":"GET",'
            '"endpoint":"/api/x","path":"/api/x","status":200,"durationMs":5}}')
    rows = [(s, n + i) for n, s in enumerate("abc") for i in range(3)]   # 3 sessions, pauses of 1 s
    log = tmp_path / "log.jsonl"
    log.write_text("\n".join(line.format(session=s, second=t) for s, t in rows) + "\n", encoding="utf-8")
    plan = generate(["--logs", str(log), "--habitual-traffic"], tmp_path / "plan.jmx")
    assert CURVE_TESTNAME in plan.read_text(encoding="utf-8")
    jtl, jlog = tmp_path / "plan.jtl", tmp_path / "jmeter.log"
    properties = {CURVE_PROPERTY: "1", "duration": "10", "vusers": "2", "rampup": "0",
                  "host": "127.0.0.1", "port": str(free_closed_port())}
    code, output = bench.jmeter.run(plan, jtl, jlog, properties)
    assert code == 0, output
    assert_clean_log(jlog)
    assert len(bench.jmeter.read_jtl(jtl)) >= 1
