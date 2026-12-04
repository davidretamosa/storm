"""La capa de IA, encendida por defecto (D-8, Addendas 5 y 6): main.py sin flags = las mejoras explícitas
(sin --logs, sin los bodies); --sin-ia = el plan del equipo; --no-<mejora> quita solo esa mejora; una mejora
explícita manda sobre --sin-ia.
"""
import os
import subprocess
import sys

import pytest

from bench.tests.support import INPUTS, JAR, ROOT, generate, sha256
from bench.tests.test_negatiu import EXPECTED

ALL_ON = ["--habitual-traffic", "--visit-groups", "--realistic-bodies", "--inferir-sesiones"]
IMPROVEMENTS = {"habitual-traffic", "visit-groups", "realistic-bodies", "inferir-sesiones"}


def without_flags(name):
    """La entrada de la prueba en negativo sin el --sin-ia de support.INPUTS: main.py con sus valores por defecto."""
    return [arg for arg in INPUTS[name] if arg != "--sin-ia"]


def has_logs(name):
    return "--logs" in INPUTS[name]


def on_by_default(name):
    """Las mejoras que se encienden sin flags: todas, salvo los bodies sin --logs."""
    return IMPROVEMENTS if has_logs(name) else IMPROVEMENTS - {"realistic-bodies"}


def explicit(improvements):
    return [f"--{name}" for name in sorted(improvements)]


def run_main(args, output):
    """La salida estándar de `python main.py <args> --output <output>` (PYTHONHASHSEED=0)."""
    env = {**os.environ, "PYTHONHASHSEED": "0"}
    result = subprocess.run([sys.executable, "main.py", *args, "--output", str(output)],
                            cwd=ROOT, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()


def test_inputs_carry_sin_ia():
    # La prueba en negativo compara --sin-ia (Addenda 5): cada una de las 5 entradas lo lleva
    assert all(args.count("--sin-ia") == 1 for args in INPUTS.values())


# (a) Sin flags = las mejoras explícitas (con el .jar solo, sin los bodies)
@pytest.mark.parametrize("name", sorted(INPUTS))
def test_default_is_the_explicit_improvements(tmp_path, name):
    default = generate(without_flags(name), tmp_path / "default" / "plan.jmx")
    expected = explicit(on_by_default(name))
    if has_logs(name):
        assert expected == sorted(ALL_ON)
    else:
        # Sin --logs, los bodies apagados explícitamente: si el defecto los encendiera, el hash cambiaría
        assert expected == ["--habitual-traffic", "--inferir-sesiones", "--visit-groups"]
        expected = expected + ["--no-realistic-bodies"]
    explicit_plan = generate(without_flags(name) + expected, tmp_path / "explicit" / "plan.jmx")
    assert sha256(default) == sha256(explicit_plan)
    # Y no es el plan del equipo: alguna mejora cambia algo (con el .jar solo, ninguna tiene datos)
    team = generate(INPUTS[name], tmp_path / "team" / "plan.jmx")
    if has_logs(name):
        assert sha256(default) != sha256(team)


def test_jar_alone_has_no_bodies_by_default(tmp_path):
    """El .jar solo, sin flags: el plan del equipo (el hash de EXPECTED["jar"]), y no el de --realistic-bodies,
    que sí cambia el plan (el PreProcessor no sale en ninguno de los dos: lo que distingue es el hash)."""
    default = generate(["--jar", JAR], tmp_path / "default" / "plan.jmx")
    bodies = generate(["--jar", JAR, "--realistic-bodies"], tmp_path / "bodies" / "plan.jmx")
    assert sha256(default) == EXPECTED["jar"]
    assert sha256(bodies) != EXPECTED["jar"]


# Con el log de referencia y sus sesiones salen varios grupos de visita (con las 5 entradas de la prueba en
# negativo, no: su plan con --visit-groups es el de la cadena). Aquí sí se ve si los grupos se encienden.
REFERENCE = ["--logs", "bench/data/bankapp_vall_pic_3h.jsonl", "--jar", JAR, "--session", "--session-users", "1,2,3"]
PICKER = 'testname="Elegir grupo de visita"'


def test_reference_log_groups_on_by_default(tmp_path):
    lines = run_main(REFERENCE, tmp_path / "default" / "plan.jmx")
    groups = [line for line in lines if line.startswith("Grupos de visita: ")]
    assert len(groups) == 1 and not groups[0].startswith("Grupos de visita: 1 ")
    default = tmp_path / "default" / "plan.jmx"
    assert default.read_text(encoding="utf-8").count(PICKER) == 1
    explicit_plan = generate(REFERENCE + ALL_ON, tmp_path / "explicit" / "plan.jmx")
    assert sha256(default) == sha256(explicit_plan)
    # --no-visit-groups lo quita: sin el selector, el plan de las otras dos
    no_groups = generate(REFERENCE + ["--no-visit-groups"], tmp_path / "no" / "plan.jmx")
    assert PICKER not in no_groups.read_text(encoding="utf-8")
    others = generate(REFERENCE + ["--sin-ia", "--habitual-traffic", "--realistic-bodies", "--inferir-sesiones"],
                      tmp_path / "o" / "plan.jmx")
    assert sha256(no_groups) == sha256(others)


def test_reference_log_explicit_groups_win_over_sin_ia(tmp_path):
    mixed = generate(REFERENCE + ["--sin-ia", "--visit-groups"], tmp_path / "a" / "plan.jmx")
    only = generate(REFERENCE + ["--visit-groups", "--no-habitual-traffic", "--no-realistic-bodies",
                                 "--no-inferir-sesiones"],
                    tmp_path / "b" / "plan.jmx")
    assert mixed.read_text(encoding="utf-8").count(PICKER) == 1
    assert sha256(mixed) == sha256(only)
    assert sha256(mixed) != sha256(generate(REFERENCE + ["--sin-ia"], tmp_path / "c" / "plan.jmx"))


# (b) Una mejora explícita manda sobre --sin-ia
@pytest.mark.parametrize("name", sorted(INPUTS))
def test_explicit_improvement_wins_over_sin_ia(tmp_path, name):
    mixed = generate(without_flags(name) + ["--sin-ia", "--visit-groups"], tmp_path / "a" / "plan.jmx")
    only = generate(without_flags(name) + ["--visit-groups", "--no-habitual-traffic", "--no-realistic-bodies",
                                           "--no-inferir-sesiones"],
                    tmp_path / "b" / "plan.jmx")
    assert sha256(mixed) == sha256(only)


# (c) --no-<mejora> quita solo esa mejora: el plan de las otras que van encendidas por defecto, explícitas
# (con --sin-ia, para que la quitada no se encienda por defecto)
@pytest.mark.parametrize("improvement", sorted(IMPROVEMENTS))
@pytest.mark.parametrize("name", sorted(INPUTS))
def test_no_flag_removes_only_that_improvement(tmp_path, name, improvement):
    removed = generate(without_flags(name) + [f"--no-{improvement}"], tmp_path / "no" / "plan.jmx")
    others = explicit(on_by_default(name) - {improvement})
    kept = generate(without_flags(name) + ["--sin-ia"] + others, tmp_path / "others" / "plan.jmx")
    assert sha256(removed) == sha256(kept)


# (d) El .jmx.ai.json: sin flags se escribe; con --sin-ia, no
@pytest.mark.parametrize("name", sorted(INPUTS))
def test_side_file_by_default_and_not_with_sin_ia(tmp_path, name):
    on = tmp_path / "on"
    generate(without_flags(name), on / "plan.jmx")
    assert sorted(path.name for path in on.iterdir()) == ["plan.jmx", "plan.jmx.ai.json"]
    off = tmp_path / "off"
    generate(INPUTS[name], off / "plan.jmx")
    assert [path.name for path in off.iterdir()] == ["plan.jmx"]


# (e) La línea «Capa de IA: …» del resumen
@pytest.mark.parametrize("args, expected", [
    (without_flags("logs+jar+session"), "Capa de IA: grupos sí, bodies sí, habitual sí, sesiones sí"),
    (INPUTS["logs+jar+session"], "Capa de IA: grupos no, bodies no, habitual no, sesiones no"),
    (without_flags("jar"), "Capa de IA: grupos sí, bodies no, habitual sí, sesiones sí"),
    (without_flags("jar") + ["--realistic-bodies"], "Capa de IA: grupos sí, bodies sí, habitual sí, sesiones sí"),
    (without_flags("logs") + ["--no-visit-groups"], "Capa de IA: grupos no, bodies sí, habitual sí, sesiones sí"),
    (without_flags("logs") + ["--no-inferir-sesiones"], "Capa de IA: grupos sí, bodies sí, habitual sí, sesiones no"),
], ids=["sin-flags", "sin-ia", "jar-solo", "jar-bodies-explicitos", "no-visit-groups", "no-inferir-sesiones"])
def test_summary_line(tmp_path, args, expected):
    lines = run_main(args, tmp_path / "plan.jmx")
    assert [line for line in lines if line.startswith("Capa de IA: ")] == [expected]


def test_resolve_ai_flags_rules():
    """Las tres reglas, en orden, sobre el objeto de argparse (sin generar planes)."""
    from argparse import Namespace

    from main import resolve_ai_flags

    def resolved(logs="x.log", sin_ia=False, **given):
        opts = Namespace(logs=logs, sin_ia=sin_ia, habitual_traffic=None, visit_groups=None,
                         realistic_bodies=None, inferir_sesiones=None)
        for key, value in given.items():
            setattr(opts, key, value)
        resolve_ai_flags(opts)
        return opts.habitual_traffic, opts.visit_groups, opts.realistic_bodies, opts.inferir_sesiones

    assert resolved() == (True, True, True, True)
    assert resolved(logs=None) == (True, True, False, True)
    assert resolved(logs=None, realistic_bodies=True) == (True, True, True, True)
    assert resolved(sin_ia=True) == (False, False, False, False)
    assert resolved(sin_ia=True, visit_groups=True) == (False, True, False, False)
    assert resolved(visit_groups=False) == (True, False, True, True)
    assert resolved(sin_ia=True, habitual_traffic=False) == (False, False, False, False)
    assert resolved(sin_ia=True, inferir_sesiones=True) == (False, False, False, True)
    assert resolved(inferir_sesiones=False) == (True, True, True, False)
