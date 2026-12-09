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
# Base nova (Addenda 6 de la D-8): la cadena arreglada #4-#7 (nc2-borrado), mesurada dues vegades el 2026-12-04 (amb el T-B8 i la seva addenda 1)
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
        f"el .jmx de main.py {' '.join(INPUTS[name])} ha canviat; "
        f"mesurat amb {MEASURED_WITH}, ara {current_versions()}")
