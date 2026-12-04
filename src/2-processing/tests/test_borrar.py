"""#5 (T-B5): un DELETE solo borra lo que ha creado la sesión, y los hijos antes que los padres.

Event daba 500 al borrar un evento que aún tenía asistentes (una foreign key), y en PetClinic las sesiones
borraban dueños de otros hilos. Ahora:
- la sesión guarda una lista de los ids que crea, por recurso y en orden (stormCreatedIds);
- un DELETE solo elige ids de esa lista; si no hay ninguno, se salta la petición (como en el T-B6);
- el mapa padre→hijo (correlation.children) sale de lo que lleva el POST que crea al hijo, y un padre no se
  borra mientras la sesión tenga hijos suyos sin borrar.

Las fixtures Event y PetClinic son inventadas (la lista de endpoints escrita a mano, como en test_origen.py).
Los tests de Groovy corren los scripts del plan con el Groovy de JMeter, sin lanzar JMeter.
"""
import json
import shutil
import subprocess
import xml.etree.ElementTree as ET

import pytest

from bench.jmeter import jmeter_binary
from jmx_generator.generator import generate_jmx
from traffic_model.correlation import build_correlation, parent_child_map
from traffic_model.markov import END

ADD_EVENT = "POST /api/events/addevent"
ADD_ATTENDEE = "POST /api/attendees/addattendee/{eventId}"
DEL_EVENT = "DELETE /api/events/deleteevent/{event_id}"
DEL_ATTENDEE = "DELETE /api/attendees/deleteattendee/{id}"
EVENT = [ADD_EVENT, ADD_ATTENDEE, "GET /api/events/getevent/{event_id}", DEL_EVENT, DEL_ATTENDEE,
         "GET /api/attendees/getattendee/{id}"]

OWNERS = "POST /api/owners"
PETS = "POST /api/owners/{ownerId}/pets"
VISITS = "POST /api/owners/{ownerId}/pets/{petId}/visits"
FLAT_VISITS = "POST /api/visits"
OWNER = "GET /api/owners/{ownerId}"
DEL_OWNER = "DELETE /api/owners/{ownerId}"
DEL_PET = "DELETE /api/pets/{petId}"
PETCLINIC = [OWNERS, PETS, "GET /api/pets/{petId}", DEL_PET, "GET /api/owners/{ownerId}/pets/{petId}", VISITS,
             DEL_OWNER, OWNER, FLAT_VISITS]


def choice(value):
    return {"type": "choice", "values": [[value, 1.0]], "presence": 1.0}


PETCLINIC_BODIES = {FLAT_VISITS: {"pet": choice({"id": 1}), "description": choice("revisión")}}


# --- El mapa padre→hijo (Python) ---

def test_event_attendee_is_a_child_of_its_event():
    """El POST del asistente lleva {eventId} en la ruta: el asistente es hijo del evento."""
    children = build_correlation({"states": EVENT}, {})["children"]
    assert children == {"/api/events/addevent": {ADD_ATTENDEE: {"param": "eventId"}}}


def test_petclinic_pet_is_a_child_of_its_owner_and_the_visit_of_its_pet():
    children = build_correlation({"states": PETCLINIC}, PETCLINIC_BODIES)["children"]
    pets = "/api/owners/{ownerId}/pets"
    assert children == {
        # El POST de mascotas y el de visitas llevan {ownerId}
        "/api/owners": {PETS: {"param": "ownerId"}, VISITS: {"param": "ownerId"}},
        # La visita lleva {petId} en la ruta, o "pet": {"id": …} en el body
        pets: {VISITS: {"param": "petId"}, FLAT_VISITS: {"field": "pet", "key": "id"}},
    }


def test_a_body_id_field_makes_a_child():
    """bankapp: la cuenta lleva userId (hija del usuario) y la transferencia fromAccountId (hija de la cuenta)."""
    states = ["POST /api/users", "POST /api/accounts", "POST /api/transfers", "DELETE /api/accounts/{id}"]
    bodies = {"POST /api/accounts": {"userId": choice(1)}, "POST /api/transfers": {"fromAccountId": choice(1)}}
    assert build_correlation({"states": states}, bodies)["children"] == {
        "/api/users": {"POST /api/accounts": {"field": "userId"}},
        "/api/accounts": {"POST /api/transfers": {"field": "fromAccountId"}},
    }


def test_a_parent_carried_twice_keeps_the_route_first():
    """Si el POST lleva el id del mismo padre por la ruta y por el body, vale la ruta; y el campo antes que
    la referencia niada."""
    assert parent_child_map({"POST /api/a/{ownerId}/pets": "/api/pets"},
                            {"POST /api/a/{ownerId}/pets": {"ownerId": "/api/owners"}},
                            {"POST /api/a/{ownerId}/pets": {"ownerId": "/api/owners"}},
                            {"POST /api/a/{ownerId}/pets": {"owner": {"key": "id", "resources": ["/api/owners"]}}}) == \
        {"/api/owners": {"POST /api/a/{ownerId}/pets": {"param": "ownerId"}}}
    assert parent_child_map({"POST /api/pets": "/api/pets"}, {},
                            {"POST /api/pets": {"ownerId": "/api/owners"}},
                            {"POST /api/pets": {"owner": {"key": "id", "resources": ["/api/owners"]}}}) == \
        {"/api/owners": {"POST /api/pets": {"field": "ownerId"}}}


def test_the_map_goes_in_the_model_of_the_plan(tmp_path):
    plan = tmp_path / "plan.jmx"
    corr = build_correlation({"states": EVENT}, {})
    generate_jmx({"states": EVENT, "start": {ADD_EVENT: 1.0}, "transitions": {ADD_EVENT: {END: 1.0}},
                  "status_transitions": {}, "max_steps": 5}, {},
                 {"vusers": 1, "ramp_up_seconds": 1, "duration_seconds": 10}, str(plan),
                 path_params={}, bodies={}, correlation=corr)
    scripts = [element.findtext("stringProp[@name='script']") or ""
               for element in ET.parse(plan).getroot().iter() if element.tag.startswith("JSR223")]
    expected = json.dumps({"children": corr["children"]}, separators=(",", ":"))[1:-1]
    assert any(expected in script for script in scripts)


def test_negative_no_parents_without_links():
    """Sin nada que lleve el id de otro recurso no hay padres; un recurso no es padre de sí mismo."""
    assert build_correlation({"states": [OWNERS, "POST /api/vets", DEL_OWNER]}, {})["children"] == {}
    assert parent_child_map({"POST /api/a": "/api/a"}, {"POST /api/a": {"id": "/api/a"}}, {}, {}) == {}
    assert build_correlation({"states": [OWNER, DEL_OWNER]}, {})["children"] == {}


# --- Groovy ---

JMETER = jmeter_binary()
needs_groovy = pytest.mark.skipif(not JMETER.exists() or shutil.which("java") is None,
                                  reason=f"no hay JMeter en {JMETER} (su Groovy) o no hay java")
FIRST = "Elegir primera petición"
NEXT = "Elegir siguiente petición (Markov)"

# Hace de JMeter con «Elegir primera petición» y «Elegir siguiente petición»: N visitas en un hilo, con los
# mismos props (los registros compartidos de eliminados y disponibles) para todas: para una visita, las
# anteriores son «otros hilos». Cada POST responde el id fijo de args[2] para su estado o, si no lo hay, uno
# nuevo (1001, 1002…). Un DELETE responde 204 y el resto 200. De cada paso se guarda el estado, el valor de
# cada {parámetro} de la ruta y el body; de cada visita, al acabar, stormIds y stormCreatedIds.
WALK = r"""
import groovy.json.JsonOutput
import groovy.json.JsonSlurper
import org.apache.jmeter.samplers.SampleResult
import org.apache.jmeter.threads.JMeterContextService
import org.apache.jmeter.threads.JMeterVariables

def dir = new File(args[0])
int sessions = args[1] as int
def fixed = new JsonSlurper().parseText(args[2])
def shell = new GroovyShell()
def scripts = ["start", "next"].collectEntries { [(it): shell.parse(new File(dir, it + ".groovy").getText("UTF-8"))] }
def vars = new JMeterVariables()
def props = new Properties()
def prev = new SampleResult()
def log = new Expando()
log.warn = { String message -> }
log.info = { String message -> }
def run = { name ->
    def script = scripts[name]
    script.setBinding(new Binding([vars: vars, props: props, prev: prev, log: log,
                                   ctx: JMeterContextService.getContext()]))
    script.run()
}
int counter = 1000
new File(dir, "walks.jsonl").withWriter("UTF-8") { out ->
    sessions.times {
        run("start")
        def steps = []
        while (vars.get("stormState") != "END" && vars.get("stormSkipRequest") != "true") {
            def state = vars.get("stormState")
            def params = [:]
            def matcher = state =~ /\{(\w+)\}/
            while (matcher.find()) {
                params[matcher.group(1)] = vars.get(matcher.group(1))
            }
            def id = null
            if (state.startsWith("POST ")) {
                id = fixed[state] ?: ++counter
            }
            steps << [state: state, params: params, body: vars.get("stormBody"), id: id]
            def code = state.startsWith("DELETE ") ? "204" : "200"
            prev.setResponseCode(code)
            prev.setSuccessful(true)
            prev.setResponseData(id == null ? "" : JsonOutput.toJson([id: id]), "UTF-8")
            run("next")
        }
        out << JsonOutput.toJson([steps: steps, ids: vars.getObject("stormIds"),
                                  created: vars.getObject("stormCreatedIds")]) << "\n"
    }
}
"""


def walk(tmp_path, model, sessions=30, fixed=None, bodies=None):
    model = {"status_transitions": {}, "max_steps": 10, **model}
    path_params = model.pop("path_params", {})
    bodies = bodies or {}
    plan = tmp_path / "plan.jmx"
    generate_jmx(model, {}, {"vusers": 1, "ramp_up_seconds": 1, "duration_seconds": 10}, str(plan),
                 path_params=path_params, bodies=bodies,
                 correlation=build_correlation({"states": model["states"]}, bodies))
    scripts = {element.get("testname"): element.findtext("stringProp[@name='script']")
               for element in ET.parse(plan).getroot().iter() if element.tag.startswith("JSR223")}
    (tmp_path / "start.groovy").write_text(scripts[FIRST], encoding="utf-8")
    (tmp_path / "next.groovy").write_text(scripts[NEXT], encoding="utf-8")
    (tmp_path / "walk.groovy").write_text(WALK, encoding="utf-8")
    lib = JMETER.parent.parent / "lib"
    result = subprocess.run(["java", "-cp", f"{lib}/*:{lib}/ext/ApacheJMeter_core.jar", "groovy.ui.GroovyMain",
                             str(tmp_path / "walk.groovy"), str(tmp_path), str(sessions), json.dumps(fixed or {})],
                            capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stdout + result.stderr
    walks = [json.loads(line) for line in (tmp_path / "walks.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(walks) == sessions
    return walks


# Una visita de PetClinic sin orden: crea dueños, los consulta y los borra, en cualquier orden.
# Los logs traen el dueño 100 (path_params): la consulta lo puede usar; el DELETE nunca.
OWNERS_MODEL = {
    "states": [OWNERS, OWNER, DEL_OWNER],
    "start": {OWNERS: 0.4, OWNER: 0.3, DEL_OWNER: 0.3},
    "transitions": {OWNERS: {OWNERS: 0.3, OWNER: 0.3, DEL_OWNER: 0.3, END: 0.1},
                    OWNER: {OWNERS: 0.3, OWNER: 0.2, DEL_OWNER: 0.4, END: 0.1},
                    DEL_OWNER: {OWNERS: 0.3, OWNER: 0.3, DEL_OWNER: 0.3, END: 0.1}},
}


def _check_deletes_only_use_ids_of_the_session(walks):
    deletes = 0
    for visit in walks:
        created_so_far = []
        deleted = []
        for step in visit["steps"]:
            if step["state"] == OWNERS:
                created_so_far.append(str(step["id"]))
            if step["state"] == DEL_OWNER:
                deletes += 1
                owner = step["params"]["ownerId"]
                assert owner in created_so_far, (owner, created_so_far)
                assert owner not in deleted          # nunca dos veces el mismo
                deleted.append(owner)
    return deletes


@needs_groovy
def test_a_delete_never_uses_an_id_of_the_logs(tmp_path):
    model = {**OWNERS_MODEL, "path_params": {OWNER: {"ownerId": [[100, 1.0]]}, DEL_OWNER: {"ownerId": [[100, 1.0]]}}}
    walks = walk(tmp_path, model, sessions=40)
    assert _check_deletes_only_use_ids_of_the_session(walks) > 0
    # La consulta sí sigue usando el id de los logs, como antes (solo cambia el DELETE)
    assert any(step["state"] == OWNER and step["params"]["ownerId"] == "100"
               for visit in walks for step in visit["steps"])


@needs_groovy
def test_a_delete_never_uses_an_id_of_another_thread(tmp_path):
    """Sin logs, las consultas cogen ids que han creado otras visitas (stormAvailableIds); el DELETE nunca."""
    walks = walk(tmp_path, OWNERS_MODEL, sessions=40)
    assert _check_deletes_only_use_ids_of_the_session(walks) > 0
    foreign = 0
    for visit in walks:
        mine = [str(step["id"]) for step in visit["steps"] if step["state"] == OWNERS]
        foreign += sum(1 for step in visit["steps"] if step["state"] == OWNER and step["params"]["ownerId"] not in mine)
    assert foreign > 0     # el arnés sí ofrece ids de otros hilos


@needs_groovy
def test_a_delete_without_ids_of_the_session_is_skipped_and_the_visit_goes_on(tmp_path):
    """La visita empieza por el DELETE (sin nada creado): se salta y sigue con otra petición (T-B6)."""
    model = {"states": [OWNERS, DEL_OWNER, OWNER],
             "start": {DEL_OWNER: 0.5, OWNERS: 0.5},
             "transitions": {OWNERS: {DEL_OWNER: 1.0}, DEL_OWNER: {END: 1.0}},
             "path_params": {DEL_OWNER: {"ownerId": [[100, 1.0]]}}}
    walks = walk(tmp_path, model, sessions=20)
    for visit in walks:
        assert [step["state"] for step in visit["steps"]] == [OWNERS, DEL_OWNER]
        assert visit["steps"][1]["params"]["ownerId"] == str(visit["steps"][0]["id"])


@needs_groovy
def test_the_session_keeps_every_created_id_in_order(tmp_path):
    """La lista guarda todos los ids de la sesión, en orden; stormIds sigue siendo el último."""
    model = {"states": [OWNERS], "start": {OWNERS: 1.0}, "transitions": {OWNERS: {OWNERS: 1.0}}, "max_steps": 3}
    walks = walk(tmp_path, model, sessions=2)
    assert walks[0]["created"] == {"/api/owners": [{"id": "1001", "parents": {}}, {"id": "1002", "parents": {}},
                                                   {"id": "1003", "parents": {}}]}
    assert walks[0]["ids"] == {"/api/owners": 1003}
    # Se vacía al empezar la sesión siguiente
    assert [entry["id"] for entry in walks[1]["created"]["/api/owners"]] == ["1004", "1005", "1006"]


# Event: el evento 3 y el asistente 5 (con eventId=3). Después del asistente, el modelo elige al azar
# borrar el evento o el asistente; el evento solo se puede borrar cuando el asistente ya está borrado.
EVENT_MODEL = {
    "states": EVENT,
    "start": {ADD_EVENT: 1.0},
    "transitions": {ADD_EVENT: {ADD_ATTENDEE: 1.0},
                    ADD_ATTENDEE: {DEL_EVENT: 0.5, DEL_ATTENDEE: 0.5},
                    DEL_ATTENDEE: {DEL_EVENT: 1.0},
                    DEL_EVENT: {END: 1.0}},
}


@needs_groovy
def test_the_event_is_not_deleted_until_its_attendee_is(tmp_path):
    walks = walk(tmp_path, EVENT_MODEL, sessions=30, fixed={ADD_EVENT: 3, ADD_ATTENDEE: 5})
    for visit in walks:
        steps = [(step["state"], step["params"]) for step in visit["steps"]]
        assert steps == [
            (ADD_EVENT, {}),
            (ADD_ATTENDEE, {"eventId": "3"}),
            (DEL_ATTENDEE, {"id": "5"}),      # el DELETE del evento se ha saltado hasta aquí
            (DEL_EVENT, {"event_id": "3"}),
        ]
        assert visit["created"]["/api/attendees/addattendee"] == [{"id": "5", "parents": {"/api/events/addevent": "3"}}]


@needs_groovy
def test_negative_an_event_without_attendees_is_deleted_at_once(tmp_path):
    model = {**EVENT_MODEL, "transitions": {ADD_EVENT: {DEL_EVENT: 1.0}, DEL_EVENT: {END: 1.0}}}
    walks = walk(tmp_path, model, sessions=10, fixed={ADD_EVENT: 3})
    for visit in walks:
        assert [(step["state"], step["params"]) for step in visit["steps"]] == \
            [(ADD_EVENT, {}), (DEL_EVENT, {"event_id": "3"})]


@needs_groovy
def test_negative_the_attendee_of_another_event_does_not_block(tmp_path):
    """La visita crea uno o varios eventos y después un asistente del último. El DELETE borra el evento
    anterior, que no tiene asistentes; si solo hay uno, el DELETE se salta y la visita se acaba (MAX_SKIPPED)."""
    # max_steps alto: con 10, una visita que creaba 9 eventos se acababa antes del DELETE (2 de 25, verificador)
    model = {**EVENT_MODEL, "max_steps": 200,
             "transitions": {ADD_EVENT: {ADD_EVENT: 0.5, ADD_ATTENDEE: 0.5},
                             ADD_ATTENDEE: {DEL_EVENT: 1.0},
                             DEL_EVENT: {END: 1.0}}}
    walks = walk(tmp_path, model, sessions=40)
    seen = set()
    for visit in walks:
        events = [str(step["id"]) for step in visit["steps"] if step["state"] == ADD_EVENT]
        states = [step["state"] for step in visit["steps"]]
        assert visit["steps"][len(events)]["params"] == {"eventId": events[-1]}   # el asistente es del último
        if len(events) == 1:
            assert states == [ADD_EVENT, ADD_ATTENDEE]
        else:
            assert states == [ADD_EVENT] * len(events) + [ADD_ATTENDEE, DEL_EVENT]
            assert visit["steps"][-1]["params"] == {"event_id": events[-2]}
        seen.add(len(events) == 1)
    assert seen == {True, False}


@needs_groovy
def test_a_nested_body_reference_makes_the_pet_wait_for_its_visit(tmp_path):
    """PetClinic: la visita lleva "pet": {"id": 12} en el body; el pet no se borra hasta que se borra la visita
    (aquí no hay DELETE de visitas: el pet de la sesión no se borra nunca), y el dueño espera al pet."""
    model = {"states": [OWNERS, PETS, FLAT_VISITS, DEL_PET, DEL_OWNER],
             "start": {OWNERS: 1.0},
             "transitions": {OWNERS: {PETS: 1.0}, PETS: {FLAT_VISITS: 1.0},
                             FLAT_VISITS: {DEL_PET: 0.5, DEL_OWNER: 0.5},
                             DEL_PET: {END: 1.0}, DEL_OWNER: {END: 1.0}}}
    walks = walk(tmp_path, model, sessions=10, fixed={OWNERS: 7, PETS: 12, FLAT_VISITS: 40},
                 bodies={FLAT_VISITS: {"pet": choice({"id": 1})}})
    for visit in walks:
        assert [step["state"] for step in visit["steps"]] == [OWNERS, PETS, FLAT_VISITS]
        assert json.loads(visit["steps"][2]["body"]) == {"pet": {"id": 12}}
        assert visit["created"]["/api/visits"] == [{"id": "40", "parents": {"/api/owners/{ownerId}/pets": "12"}}]
        assert visit["created"]["/api/owners/{ownerId}/pets"] == [{"id": "12", "parents": {"/api/owners": "7"}}]


@needs_groovy
def test_a_nested_reference_only_hangs_from_the_resource_the_session_used(tmp_path):
    """Dos POST crean mascotas (/api/pets y /api/owners/{ownerId}/pets). La sesión solo ha creado la del dueño:
    la visita es hija de esa, no de /api/pets (aunque el body diga "pet": {"id": 12} para las dos)."""
    model = {"states": [OWNERS, PETS, "POST /api/pets", FLAT_VISITS],
             "start": {OWNERS: 1.0},
             "transitions": {OWNERS: {PETS: 1.0}, PETS: {FLAT_VISITS: 1.0}, FLAT_VISITS: {END: 1.0}}}
    walks = walk(tmp_path, model, sessions=5, fixed={OWNERS: 7, PETS: 12, FLAT_VISITS: 40},
                 bodies={FLAT_VISITS: {"pet": choice({"id": 1})}})
    for visit in walks:
        assert visit["created"]["/api/visits"] == [{"id": "40", "parents": {"/api/owners/{ownerId}/pets": "12"}}]


@needs_groovy
def test_a_delete_with_two_params_takes_the_parent_of_the_child(tmp_path):
    """E1b del verificador (addenda 1): la sesión crea el owner 7, el pet 12 con ownerId=7 y el owner 8.
    DELETE /api/owners/{ownerId}/pets/{petId} con el pet 12 lleva ownerId=7 (su padre), no el 8 (el último).
    Si llevara el 8, la app respondería 404, el pet 12 quedaría por borrado (T-B4) y el owner 7 se borraría
    con su hijo vivo."""
    del_child = "DELETE /api/owners/{ownerId}/pets/{petId}"
    model = {"states": [OWNERS, PETS, del_child, DEL_OWNER], "max_steps": 30,
             "start": {OWNERS: 1.0},
             "transitions": {OWNERS: {OWNERS: 0.3, PETS: 0.4, del_child: 0.3},
                             PETS: {OWNERS: 0.4, del_child: 0.4, END: 0.2},
                             del_child: {OWNERS: 0.3, PETS: 0.3, del_child: 0.2, DEL_OWNER: 0.1, END: 0.1},
                             DEL_OWNER: {OWNERS: 0.5, END: 0.5}}}
    walks = walk(tmp_path, model, sessions=40)
    deletes = not_last = 0
    for visit in walks:
        owner_of = {}
        last_owner = None
        for step in visit["steps"]:
            if step["state"] == OWNERS:
                last_owner = str(step["id"])
            if step["state"] == PETS:
                owner_of[str(step["id"])] = step["params"]["ownerId"]
            if step["state"] == del_child:
                deletes += 1
                pet = step["params"]["petId"]
                assert step["params"]["ownerId"] == owner_of[pet], step
                not_last += step["params"]["ownerId"] != last_owner
    assert deletes > 0 and not_last > 0     # hay casos en los que el padre no es el último owner


@needs_groovy
def test_a_get_with_parent_and_child_takes_the_parent_of_the_child(tmp_path):
    """T-B8 (antes «la addenda 1 solo vale para los DELETE»): en GET /owners/{ownerId}/pets/{petId} se elige
    primero el pet y el owner es el suyo (stormParentOf), también si el pet es de otra visita (otro hilo).
    Antes el owner era el último de la sesión: la app daba 404."""
    get_child = "GET /api/owners/{ownerId}/pets/{petId}"
    model = {"states": [OWNERS, PETS, get_child], "max_steps": 30,
             "start": {OWNERS: 1.0},
             "transitions": {OWNERS: {OWNERS: 0.3, PETS: 0.4, get_child: 0.3},
                             PETS: {OWNERS: 0.4, get_child: 0.4, END: 0.2},
                             get_child: {OWNERS: 0.4, PETS: 0.3, END: 0.3}}}
    walks = walk(tmp_path, model, sessions=40)
    owner_of = {str(step["id"]): step["params"]["ownerId"]
                for visit in walks for step in visit["steps"] if step["state"] == PETS}
    gets = not_last = 0
    for visit in walks:
        last_owner = None
        for step in visit["steps"]:
            if step["state"] == OWNERS:
                last_owner = str(step["id"])
            if step["state"] == get_child:
                gets += 1
                assert step["params"]["ownerId"] == owner_of[step["params"]["petId"]], step
                not_last += step["params"]["ownerId"] != last_owner
    assert gets > 0 and not_last > 0     # hay casos en los que el owner no es el último de la sesión


@needs_groovy
def test_a_delete_with_three_params_takes_each_parent_of_the_child(tmp_path):
    """DELETE /owners/{ownerId}/pets/{petId}/visits/{visitId}: el owner y el pet son los que tiene apuntados
    la visita, cada uno por su recurso."""
    visits = VISITS
    del_visit = "DELETE /api/owners/{ownerId}/pets/{petId}/visits/{visitId}"
    model = {"states": [OWNERS, PETS, visits, del_visit], "max_steps": 30,
             "start": {OWNERS: 1.0},
             "transitions": {OWNERS: {OWNERS: 0.2, PETS: 0.5, END: 0.3},
                             PETS: {OWNERS: 0.3, PETS: 0.2, visits: 0.5},
                             visits: {OWNERS: 0.3, PETS: 0.2, del_visit: 0.5},
                             del_visit: {OWNERS: 0.4, PETS: 0.3, END: 0.3}}}
    walks = walk(tmp_path, model, sessions=40)
    deletes = 0
    for visit in walks:
        made = {}
        for step in visit["steps"]:
            if step["state"] == visits:
                made[str(step["id"])] = (step["params"]["ownerId"], step["params"]["petId"])
            if step["state"] == del_visit:
                deletes += 1
                params = step["params"]
                assert (params["ownerId"], params["petId"]) == made[params["visitId"]], step
    assert deletes > 0


@needs_groovy
def test_a_delete_whose_resource_is_unknown_is_skipped(tmp_path):
    """DELETE /api/carts/{cartId}/items no dice qué borra (no está en correlation.deletes): nunca se envía."""
    carts = "POST /api/carts"
    clear = "DELETE /api/carts/{cartId}/items"
    model = {"states": [carts, clear, "GET /api/carts/{cartId}"],
             "start": {carts: 1.0}, "transitions": {carts: {clear: 1.0}, clear: {END: 1.0}}}
    walks = walk(tmp_path, model, sessions=5)
    for visit in walks:
        assert [step["state"] for step in visit["steps"]] == [carts]
