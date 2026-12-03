"""Prova en negatiu (RUMB § 4.1): amb --sin-ia, el .jmx de main.py és byte a byte el de la base.

Des de l'Addenda 5 de la D-8 (2026-12-03), les tres millores de la capa d'IA van enceses per defecte, i la
prova en negatiu es fa amb --sin-ia (que les apaga totes): les 5 entrades de support.INPUTS el porten.

La base és «dc84d42 + el factor_pausa de next_request.groovy» (Addenda 4 de la D-8, 2026-12-03): la punta de
la Nerea (origin/feature/processing-nc, que ja porta la reforma de la Maria; Addenda 3) amb el mateix canvi de
next_request.groovy que porta aquesta branca (diff buit entre els dos fitxers). Els 5 hashos es van mesurar
sobre aquesta base, dues vegades en processos separats (van coincidir), amb PYTHONHASHSEED=0, amb les versions
de MEASURED_WITH, el 2026-12-03; el mateix dia (T-DEF) es van tornar a mesurar dues vegades amb --sin-ia i són
els mateixos. Si un hash canvia, o alguna cosa ha tocat la cadena amb els flags apagats, o l'entorn no és el
mateix: mira MEASURED_WITH.
"""
import importlib.metadata
import platform

import pytest

from bench.tests.support import INPUTS, generate, sha256

# On es van mesurar els hashos (amb --sin-ia a les 5 entrades, Addenda 5 de la D-8)
MEASURED_WITH = {"python": "3.15.2", "numpy": "2.5.5", "pandas": "3.1.2", "scipy": "1.18.1", "jinja2": "3.1.6",
                 "scikit-learn": "1.9.1"}

EXPECTED = {
    "logs": "273a0dfc8f5490a2e73f18eed27393a47a3edacf18b7199354808e6d0dc0b5bf",
    "jar": "29eb1d1986d0a965debde23742f61d5064172f0e2b3f57fb94d45a3f4b2e5100",
    "logs+jar": "7412c1e00efbd2b85e5375bea54f833e70e9a19f577a32b3bcf2ef53db9b4889",
    "logs+jar+session": "9a8b44bb1e457753b80d52a74aba5d6c80d6f6f8d9ec7d5cc1e99176e89e8da7",
    "bankapp+session": "a43edf3536b858d415d741c0a2ef67cd4bafc2276e41a5b3b226cd7b18889b2d",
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
        f"el .jmx de main.py {' '.join(INPUTS[name])} ha canviat; "
        f"mesurat amb {MEASURED_WITH}, ara {current_versions()}")
