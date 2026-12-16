"""The deletion chain (#4-#7) end to end: the plan «with the .jar alone», real JMeter and the stub with state.

For each app of tests/stub_apps.py: the plan is generated with main.py as Nerea does (without logs; the .jar is
the fake model of tests/stub_endpoints.py), the stub is started, and JMeter runs on it for 30 s with 5 users (petclinic, 60 s with 10: see LOAD). Then
the responses of the stub log are counted and the objectives of #4-#7 are checked:

- petclinic: 0 × 404 on POST /api/owners/{ownerId}/pets and on POST /api/visits (#6, #7, #4/#5);
- event: 0 × 500 on DELETE /api/events/deleteevent/{event_id} (#5, the FK);
- emp: /api/employees/{id} is run (#6, the tie between /api/employees and /employees);
- niats: 0 × 404 on POST /api/products (#7, the nested reference in the body);
- petclinic-fk (T-B8): those of petclinic, 0 × 500 on DELETE /api/owners/{ownerId} (the FK of the owner with pets) and
  0 × 404 on GET /api/owners/{ownerId}/pets/{petId} (the parent is the child's).

On c486491 (the team's chain, without #4-#7) none of these objectives was met (it was a strict
xfail). With the deletion chain integrated and T-B7b (the nested reference without a session id takes an available
id or the request is skipped) all four are met: the test no longer carries xfail.

It launches JMeter: inside the turn (eines/torn_jmeter.sh). Ports 8140-8143 (T-STUB range).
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

# T-B8: petclinic-fk (the petclinic with the owner's FK), on port 8230 (T-B8 range)
PORTS = {"petclinic": 8140, "event": 8141, "emp": 8142, "niats": 8143, "petclinic-fk": 8230}
DURATION_S = 30
VUSERS = 5
# T-B7b (decided by the hub): in petclinic a visit only goes out if the same session does owner → pet →
# visit (a child's parent only comes from the session, #5). With 30 s and 5 users sometimes none goes out:
# petclinic runs for 60 s with 10 users (like Nerea's test, which is 2 min and 10 users).
LOAD = {"petclinic": (60, 10), "petclinic-fk": (60, 10)}


class ObjectivesNotMet(AssertionError):
    """The objectives of #4-#7 are not met (the failure the xfail expects)."""


def _java_works():
    try:
        return subprocess.run(["java", "-version"], capture_output=True).returncode == 0
    except OSError:
        return False


needs_jmeter = pytest.mark.skipif(not bench_jmeter.jmeter_binary().exists() or not _java_works(),
                                  reason="there is no JMeter or Java")


def generate_plan(app, output, port, monkeypatch):
    """main.py --jar <fake> --output <plan>, with parse_jar replaced by the app's endpoints."""
    monkeypatch.setattr(main, "parse_jar", lambda path: endpoints_of(app))
    monkeypatch.setattr(sys, "argv", ["main.py", "--jar", f"{app}-stub.jar", "--output", str(output),
                                      "--host", "127.0.0.1", "--port", str(port)])
    main.main()
    assert output.exists()


def run_against_stub(app, folder, monkeypatch):
    """Generates the plan, starts the stub and runs JMeter on it. -> Counter{(method, endpoint, status): n}."""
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
    assert lines, "the stub has not received any request"
    counts = Counter((r["method"], r["endpoint"], r["status"]) for r in lines)
    print(f"\n{app}: {len(lines)} requests received")
    for (method, endpoint, status), n in sorted(counts.items()):
        print(f"  {n:5}  {status}  {method} {endpoint}")
    return counts


def count(counts, method, endpoint, status=None):
    return sum(n for (m, e, s), n in counts.items() if m == method and e == endpoint and status in (None, s))


def objectives(app, counts):
    """The objectives that are not met (empty list: all are met)."""
    failed = []

    def none_of(method, endpoint, status):
        """No `status` response and at least one 2xx: it is not met without making the request, or making it wrong."""
        found = count(counts, method, endpoint, status)
        if found:
            failed.append(f"{found} × {status} on {method} {endpoint}")
        if not ok(method, endpoint):
            failed.append(f"no 2xx on {method} {endpoint}")

    def ok(method, endpoint):
        return sum(n for (m, e, s), n in counts.items() if m == method and e == endpoint and 200 <= s < 300)

    if app in ("petclinic", "petclinic-fk"):
        none_of("POST", "/api/owners/{ownerId}/pets", 404)
        none_of("POST", "/api/visits", 404)
    if app == "petclinic-fk":
        # T-B8: the parent in the path is the child's, and no owner is deleted with pets (the FK)
        none_of("DELETE", "/api/owners/{ownerId}", 500)
        none_of("GET", "/api/owners/{ownerId}/pets/{petId}", 404)
    elif app == "event":
        none_of("DELETE", "/api/events/deleteevent/{event_id}", 500)
    elif app == "emp":
        # It is run with an id that exists (a 404 with a made-up id does not count)
        if not any(ok(method, "/api/employees/{id}") for method in ("GET", "PUT", "DELETE")):
            failed.append("/api/employees/{id} is never run with a 2xx response")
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
    """The check itself, without JMeter: a good count passes and a bad one does not."""
    good = Counter({("POST", "/api/visits", 201): 3, ("POST", "/api/owners/{ownerId}/pets", 201): 2})
    assert objectives("petclinic", good) == []
    bad = good + Counter({("POST", "/api/visits", 404): 4})
    assert objectives("petclinic", bad) == ["4 × 404 on POST /api/visits"]
    assert objectives("event", Counter({("DELETE", "/api/events/deleteevent/{event_id}", 500): 1})) != []
    assert objectives("event", Counter({("DELETE", "/api/events/deleteevent/{event_id}", 200): 1})) == []
    assert objectives("emp", Counter({("POST", "/api/employees", 201): 9})) == [
        "/api/employees/{id} is never run with a 2xx response"]
    assert objectives("emp", Counter({("PUT", "/api/employees/{id}", 200): 1})) == []
    assert objectives("niats", Counter({("POST", "/api/products", 404): 2})) != []
    assert objectives("niats", Counter({("POST", "/api/products", 201): 2})) == []
    fk = good + Counter({("DELETE", "/api/owners/{ownerId}", 204): 1,
                         ("GET", "/api/owners/{ownerId}/pets/{petId}", 200): 1})
    assert objectives("petclinic-fk", fk) == []
    assert objectives("petclinic-fk", fk + Counter({("DELETE", "/api/owners/{ownerId}", 500): 9})) == [
        "9 × 500 on DELETE /api/owners/{ownerId}"]
    fk += Counter({("GET", "/api/owners/{ownerId}/pets/{petId}", 200): 1})
    assert objectives("petclinic-fk", fk + Counter({("GET", "/api/owners/{ownerId}/pets/{petId}", 404): 3})) == [
        "3 × 404 on GET /api/owners/{ownerId}/pets/{petId}"]
    assert objectives("petclinic-fk", good) == ["no 2xx on DELETE /api/owners/{ownerId}",
                                                "no 2xx on GET /api/owners/{ownerId}/pets/{petId}"]


@pytest.mark.parametrize("app, counts", [
    ("petclinic", Counter()),                                           # no request
    ("event", Counter()),
    ("niats", Counter()),
    ("emp", Counter()),
    ("petclinic", Counter({("POST", "/api/visits", 400): 22,           # body without pet: 400, not 404
                           ("POST", "/api/owners/{ownerId}/pets", 201): 1})),
    ("niats", Counter({("POST", "/api/products", 400): 47})),
    ("emp", Counter({("GET", "/api/employees/{id}", 404): 30})),        # a made-up id
    ("event", Counter({("POST", "/api/events/addevent", 201): 5})),     # deleteevent is not run
])
def test_objectives_are_not_met_vacuously(app, counts):
    """Without any 2xx on the watched request, the objective is not met (verifier of T-STUB)."""
    assert objectives(app, counts) != []


@pytest.mark.parametrize("app, request_line, field", [
    ("petclinic", "POST /api/visits", "pet"),
    ("niats", "POST /api/products", "category"),
])
def test_the_nested_reference_reaches_the_body(app, request_line, field):
    """The nested reference is required (required): without it, payloads.py does not send it and the request gives 400."""
    from traffic_model.payloads import build_body_models
    bodies = build_body_models(None, endpoints_of(app), only_2xx=False)
    assert field in bodies[request_line]
