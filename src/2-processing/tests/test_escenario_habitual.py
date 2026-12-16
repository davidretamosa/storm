"""The lab's «habitual» scenario (3-execution/k8s/escenarios/habitual.properties, D-8 Addenda 5)
turns on the plan's hourly curve.

With real JMeter against the bankapp (the one in origin/develop, built as the bench does, bench/run.py): the main.py plan without flags (the default AI layer) with the
reference log (valley-peak-valley) and `-q habitual.properties` spreads the samples like the log: the middle third
clearly has more than the first and the last. Negative control: the same plan with `-q humo.properties`
(the curve off) does not make that shape.
"""
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path

import pytest

from bench import jmeter as bench_jmeter
from bench.bankapp import Bankapp, build, extract, free_port
from bench.tests.support import generate

ROOT = Path(__file__).resolve().parents[1]                     # src/2-processing
SCENARIOS = ROOT.parent / "3-execution" / "k8s" / "escenarios"
HABITUAL = SCENARIOS / "habitual.properties"
HUMO = SCENARIOS / "humo.properties"
REFERENCE = "bench/data/bankapp_vall_pic_3h.jsonl"
DURATION_S = 60
VUSERS = 7


def _java_works():
    try:
        return subprocess.run(["java", "-version"], capture_output=True).returncode == 0
    except OSError:
        return False


needs_jmeter = pytest.mark.skipif(not bench_jmeter.jmeter_binary().exists() or not _java_works(),
                                  reason="JMeter or Java is not there")


def properties(path):
    pairs = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            pairs[key.strip()] = value.strip()
    return pairs


def test_scenario_file():
    pairs = properties(HABITUAL)
    assert pairs == {"vusers": "20", "rampup": "0", "duration": "900", "loops": "-1", "curva_horaria": "1"}
    text = HABITUAL.read_text(encoding="utf-8")
    assert text.startswith("# HABITUAL (usual): a typical day's traffic with the shape of the log (valley-peak-valley).")
    assert "rampup=0" in text.split("vusers=")[0]   # the comment on why there is no ramp goes before the values


def jmeter_start_ms(jmeter_log):
    """The moment JMeter starts the test («Running the test!» in jmeter.log), in ms."""
    found = re.search(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3}) INFO o\.a\.j\.e\.StandardJMeterEngine: Running the test!",
                      jmeter_log, re.MULTILINE)
    assert found, "jmeter.log does not say when the test starts"
    return datetime.strptime(found.group(1), "%Y-%m-%d %H:%M:%S,%f").timestamp() * 1000


def run_jmeter(plan, scenario, port, folder):
    """jmeter -n -t plan -q <scenario> -Jduration=60 -Jvusers=7 against the bankapp; samples per third."""
    jtl, jlog = folder / f"{scenario.stem}.jtl", folder / f"jmeter_{scenario.stem}.log"
    command = [str(bench_jmeter.jmeter_binary()), "-n", "-t", str(plan), "-l", str(jtl), "-j", str(jlog),
               "-q", str(scenario), f"-Jduration={DURATION_S}", f"-Jvusers={VUSERS}",
               "-Jhost=127.0.0.1", f"-Jport={port}"]
    command += [f"-J{key}={value}" for key, value in bench_jmeter.JTL_PROPERTIES.items()]
    started = time.time()
    result = subprocess.run(command, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert time.time() - started >= DURATION_S * 0.9, "the test has ended before the duration"
    text = jlog.read_text(encoding="utf-8", errors="replace")
    assert [line for line in text.splitlines() if " ERROR " in line or "ScriptException" in line] == []
    df = bench_jmeter.read_jtl(jtl)
    assert len(df) > 0
    # The thirds are counted from the start of the test, like the curve (not from the first sample, which
    # arrives ~0.7 s later: the sessions that start at the beginning of the peak would fall in the first third)
    start = jmeter_start_ms(text)
    assert 0 <= df["timeStamp"].min() - start < 5000
    third = DURATION_S * 1000 / 3
    counts = [0, 0, 0]
    for stamp in df["timeStamp"]:
        counts[min(2, int((stamp - start) // third))] += 1
    return counts, text


@pytest.fixture(scope="module")
def plan_and_app(tmp_path_factory):
    folder = tmp_path_factory.mktemp("escenario_habitual")
    plan = generate(["--logs", REFERENCE, "--session"], folder / "plan.jmx")
    # samples/demo-bankapp.jar only serves to read the endpoints (it does not start): the develop bankapp
    directory, _ = extract(folder)
    jar = build(directory)
    # The port is given by the system (ephemeral, well above 8095): never 8080, 8091 or 8095
    port = free_port()
    assert port >= 8093
    with Bankapp(jar, folder / "bankapp.log", port=port) as app:
        yield plan, app.port, folder


@needs_jmeter
def test_habitual_follows_the_valley_peak_valley(plan_and_app):
    plan, port, folder = plan_and_app
    (first, middle, last), _ = run_jmeter(plan, HABITUAL, port, folder)
    # The curve of the reference log: ~0.33 - ~0.97 - ~0.33 of the threads (the middle third, ~2.9 times)
    assert middle >= 1.8 * max(first, last), (first, middle, last)


@needs_jmeter
def test_humo_does_not_follow_the_curve(plan_and_app):
    # Negative control: the same plan with humo (without curva_horaria) makes a flat load
    plan, port, folder = plan_and_app
    (first, middle, last), _ = run_jmeter(plan, HUMO, port, folder)
    assert middle < 1.5 * max(first, last), (first, middle, last)
