"""El servidor fals amb estat (tests/stub_apps.py), sense JMeter: la cascada, la FK, el 404 i el log."""
import json
import urllib.error
import urllib.request

import pytest

from log_parser.parser import parse_logs
from tests.stub_apps import APPS, StubServer
from tests.stub_endpoints import ENDPOINTS, endpoints_of

PORT = 8145   # rang del T-STUB: 8140-8149


def call(app, method, path, body=None):
    """La crida directa a l'app, sense HTTP: (status, resposta)."""
    _, status, response, content_type = app.handle(method, path, body)
    return status, json.loads(response) if content_type == "application/json" else response.decode()


# --- petclinic: owners -> pets -> visits ---------------------------------------------------------------

def test_petclinic_pet_and_visit_need_their_parent():
    app = APPS["petclinic"]()
    assert call(app, "POST", "/api/owners/1/pets", {"name": "x"}) == (404, {"error": "Not Found"})
    status, owner = call(app, "POST", "/api/owners", {"firstName": "a"})
    assert status == 201 and owner["id"] == 100       # sense dades sembrades: el primer id és 100
    status, pet = call(app, "POST", f"/api/owners/{owner['id']}/pets", {"name": "x"})
    assert status == 201 and pet["ownerId"] == owner["id"]
    # La visita: 404 amb un pet que no hi és (l'1 inventat), 201 amb el de debò, 400 sense pet
    assert call(app, "POST", "/api/visits", {"description": "d", "pet": {"id": 1}})[0] == 404
    assert call(app, "POST", "/api/visits", {"description": "d", "pet": {"id": pet["id"]}})[0] == 201
    assert call(app, "POST", "/api/visits", {"description": "d"})[0] == 400
    # Com Jackson: l'id en text és el mateix id (availableIds de JMeter els desa com a String)
    assert call(app, "POST", "/api/visits", {"pet": {"id": str(pet["id"])}})[0] == 201
    assert call(app, "POST", "/api/visits", {"pet": {"id": "abc"}})[0] == 404


def test_petclinic_delete_owner_cascades():
    app = APPS["petclinic"]()
    _, owner = call(app, "POST", "/api/owners", {})
    _, pet = call(app, "POST", f"/api/owners/{owner['id']}/pets", {})
    _, visit = call(app, "POST", "/api/visits", {"pet": {"id": pet["id"]}})
    _, other_owner = call(app, "POST", "/api/owners", {})
    _, other_pet = call(app, "POST", f"/api/owners/{other_owner['id']}/pets", {})

    assert call(app, "DELETE", f"/api/owners/{owner['id']}")[0] == 204
    assert call(app, "GET", f"/api/owners/{owner['id']}")[0] == 404
    for method in ("GET", "PUT", "DELETE"):
        assert call(app, method, f"/api/pets/{pet['id']}", {})[0] == 404
    assert visit["id"] not in app.visits
    assert call(app, "POST", "/api/visits", {"pet": {"id": pet["id"]}})[0] == 404
    assert call(app, "POST", f"/api/owners/{owner['id']}/pets", {})[0] == 404
    # El que és d'un altre owner no es toca
    assert call(app, "GET", f"/api/pets/{other_pet['id']}")[0] == 200
    assert call(app, "DELETE", f"/api/owners/{owner['id']}")[0] == 404     # ja no hi és


def test_petclinic_owner_pet_route_needs_the_pair():
    """T-B8: GET /api/owners/{ownerId}/pets/{petId} dona 404 si el pet no és d'aquell owner."""
    app = APPS["petclinic"]()
    _, owner = call(app, "POST", "/api/owners", {})
    _, other = call(app, "POST", "/api/owners", {})
    _, pet = call(app, "POST", f"/api/owners/{owner['id']}/pets", {"name": "x"})
    assert call(app, "GET", f"/api/owners/{owner['id']}/pets/{pet['id']}") == (200, pet)
    assert call(app, "GET", f"/api/owners/{other['id']}/pets/{pet['id']}")[0] == 404
    assert call(app, "GET", f"/api/owners/{owner['id']}/pets/999")[0] == 404


def test_petclinic_fk_refuses_to_delete_an_owner_with_pets():
    """T-B8: a petclinic-fk, esborrar un owner que té pets dona 500 (la FK) i no esborra res; sense pets, 204."""
    app = APPS["petclinic-fk"]()
    _, owner = call(app, "POST", "/api/owners", {})
    _, pet = call(app, "POST", f"/api/owners/{owner['id']}/pets", {})
    assert call(app, "DELETE", f"/api/owners/{owner['id']}")[0] == 500
    assert call(app, "GET", f"/api/pets/{pet['id']}")[0] == 200
    assert call(app, "DELETE", f"/api/pets/{pet['id']}")[0] == 204
    assert call(app, "DELETE", f"/api/owners/{owner['id']}")[0] == 204
    # La petclinic per defecte continua esborrant en cascada
    plain = APPS["petclinic"]()
    _, owner = call(plain, "POST", "/api/owners", {})
    call(plain, "POST", f"/api/owners/{owner['id']}/pets", {})
    assert call(plain, "DELETE", f"/api/owners/{owner['id']}")[0] == 204


def test_petclinic_pet_put_and_delete():
    app = APPS["petclinic"]()
    _, owner = call(app, "POST", "/api/owners", {})
    _, pet = call(app, "POST", f"/api/owners/{owner['id']}/pets", {"name": "x"})
    _, visit = call(app, "POST", "/api/visits", {"pet": {"id": pet["id"]}})
    status, updated = call(app, "PUT", f"/api/pets/{pet['id']}", {"name": "y", "id": 999, "ownerId": 999})
    assert status == 200 and updated == {"name": "y", "id": pet["id"], "ownerId": owner["id"]}
    assert call(app, "DELETE", f"/api/pets/{pet['id']}")[0] == 204
    assert visit["id"] not in app.visits                                  # cascada del pet
    assert call(app, "GET", f"/api/owners/{owner['id']}")[0] == 200       # el pare continua


# --- event: la FK attendee -> event --------------------------------------------------------------------

def test_event_delete_with_attendees_is_500():
    app = APPS["event"]()
    status, event = call(app, "POST", "/api/events/addevent", {"name": "e"})
    assert status == 201 and set(event) == {"name", "event_id"}
    status, attendee = call(app, "POST", f"/api/attendees/addattendee/{event['event_id']}",
                            {"name": "a", "event_id": 5})
    # Un sol camp acabat en _id a la resposta: el de l'attendee (rememberCreatedId agafa el primer)
    assert status == 201 and [k for k in attendee if k.endswith("_id")] == ["attendee_id"]
    assert call(app, "DELETE", f"/api/events/deleteevent/{event['event_id']}")[0] == 500
    assert call(app, "GET", f"/api/events/getevent/{event['event_id']}")[0] == 200   # no s'ha esborrat
    assert call(app, "DELETE", f"/api/attendees/deleteattendee/{attendee['attendee_id']}")[0] == 200
    assert call(app, "DELETE", f"/api/events/deleteevent/{event['event_id']}")[0] == 200
    assert call(app, "GET", f"/api/events/getevent/{event['event_id']}")[0] == 404
    assert call(app, "DELETE", f"/api/events/deleteevent/{event['event_id']}")[0] == 404


def test_event_attendee_needs_the_event():
    app = APPS["event"]()
    assert call(app, "POST", "/api/attendees/addattendee/1", {"name": "a"})[0] == 404
    assert call(app, "DELETE", "/api/attendees/deleteattendee/1")[0] == 404


# --- emp: l'API JSON i la web HTML ---------------------------------------------------------------------

def test_emp_api_and_web():
    app = APPS["emp"]()
    status, employee = call(app, "POST", "/api/employees", {"firstName": "a"})
    assert status == 201 and employee["id"] == 100
    assert call(app, "GET", "/api/employees/100")[0] == 200
    assert call(app, "PUT", "/api/employees/100", {"firstName": "b"}) == (200, {"firstName": "b", "id": 100})
    status, page = call(app, "POST", "/employees", {"firstName": "c"})
    assert status == 200 and page.startswith("<html>") and "101" not in page   # HTML, sense id
    assert call(app, "GET", "/employees/101")[0] == 200                          # però l'ha creat
    assert call(app, "DELETE", "/api/employees/100")[0] == 204
    for method, path in [("GET", "/api/employees/100"), ("PUT", "/api/employees/100"),
                         ("DELETE", "/api/employees/100"), ("GET", "/employees/100")]:
        assert call(app, method, path, {})[0] == 404


# --- niats: la referència niada al body ----------------------------------------------------------------

def test_niats_nested_reference():
    app = APPS["niats"]()
    assert call(app, "POST", "/api/products", {"name": "p", "category": {"id": 1}})[0] == 404
    assert call(app, "POST", "/api/products", {"name": "p", "categoryId": 1})[0] == 400
    _, category = call(app, "POST", "/api/categories", {"name": "c"})
    status, product = call(app, "POST", "/api/products", {"name": "p", "category": {"id": category["id"]}})
    assert status == 201
    assert call(app, "POST", "/api/products", {"name": "p", "category": {"id": str(category["id"])}})[0] == 201
    assert call(app, "GET", f"/api/products/{product['id']}")[0] == 200
    assert call(app, "GET", "/api/products/1")[0] == 404


def test_unknown_routes_and_bad_ids_are_404():
    app = APPS["petclinic"]()
    assert call(app, "GET", "/api/nothing")[0] == 404
    assert call(app, "PATCH", "/api/owners")[0] == 404
    assert call(app, "GET", "/api/pets/abc")[0] == 404


# --- el model fals d'endpoints ---------------------------------------------------------------------------

@pytest.mark.parametrize("app", sorted(APPS))
def test_endpoints_match_the_stub_routes(app):
    """stub_endpoints.py descriu exactament les rutes que serveix el stub."""
    assert {(e["method"], e["endpoint"]) for e in ENDPOINTS[app]} == APPS[app]().endpoints()


@pytest.mark.parametrize("app", sorted(APPS))
def test_endpoints_have_the_shape_of_parse_jar(app):
    endpoints = endpoints_of(app)
    assert endpoints == sorted(endpoints, key=lambda e: (e["endpoint"], e["method"]))
    for e in endpoints:
        assert set(e) == {"method", "endpoint", "controller", "handler", "body"}
        if e["body"] is not None:
            assert set(e["body"]) == {"type", "fields", "schema"}
            assert e["body"]["fields"] == {name: entry["type"] for name, entry in e["body"]["schema"].items()}
    endpoints[0]["endpoint"] = "/changed"
    assert ENDPOINTS[app][0]["endpoint"] != "/changed"                 # endpoints_of torna una còpia


# --- per HTTP, amb el log ---------------------------------------------------------------------------------

def http(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=data, method=method,
                                     headers={"Content-Type": "application/json", "X-Storm-Bench": "s1"})
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def test_http_server_writes_the_log(tmp_path):
    log = tmp_path / "rebut.jsonl"
    with StubServer("event", PORT, log):
        status, raw = http("POST", "/api/events/addevent", {"name": "e"})
        event_id = json.loads(raw)["event_id"]
        assert status == 201
        assert http("POST", f"/api/attendees/addattendee/{event_id}", {"name": "a"})[0] == 201
        assert http("DELETE", f"/api/events/deleteevent/{event_id}")[0] == 500
        assert http("GET", "/api/events/getevent/1?x=1")[0] == 404
    lines = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert [(r["method"], r["endpoint"], r["status"]) for r in lines] == [
        ("POST", "/api/events/addevent", 201),
        ("POST", "/api/attendees/addattendee/{eventId}", 201),
        ("DELETE", "/api/events/deleteevent/{event_id}", 500),
        ("GET", "/api/events/getevent/{event_id}", 404),
    ]
    first = lines[0]
    assert first["path"] == "/api/events/addevent" and first["body"] == {"name": "e"}
    assert first["sessionId"] == "s1" and first["timestampKind"] == "start"
    assert isinstance(first["durationMs"], int) and first["durationMs"] >= 0
    assert lines[3]["path"] == "/api/events/getevent/1?x=1"
    # parse_logs el torna a llegir
    df = parse_logs(str(log))
    assert list(df["status"]) == [201, 201, 500, 404]


def test_http_html_response(tmp_path):
    with StubServer("emp", PORT, tmp_path / "emp.jsonl"):
        status, raw = http("POST", "/employees", {"firstName": "a"})
    assert status == 200 and raw.startswith(b"<html>")
