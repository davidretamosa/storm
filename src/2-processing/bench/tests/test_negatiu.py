"""Negative test (RUMB § 4.1): with --sin-ia, the main.py .jmx is byte for byte that of the base.

Since Addenda 5 of D-8 (2026-12-03), the three improvements of the AI layer are on by default, and the
negative test is done with --sin-ia (which turns them all off): the 5 inputs of support.INPUTS carry it.

The base is «dc84d42 + the factor_pausa of next_request.groovy» (Addenda 4 of D-8, 2026-12-03): the tip of
Nerea's branch (origin/feature/processing-nc, which already carries Maria's rework; Addenda 3) with the same change to
next_request.groovy this branch carries (empty diff between the two files). The 5 hashes were measured
on this base, twice in separate processes (they matched), with PYTHONHASHSEED=0, with the versions
of MEASURED_WITH, on 2026-12-03; the same day (T-DEF) they were measured again twice with --sin-ia and they are
the same. If a hash changes, either something has touched the chain with the flags off, or the environment is not the
same: look at MEASURED_WITH.
"""
import importlib.metadata
import platform

import pytest

from bench.tests.support import INPUTS, generate, sha256

# Where the hashes were measured (with --sin-ia on the 5 inputs, Addenda 5 of D-8).
# New base (Addenda 6 of D-8): the fixed #4-#7 chain (nc2-borrado), measured twice on 2026-12-04 (with T-B8 and its addenda 1)
MEASURED_WITH = {"python": "3.15.2", "numpy": "2.5.5", "pandas": "3.1.2", "scipy": "1.18.1", "jinja2": "3.1.6",
                 "scikit-learn": "1.9.1"}

EXPECTED = {
    "logs": "783c3393aba6a20824fec4d58ced8a9c22fc4aa3eea80475bb595d28f16aeee7",
    "jar": "1815cb7f0ef3d3ca0ea3c36f665f2913385dd715d9f740f625156ad33c8f8a5e",
    "logs+jar": "f6c3d0c7c55b34896b16daf4c4a7f9321daed65e0148a218a56a4780dc64a1cc",
    "logs+jar+session": "0575b7adcedcee3d2bc39457b7d39027949bd48a837166813d73bc5916dbd51b",
    "bankapp+session": "66606b3b7dc1a122f90a0039fae05033fa95926a05acc4de57f2a0c6da6a9a57",
}


def current_versions():
    versions = {"python": platform.python_version()}
    for package in ("numpy", "pandas", "scipy", "jinja2", "scikit-learn"):
        try:
            versions[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            versions[package] = None
    return versions


def test_the_five_inputs_are_the_ones_measured():
    assert set(INPUTS) == set(EXPECTED)


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_plan_without_flags_is_byte_identical(name, tmp_path):
    plan = generate(INPUTS[name], tmp_path / f"{name}.jmx")
    assert sha256(plan) == EXPECTED[name], (
        f"the main.py {' '.join(INPUTS[name])} .jmx has changed; "
        f"measured with {MEASURED_WITH}, now {current_versions()}")
