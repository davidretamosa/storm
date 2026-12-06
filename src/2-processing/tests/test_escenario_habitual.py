"""El escenario «habitual» del laboratorio (3-execution/k8s/escenarios/habitual.properties, D-8 Addenda 5)
enciende la curva horaria del plan.

Con JMeter real contra la bankapp (la de origin/develop, compilada como hace el banco, bench/run.py): el plan de main.py sin flags (la capa de IA por defecto) con el log de
referencia (valle-pico-valle) y `-q habitual.properties` reparte las muestras como el log: el tercio del medio
tiene claramente más que el primero y el último. Control negativo: el mismo plan con `-q humo.properties`
(la curva apagada) no hace esa forma.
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
                                  reason="no está JMeter o Java")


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
    assert text.startswith("# HABITUAL: el tráfico de un día típico con la forma del log (valle-pico-valle).")
    assert "rampup=0" in text.split("vusers=")[0]   # el comentario de por qué no hay rampa va antes de los valores


def jmeter_start_ms(jmeter_log):
    """El momento en que JMeter empieza la prueba («Running the test!» del jmeter.log), en ms."""
    found = re.search(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3}) INFO o\.a\.j\.e\.StandardJMeterEngine: Running the test!",
                      jmeter_log, re.MULTILINE)
    assert found, "el jmeter.log no dice cuándo empieza la prueba"
    return datetime.strptime(found.group(1), "%Y-%m-%d %H:%M:%S,%f").timestamp() * 1000


def run_jmeter(plan, scenario, port, folder):
    """jmeter -n -t plan -q <escenario> -Jduration=60 -Jvusers=7 contra la bankapp; muestras por tercio."""
    jtl, jlog = folder / f"{scenario.stem}.jtl", folder / f"jmeter_{scenario.stem}.log"
    command = [str(bench_jmeter.jmeter_binary()), "-n", "-t", str(plan), "-l", str(jtl), "-j", str(jlog),
               "-q", str(scenario), f"-Jduration={DURATION_S}", f"-Jvusers={VUSERS}",
               "-Jhost=127.0.0.1", f"-Jport={port}"]
    command += [f"-J{key}={value}" for key, value in bench_jmeter.JTL_PROPERTIES.items()]
    started = time.time()
    result = subprocess.run(command, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert time.time() - started >= DURATION_S * 0.9, "la prueba ha acabado antes de la duración"
    text = jlog.read_text(encoding="utf-8", errors="replace")
    assert [line for line in text.splitlines() if " ERROR " in line or "ScriptException" in line] == []
    df = bench_jmeter.read_jtl(jtl)
    assert len(df) > 0
    # Los tercios se cuentan desde el inicio de la prueba, como la curva (no desde la primera muestra, que
    # llega ~0,7 s después: las sesiones que empiezan al principio del pico caerían en el primer tercio)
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
    # samples/demo-bankapp.jar solo sirve para leer los endpoints (no arranca): la bankapp de develop
    directory, _ = extract(folder)
    jar = build(directory)
    # El puerto lo da el sistema (efímero, muy por encima del 8095): nunca el 8080, el 8091 ni el 8095
    port = free_port()
    assert port >= 8093
    with Bankapp(jar, folder / "bankapp.log", port=port) as app:
        yield plan, app.port, folder


@needs_jmeter
def test_habitual_follows_the_valley_peak_valley(plan_and_app):
    plan, port, folder = plan_and_app
    (first, middle, last), _ = run_jmeter(plan, HABITUAL, port, folder)
    # La curva del log de referencia: ~0,33 - ~0,97 - ~0,33 de los hilos (el tercio del medio, ~2,9 veces)
    assert middle >= 1.8 * max(first, last), (first, middle, last)


@needs_jmeter
def test_humo_does_not_follow_the_curve(plan_and_app):
    # Control negativo: el mismo plan con humo (sin curva_horaria) hace una carga plana
    plan, port, folder = plan_and_app
    (first, middle, last), _ = run_jmeter(plan, HUMO, port, folder)
    assert middle < 1.5 * max(first, last), (first, middle, last)
