"""Las propiedades factor_pausa y factor_rapido del laboratorio escalan la pausa del plan (next_request.groovy).

Con JMeter real contra el servidor eco: un log de sesiones con pausas de 1 s entre peticiones, y se miden
en el .jtl los huecos entre una petición y la siguiente del mismo hilo.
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

# El texto que busca el sed del laboratorio (3-execution): el plan no puede llevarlo, o la pausa se escalaría dos veces
LAB_TEXT = 'Long.parseLong(vars.get("stormThinkMs") ?: "0")'

PAUSE_MS = 1000   # la pausa del log entre petición y petición de una sesión


def _java_works():
    try:
        return subprocess.run(["java", "-version"], capture_output=True).returncode == 0
    except OSError:
        return False


needs_jmeter = pytest.mark.skipif(not bench_jmeter.jmeter_binary().exists() or not _java_works(),
                                  reason="no está JMeter o Java")


def sessions_log(path, sessions=6, requests=8):
    """Log sintético: cada sesión hace GET /api/x cada PAUSE_MS (la duración, 5 ms)."""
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
    """{threadName: [ms entre el final de una petición y el inicio de la siguiente del mismo hilo]}."""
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
    """JMeter con estas propiedades (2 usuarios, 6 s) contra el servidor eco; devuelve los huecos por hilo."""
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
    # Tal cual (lo que ve el sed) y desescapado (lo que ve Groovy: Jinja escribe las " como &#34;)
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
        assert len(gaps) >= 20, thread          # sin pausas, decenas de peticiones en 6 s
        assert median(gaps) < 100, (thread, gaps[:20])


@needs_jmeter
def test_factor_rapido_only_for_the_first_threads(plan):
    gaps = run_plan(plan, "rapido", {"usuarios_rapidos": 1, "factor_rapido": 0})
    # ctx.getThreadNum() empieza en 0: el hilo «1-1» es el 0, el único por debajo de usuarios_rapidos=1
    fast = next(thread for thread in gaps if thread.endswith(" 1-1"))
    slow = next(thread for thread in gaps if thread.endswith(" 1-2"))
    assert len(gaps[fast]) >= 20 and median(gaps[fast]) < 100, gaps[fast][:20]
    assert len(gaps[slow]) >= 3 and 0.7 * PAUSE_MS <= median(gaps[slow]) <= 1.5 * PAUSE_MS, gaps[slow]
