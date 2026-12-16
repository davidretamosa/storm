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
# Re-measured twice on 2026-12-16, after translating the code to English: the hashes of 2026-12-04 were already
# stale before that change, and the new plans are identical to those of the original develop except for the
# testnames, the Groovy comments and the log messages (same lines, same models).
MEASURED_WITH = {"python": "3.14.7", "numpy": "2.5.5", "pandas": "3.1.2", "scipy": "1.18.1", "jinja2": "3.1.6",
                 "scikit-learn": "1.10.0"}

EXPECTED = {
    "logs": "7372914486b6767a754925a8f28a0f2eebe62282159a08250cde4de3f70eb8c8",
    "jar": "4ca19ccc4d9ee54d5469e9e116d410c12fab5b0286a8594f9a5434ddbdf32add",
    "logs+jar": "2394d31a768a2919820bd6c8a834a3ef658935f701983b0ccb2c5dd8870d6fc7",
    "logs+jar+session": "0c1240628d86adaf0d5da13adbee56b4e8689af2ca71f6b0e7e64413282327cc",
    "bankapp+session": "140850c2fea5470935f93f7b19fcd57065d4fe3a838bc05530a5be1bdbb0508e",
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
