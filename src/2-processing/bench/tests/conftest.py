"""Fixtures of the bench tests."""
import pytest

from bench.tests.support import INPUTS, generate


@pytest.fixture(scope="session")
def reference_plans(tmp_path_factory):
    """The main.py .jmx with --sin-ia (the team's) for each input, generated only once."""
    folder = tmp_path_factory.mktemp("main")
    return {name: generate(args, folder / f"{name}.jmx") for name, args in INPUTS.items()}


@pytest.fixture(autouse=True)
def without_outer_seed(monkeypatch):
    """Without PYTHONHASHSEED in the test environment: if the bench or support.generate stop fixing the seed
    in the subprocesses, the hashes must fail, even if `PYTHONHASHSEED=0 pytest` has been launched."""
    monkeypatch.delenv("PYTHONHASHSEED", raising=False)
