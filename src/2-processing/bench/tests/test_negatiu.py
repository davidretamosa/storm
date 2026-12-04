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

# On es van mesurar els hashos (amb --sin-ia a les 5 entrades, Addenda 5 de la D-8).
# Base nova (Addenda 6 de la D-8): la cadena arreglada #4-#7 (nc2-borrado), mesurada dues vegades el 2026-12-04
MEASURED_WITH = {"python": "3.15.2", "numpy": "2.5.5", "pandas": "3.1.2", "scipy": "1.18.1", "jinja2": "3.1.6",
                 "scikit-learn": "1.9.1"}

EXPECTED = {
    "logs": "f77dd21f449712de63cfbbb2b8f99601c0da1b14d441faba86b1b3dc4701a456",
    "jar": "508d8fa967de1629fb152bfd0c86306d4ec1b49e6e875e02104ce96db46edf5b",
    "logs+jar": "f72f2a4d80e062011c62e52aefd21d3f1d1c50de4b654443fccbae9650e34a78",
    "logs+jar+session": "56a3c178138008bab3974cab39500af87e0c9d13fd4b91ea24663eea8f48d154",
    "bankapp+session": "d9b16028db23d4621422174ff88ac267a58e0d52d3602dcf3b7c037e5e7b57f6",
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
