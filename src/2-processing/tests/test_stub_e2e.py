"""La cadena borrado (#4-#7) de punta a punta: el pla «només amb el .jar», JMeter real i el stub amb estat.

Per a cada app de tests/stub_apps.py: es genera el pla amb main.py com fa la Nerea (sense logs; el .jar és
el model fals de tests/stub_endpoints.py), s'engega el stub, i JMeter hi passa 30 s amb 5 usuaris (petclinic, 60 s amb 10: vegeu LOAD). Després
es compten les respostes del log del stub i es comproven els objectius de #4-#7:

- petclinic: 0 × 404 a POST /api/owners/{ownerId}/pets i a POST /api/visits (#6, #7, #4/#5);
- event: 0 × 500 a DELETE /api/events/deleteevent/{event_id} (#5, la FK);
- emp: /api/employees/{id} s'executa (#6, l'empat entre /api/employees i /employees);
- niats: 0 × 404 a POST /api/products (#7, la referència niada al body);
- petclinic-fk (T-B8): els de petclinic, 0 × 500 a DELETE /api/owners/{ownerId} (la FK de l'owner amb pets) i
  0 × 404 a GET /api/owners/{ownerId}/pets/{petId} (el pare és el del fill).

Sobre c486491 (la cadena de l'equip, sense #4-#7) cap d'aquests objectius no es complia (era un xfail
estricte). Amb la cadena borrado integrada i el T-B7b (la referència niada sense id de la sessió agafa un id
disponible o se salta la petició) es compleixen totes quatre: el test ja no porta xfail.

Llança JMeter: dins del torn (eines/torn_jmeter.sh). Ports 8140-8143 (rang del T-STUB).
"""
import json
import subprocess
import sys
from collections import Counter

import pytest

import main
from bench import jmeter as bench_jmeter
from tests.stub_apps import StubServer
from tests.stub_endpoints import endpoints_of

# T-B8: petclinic-fk (la petclinic amb la FK de l'owner), al port 8230 (rang del T-B8)
PORTS = {"petclinic": 8140, "event": 8141, "emp": 8142, "niats": 8143, "petclinic-fk": 8230}
DURATION_S = 30
VUSERS = 5
# T-B7b (decidit per la central): a petclinic una visita només surt si la mateixa sessió fa owner → pet →
# visita (el pare d'un fill només surt de la sessió, #5). Amb 30 s i 5 usuaris de vegades no en surt cap:
# petclinic passa 60 s amb 10 usuaris (com la prova de la Nerea, que és de 2 min i 10 usuaris).
LOAD = {"petclinic": (60, 10), "petclinic-fk": (60, 10)}


class ObjectivesNotMet(AssertionError):
    """Els objectius de #4-#7 no es compleixen (la falla que l'xfail espera)."""


def _java_works():
    try:
        return subprocess.run(["java", "-version"], capture_output=True).returncode == 0
    except OSError:
        return False


needs_jmeter = pytest.mark.skipif(not bench_jmeter.jmeter_binary().exists() or not _java_works(),
                                  reason="no hi ha JMeter o Java")


def generate_plan(app, output, port, monkeypatch):
    """main.py --jar <fals> --output <pla>, amb parse_jar substituït pels endpoints de l'app."""
    monkeypatch.setattr(main, "parse_jar", lambda path: endpoints_of(app))
    monkeypatch.setattr(sys, "argv", ["main.py", "--jar", f"{app}-stub.jar", "--output", str(output),
                                      "--host", "127.0.0.1", "--port", str(port)])
    main.main()
    assert output.exists()


def run_against_stub(app, folder, monkeypatch):
    """Genera el pla, engega el stub i hi passa JMeter. -> Counter{(mètode, endpoint, status): n}."""
    port = PORTS[app]
    plan = folder / f"{app}.jmx"
    generate_plan(app, plan, port, monkeypatch)
    received = folder / f"{app}_rebut.jsonl"
    with StubServer(app, port, received):
        code, output = bench_jmeter.run(
            plan, folder / f"{app}.jtl", folder / f"{app}_jmeter.log",
            properties={"host": "127.0.0.1", "port": port, "vusers": LOAD.get(app, (DURATION_S, VUSERS))[1],
                        "duration": LOAD.get(app, (DURATION_S, VUSERS))[0], "rampup": 1},
        )
    assert code == 0, output
    lines = [json.loads(line) for line in received.read_text(encoding="utf-8").splitlines()]
    assert lines, "el stub no ha rebut cap petició"
    counts = Counter((r["method"], r["endpoint"], r["status"]) for r in lines)
    print(f"\n{app}: {len(lines)} peticions rebudes")
    for (method, endpoint, status), n in sorted(counts.items()):
        print(f"  {n:5}  {status}  {method} {endpoint}")
    return counts


def count(counts, method, endpoint, status=None):
    return sum(n for (m, e, s), n in counts.items() if m == method and e == endpoint and status in (None, s))


def objectives(app, counts):
    """Els objectius que no es compleixen (llista buida: tots es compleixen)."""
    failed = []

    def none_of(method, endpoint, status):
        """Cap resposta `status` i almenys una 2xx: no es compleix sense fer la petició, o fent-la malament."""
        found = count(counts, method, endpoint, status)
        if found:
            failed.append(f"{found} × {status} a {method} {endpoint}")
        if not ok(method, endpoint):
            failed.append(f"cap 2xx a {method} {endpoint}")

    def ok(method, endpoint):
        return sum(n for (m, e, s), n in counts.items() if m == method and e == endpoint and 200 <= s < 300)

    if app in ("petclinic", "petclinic-fk"):
        none_of("POST", "/api/owners/{ownerId}/pets", 404)
        none_of("POST", "/api/visits", 404)
    if app == "petclinic-fk":
        # T-B8: el pare de la ruta és el del fill, i cap owner s'esborra amb pets (la FK)
        none_of("DELETE", "/api/owners/{ownerId}", 500)
        none_of("GET", "/api/owners/{ownerId}/pets/{petId}", 404)
    elif app == "event":
        none_of("DELETE", "/api/events/deleteevent/{event_id}", 500)
    elif app == "emp":
        # S'executa amb un id que existeix (un 404 amb un id inventat no compta)
        if not any(ok(method, "/api/employees/{id}") for method in ("GET", "PUT", "DELETE")):
            failed.append("/api/employees/{id} no s'executa mai amb resposta 2xx")
    elif app == "niats":
        none_of("POST", "/api/products", 404)
    return failed


@needs_jmeter
@pytest.mark.parametrize("app", sorted(PORTS))
def test_borrado_objectives_with_real_jmeter(app, tmp_path, monkeypatch):
    counts = run_against_stub(app, tmp_path, monkeypatch)
    failed = objectives(app, counts)
    if failed:
        raise ObjectivesNotMet(f"{app}: " + "; ".join(failed))


def test_objectives_detect_each_case():
    """La comprovació mateixa, sense JMeter: un recompte bo passa i un de dolent no."""
    good = Counter({("POST", "/api/visits", 201): 3, ("POST", "/api/owners/{ownerId}/pets", 201): 2})
    assert objectives("petclinic", good) == []
    bad = good + Counter({("POST", "/api/visits", 404): 4})
    assert objectives("petclinic", bad) == ["4 × 404 a POST /api/visits"]
    assert objectives("event", Counter({("DELETE", "/api/events/deleteevent/{event_id}", 500): 1})) != []
    assert objectives("event", Counter({("DELETE", "/api/events/deleteevent/{event_id}", 200): 1})) == []
    assert objectives("emp", Counter({("POST", "/api/employees", 201): 9})) == [
        "/api/employees/{id} no s'executa mai amb resposta 2xx"]
    assert objectives("emp", Counter({("PUT", "/api/employees/{id}", 200): 1})) == []
    assert objectives("niats", Counter({("POST", "/api/products", 404): 2})) != []
    assert objectives("niats", Counter({("POST", "/api/products", 201): 2})) == []
    fk = good + Counter({("DELETE", "/api/owners/{ownerId}", 204): 1,
                         ("GET", "/api/owners/{ownerId}/pets/{petId}", 200): 1})
    assert objectives("petclinic-fk", fk) == []
    assert objectives("petclinic-fk", fk + Counter({("DELETE", "/api/owners/{ownerId}", 500): 9})) == [
        "9 × 500 a DELETE /api/owners/{ownerId}"]
    fk += Counter({("GET", "/api/owners/{ownerId}/pets/{petId}", 200): 1})
    assert objectives("petclinic-fk", fk + Counter({("GET", "/api/owners/{ownerId}/pets/{petId}", 404): 3})) == [
        "3 × 404 a GET /api/owners/{ownerId}/pets/{petId}"]
    assert objectives("petclinic-fk", good) == ["cap 2xx a DELETE /api/owners/{ownerId}",
                                                "cap 2xx a GET /api/owners/{ownerId}/pets/{petId}"]


@pytest.mark.parametrize("app, counts", [
    ("petclinic", Counter()),                                           # cap petició
    ("event", Counter()),
    ("niats", Counter()),
    ("emp", Counter()),
    ("petclinic", Counter({("POST", "/api/visits", 400): 22,           # body sense pet: 400, no 404
                           ("POST", "/api/owners/{ownerId}/pets", 201): 1})),
    ("niats", Counter({("POST", "/api/products", 400): 47})),
    ("emp", Counter({("GET", "/api/employees/{id}", 404): 30})),        # un id inventat
    ("event", Counter({("POST", "/api/events/addevent", 201): 5})),     # deleteevent no s'executa
])
def test_objectives_are_not_met_vacuously(app, counts):
    """Sense cap 2xx a la petició vigilada, l'objectiu no es compleix (verificador del T-STUB)."""
    assert objectives(app, counts) != []


@pytest.mark.parametrize("app, request_line, field", [
    ("petclinic", "POST /api/visits", "pet"),
    ("niats", "POST /api/products", "category"),
])
def test_the_nested_reference_reaches_the_body(app, request_line, field):
    """La referència niada és obligatòria (required): sense, payloads.py no l'envia i la petició dona 400."""
    from traffic_model.payloads import build_body_models
    bodies = build_body_models(None, endpoints_of(app), only_2xx=False)
    assert field in bodies[request_line]
