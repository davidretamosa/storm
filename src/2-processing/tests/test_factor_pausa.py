"""The lab's factor_pausa and factor_rapido properties scale the plan's pause (next_request.groovy).

With real JMeter against the echo server: a log of sessions with 1 s pauses between requests, and the gaps
between a request and the next one of the same thread are measured in the .jtl.
"""
import html
import json
import subprocess
import sys
from pathlib import Path

import pytest

from bench import jmeter as bench_jmeter
from bench.bankapp import free_port
from bench.run import _wait_for_port
from bench.tests.support import generate

ROOT = Path(__file__).resolve().parents[1]

# The text the lab's sed (3-execution) looks for: the plan cannot carry it, or the pause would be scaled twice
LAB_TEXT = 'Long.parseLong(vars.get("stormThinkMs") ?: "0")'

PAUSE_MS = 1000   # the log's pause between one request and the next of a session


def _java_works():
    try:
        return subprocess.run(["java", "-version"], capture_output=True).returncode == 0
    except OSError:
        return False


needs_jmeter = pytest.mark.skipif(not bench_jmeter.jmeter_binary().exists() or not _java_works(),
                                  reason="JMeter or Java is not there")


def sessions_log(path, sessions=6, requests=8):
    """Synthetic log: each session makes GET /api/x every PAUSE_MS (the duration, 5 ms)."""
    lines = []
    for s in range(sessions):
        for i in range(requests):
            ms = s * 60_000 + i * PAUSE_MS
            stamp = f"2026-01-01T00:{ms // 60_000:02d}:{ms // 1000 % 60:02d}.{ms % 1000:03d}Z"
            lines.append(json.dumps({"timestamp": stamp, "requestId": f"r{s}-{i}", "sessionId": f"s{s}",
                                     "userId": s, "method": "GET", "endpoint": "/api/x", "path": "/api/x",
                                     "status": 200, "durationMs": 5}))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def gaps_by_thread(jtl):
    """{threadName: [ms between the end of a request and the start of the next one of the same thread]}."""
    df = bench_jmeter.read_jtl(jtl).sort_values("timeStamp")
    gaps = {}
    for thread, rows in df.groupby("threadName"):
        start, elapsed = rows["timeStamp"].tolist(), rows["elapsed"].tolist()
        gaps[thread] = [start[i + 1] - (start[i] + elapsed[i]) for i in range(len(start) - 1)]
    return gaps


def median(values):
    values = sorted(values)
    return values[len(values) // 2]


@pytest.fixture(scope="module")
def plan(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("factor_pausa")
    port = free_port()
    log = sessions_log(tmp / "log.jsonl")
    jmx = generate(["--logs", str(log), "--host", "127.0.0.1", "--port", str(port)], tmp / "plan.jmx")
    return jmx, log, port, tmp


def run_plan(plan, name, properties):
    """JMeter with these properties (2 users, 6 s) against the echo server; returns the gaps per thread."""
    jmx, log, port, tmp = plan
    server = subprocess.Popen([sys.executable, "-m", "bench.echo_server", "--out", str(tmp / f"rebut_{name}.jsonl"),
                               "--port", str(port), "--logs", str(log)],
                              cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        _wait_for_port(port, server)
        jtl, jlog = tmp / f"{name}.jtl", tmp / f"jmeter_{name}.log"
        code, output = bench_jmeter.run(jmx, jtl, jlog, {"duration": 6, "vusers": 2, "rampup": 0, **properties})
        assert code == 0, output
    finally:
        server.terminate()
        server.wait(timeout=10)
    text = jlog.read_text(encoding="utf-8", errors="replace")
    assert [line for line in text.splitlines() if " ERROR " in line or "ScriptException" in line] == []
    gaps = gaps_by_thread(jtl)
    assert len(gaps) == 2, gaps.keys()
    return gaps


def test_plan_has_no_lab_text(plan):
    # As is (what sed sees) and unescaped (what Groovy sees: Jinja writes the " as &#34;)
    text = plan[0].read_text(encoding="utf-8")
    assert text.count(LAB_TEXT) == 0
    assert html.unescape(text).count(LAB_TEXT) == 0
    assert "factor_pausa" in html.unescape(text)


@needs_jmeter
def test_without_properties_pauses_are_the_model_ones(plan):
    for thread, gaps in run_plan(plan, "sin", {}).items():
        assert len(gaps) >= 3, thread
        assert 0.7 * PAUSE_MS <= median(gaps) <= 1.5 * PAUSE_MS, (thread, gaps)


@needs_jmeter
def test_factor_pausa_zero_removes_pauses(plan):
    for thread, gaps in run_plan(plan, "cero", {"factor_pausa": 0}).items():
        assert len(gaps) >= 20, thread          # without pauses, dozens of requests in 6 s
        assert median(gaps) < 100, (thread, gaps[:20])


@needs_jmeter
def test_factor_rapido_only_for_the_first_threads(plan):
    gaps = run_plan(plan, "rapido", {"usuarios_rapidos": 1, "factor_rapido": 0})
    # ctx.getThreadNum() starts at 0: thread «1-1» is 0, the only one below usuarios_rapidos=1
    fast = next(thread for thread in gaps if thread.endswith(" 1-1"))
    slow = next(thread for thread in gaps if thread.endswith(" 1-2"))
    assert len(gaps[fast]) >= 20 and median(gaps[fast]) < 100, gaps[fast][:20]
    assert len(gaps[slow]) >= 3 and 0.7 * PAUSE_MS <= median(gaps[slow]) <= 1.5 * PAUSE_MS, gaps[slow]
