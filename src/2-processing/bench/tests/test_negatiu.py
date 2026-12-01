"""Prova en negatiu (RUMB § 4.1): sense cap flag, el .jmx de main.py és byte a byte el de la base.

La base és dc84d42 (la punta de la Nerea, origin/feature/processing-nc, que ja porta la reforma de la Maria;
Addenda 3 de la D-8). Els 5 hashos es van mesurar sobre dc84d42, dues vegades en processos separats (van
coincidir), amb PYTHONHASHSEED=0, en un entorn virtual nou amb les versions de MEASURED_WITH (+ scikit-learn
1.9.1), el 2026-12-01. Si un hash canvia, o alguna cosa ha tocat la cadena amb els flags apagats, o l'entorn
no és el mateix: mira MEASURED_WITH.
"""
import importlib.metadata
import platform

import pytest

from bench.tests.support import INPUTS, generate, sha256

# On es van mesurar els hashos
MEASURED_WITH = {"python": "3.15.2", "numpy": "2.5.5", "pandas": "3.1.2", "scipy": "1.18.1", "jinja2": "3.1.6"}

EXPECTED = {
    "logs": "376b158e6eeae148e27faa1b0d41dd75226e915027a30da96193961986cb5804",
    "jar": "b44e2bdd7cf5a89ee138d5798df1f9ed27759d81eaa655c533d650ba173a26a9",
    "logs+jar": "a5125c1a70e45f6ad63a4acceae22ce83f513cf8b433a9a972d588a6c4ab677d",
    "logs+jar+session": "262e60cd34c754c43adf936a2a2a6239fb21be1526d2663139ae4aa01f78d606",
    "bankapp+session": "b832ba53f86cb736f3165c165960b1bb4a10994089627ab8c019075616e7abdf",
}


def current_versions():
    versions = {"python": platform.python_version()}
    for package in ("numpy", "pandas", "scipy", "jinja2"):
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
        f"el .jmx de main.py {' '.join(INPUTS[name])} ha canviat; "
        f"mesurat amb {MEASURED_WITH}, ara {current_versions()}")
