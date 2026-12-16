"""The AI layer, on by default (D-8, Addenda 5): main.py without flags = the three explicit improvements
(without --logs, without the bodies); --sin-ia = the team's plan; --no-<improvement> removes only that improvement; an
explicit improvement wins over --sin-ia. The fourth, --inferir-sesiones (IA-07), is off by default (D-8, Addenda 6):
the summary line says so; the rest is tested by tests/test_sesiones.py.
"""
import os
import subprocess
import sys

import pytest

from bench.tests.support import INPUTS, JAR, ROOT, generate, sha256
from bench.tests.test_negatiu import EXPECTED

ALL_ON = ["--habitual-traffic", "--visit-groups", "--realistic-bodies"]
IMPROVEMENTS = {"habitual-traffic", "visit-groups", "realistic-bodies"}


def without_flags(name):
    """The input of the negative test without the --sin-ia of support.INPUTS: main.py with its default values."""
    return [arg for arg in INPUTS[name] if arg != "--sin-ia"]


def has_logs(name):
    return "--logs" in INPUTS[name]


def on_by_default(name):
    """The improvements that turn on without flags: the three, except the bodies without --logs."""
    return IMPROVEMENTS if has_logs(name) else IMPROVEMENTS - {"realistic-bodies"}


def explicit(improvements):
    return [f"--{name}" for name in sorted(improvements)]


def run_main(args, output):
    """The standard output of `python main.py <args> --output <output>` (PYTHONHASHSEED=0)."""
    env = {**os.environ, "PYTHONHASHSEED": "0"}
    result = subprocess.run([sys.executable, "main.py", *args, "--output", str(output)],
                            cwd=ROOT, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()


def test_inputs_carry_sin_ia():
    # The negative test compares --sin-ia (Addenda 5): each of the 5 inputs carries it
    assert all(args.count("--sin-ia") == 1 for args in INPUTS.values())


# (a) Without flags = the explicit improvements (with the .jar alone, without the bodies)
@pytest.mark.parametrize("name", sorted(INPUTS))
def test_default_is_the_explicit_improvements(tmp_path, name):
    default = generate(without_flags(name), tmp_path / "default" / "plan.jmx")
    expected = explicit(on_by_default(name))
    if has_logs(name):
        assert expected == sorted(ALL_ON)
    else:
        # Without --logs, the bodies explicitly off: if the default turned them on, the hash would change
        assert expected == ["--habitual-traffic", "--visit-groups"]
        expected = expected + ["--no-realistic-bodies"]
    explicit_plan = generate(without_flags(name) + expected, tmp_path / "explicit" / "plan.jmx")
    assert sha256(default) == sha256(explicit_plan)
    # And it is not the team's plan: some improvement changes something (with the .jar alone, none has data)
    team = generate(INPUTS[name], tmp_path / "team" / "plan.jmx")
    if has_logs(name):
        assert sha256(default) != sha256(team)


def test_jar_alone_has_no_bodies_by_default(tmp_path):
    """The .jar alone, without flags: the team's plan (the hash of EXPECTED["jar"]), and not that of --realistic-bodies,
    which does change the plan (the PreProcessor appears in neither of them: what tells them apart is the hash)."""
    default = generate(["--jar", JAR], tmp_path / "default" / "plan.jmx")
    bodies = generate(["--jar", JAR, "--realistic-bodies"], tmp_path / "bodies" / "plan.jmx")
    assert sha256(default) == EXPECTED["jar"]
    assert sha256(bodies) != EXPECTED["jar"]


# With the reference log and its sessions several visit groups come out (with the 5 inputs of the negative
# test, not: their plan with --visit-groups is the chain's). Here it can be seen whether the groups turn on.
REFERENCE = ["--logs", "bench/data/bankapp_vall_pic_3h.jsonl", "--jar", JAR, "--session", "--session-users", "1,2,3"]
PICKER = 'testname="Pick visit group"'


def test_reference_log_groups_on_by_default(tmp_path):
    lines = run_main(REFERENCE, tmp_path / "default" / "plan.jmx")
    groups = [line for line in lines if line.startswith("Visit groups: ")]
    assert len(groups) == 1 and not groups[0].startswith("Visit groups: 1 ")
    default = tmp_path / "default" / "plan.jmx"
    assert default.read_text(encoding="utf-8").count(PICKER) == 1
    explicit_plan = generate(REFERENCE + ALL_ON, tmp_path / "explicit" / "plan.jmx")
    assert sha256(default) == sha256(explicit_plan)
    # --no-visit-groups removes it: without the picker, the plan of the other two
    no_groups = generate(REFERENCE + ["--no-visit-groups"], tmp_path / "no" / "plan.jmx")
    assert PICKER not in no_groups.read_text(encoding="utf-8")
    others = generate(REFERENCE + ["--sin-ia", "--habitual-traffic", "--realistic-bodies"], tmp_path / "o" / "plan.jmx")
    assert sha256(no_groups) == sha256(others)


def test_reference_log_explicit_groups_win_over_sin_ia(tmp_path):
    mixed = generate(REFERENCE + ["--sin-ia", "--visit-groups"], tmp_path / "a" / "plan.jmx")
    only = generate(REFERENCE + ["--visit-groups", "--no-habitual-traffic", "--no-realistic-bodies"],
                    tmp_path / "b" / "plan.jmx")
    assert mixed.read_text(encoding="utf-8").count(PICKER) == 1
    assert sha256(mixed) == sha256(only)
    assert sha256(mixed) != sha256(generate(REFERENCE + ["--sin-ia"], tmp_path / "c" / "plan.jmx"))


# (b) An explicit improvement wins over --sin-ia
@pytest.mark.parametrize("name", sorted(INPUTS))
def test_explicit_improvement_wins_over_sin_ia(tmp_path, name):
    mixed = generate(without_flags(name) + ["--sin-ia", "--visit-groups"], tmp_path / "a" / "plan.jmx")
    only = generate(without_flags(name) + ["--visit-groups", "--no-habitual-traffic", "--no-realistic-bodies"],
                    tmp_path / "b" / "plan.jmx")
    assert sha256(mixed) == sha256(only)


# (c) --no-<improvement> removes only that improvement: the plan of the others that are on by default, explicit
# (with --sin-ia, so that the removed one does not turn on by default)
@pytest.mark.parametrize("improvement", sorted(IMPROVEMENTS))
@pytest.mark.parametrize("name", sorted(INPUTS))
def test_no_flag_removes_only_that_improvement(tmp_path, name, improvement):
    removed = generate(without_flags(name) + [f"--no-{improvement}"], tmp_path / "no" / "plan.jmx")
    others = explicit(on_by_default(name) - {improvement})
    kept = generate(without_flags(name) + ["--sin-ia"] + others, tmp_path / "others" / "plan.jmx")
    assert sha256(removed) == sha256(kept)


# (d) The .jmx.ai.json: without flags it is written; with --sin-ia, it is not
@pytest.mark.parametrize("name", sorted(INPUTS))
def test_side_file_by_default_and_not_with_sin_ia(tmp_path, name):
    on = tmp_path / "on"
    generate(without_flags(name), on / "plan.jmx")
    assert sorted(path.name for path in on.iterdir()) == ["plan.jmx", "plan.jmx.ai.json"]
    off = tmp_path / "off"
    generate(INPUTS[name], off / "plan.jmx")
    assert [path.name for path in off.iterdir()] == ["plan.jmx"]


# (e) The «AI layer: …» line of the summary
@pytest.mark.parametrize("args, expected", [
    (without_flags("logs+jar+session"), "AI layer: groups yes, bodies yes, habitual yes, sessions no"),
    (INPUTS["logs+jar+session"], "AI layer: groups no, bodies no, habitual no, sessions no"),
    (without_flags("jar"), "AI layer: groups yes, bodies no, habitual yes, sessions no"),
    (without_flags("jar") + ["--realistic-bodies"], "AI layer: groups yes, bodies yes, habitual yes, sessions no"),
    (without_flags("logs") + ["--no-visit-groups"], "AI layer: groups no, bodies yes, habitual yes, sessions no"),
    (without_flags("logs") + ["--inferir-sesiones"], "AI layer: groups yes, bodies yes, habitual yes, sessions yes"),
    (INPUTS["logs"] + ["--inferir-sesiones"], "AI layer: groups no, bodies no, habitual no, sessions yes"),
], ids=["sin-flags", "sin-ia", "jar-solo", "jar-bodies-explicitos", "no-visit-groups", "inferir-sesiones",
        "sin-ia-inferir-sesiones"])
def test_summary_line(tmp_path, args, expected):
    lines = run_main(args, tmp_path / "plan.jmx")
    assert [line for line in lines if line.startswith("AI layer: ")] == [expected]


def test_resolve_ai_flags_rules():
    """The three rules, in order, on the argparse object (without generating plans)."""
    from argparse import Namespace

    from main import resolve_ai_flags

    def resolved(logs="x.log", sin_ia=False, **given):
        opts = Namespace(logs=logs, sin_ia=sin_ia, habitual_traffic=None, visit_groups=None,
                         realistic_bodies=None, **{})
        for key, value in given.items():
            setattr(opts, key, value)
        resolve_ai_flags(opts)
        return opts.habitual_traffic, opts.visit_groups, opts.realistic_bodies

    assert resolved() == (True, True, True)
    assert resolved(logs=None) == (True, True, False)
    assert resolved(logs=None, realistic_bodies=True) == (True, True, True)
    assert resolved(sin_ia=True) == (False, False, False)
    assert resolved(sin_ia=True, visit_groups=True) == (False, True, False)
    assert resolved(visit_groups=False) == (True, False, True)
    assert resolved(sin_ia=True, habitual_traffic=False) == (False, False, False)
