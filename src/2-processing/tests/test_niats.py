"""#7 (T-B7): los ids creados en la sesión también van a las referencias niadas del body ("pet": {"id": …}).

La fixture tiene la forma de PetClinic, escrita a mano: se crea un dueño, después una mascota suya y después
una visita, que lleva la mascota como objeto ("pet": {"id": 1}, el id fijo que pone payloads.py). Los tests
de Groovy corren los scripts del plan con el Groovy de JMeter, sin lanzar JMeter (como test_origen.py).
"""
import json
import shutil
import subprocess
import xml.etree.ElementTree as ET

import pytest

from bench.jmeter import jmeter_binary
from jmx_generator.generator import generate_jmx
from traffic_model.correlation import build_correlation
from traffic_model.markov import END

OWNERS = "POST /api/owners"
PETS = "POST /api/owners/{ownerId}/pets"
VISITS = "POST /api/visits"
STATES = [OWNERS, PETS, VISITS]
PET_RESOURCE = "/api/owners/{ownerId}/pets"     # el recurso que crea PETS (stormAvailableIds va por recurso)


def choice(value):
    return {"type": "choice", "values": [[value, 1.0]], "presence": 1.0}


# Los bodies como los deja payloads.py: los objetos niados con su id fijo (1)
BODIES = {
    OWNERS: {"firstName": choice("Ana"), "lastName": choice("Puig")},
    PETS: {"name": choice("Leo"), "birthDate": choice("2020-01-01"), "type": choice({"id": 1, "name": "cat"})},
    VISITS: {"date": choice("2026-12-04"), "description": choice("revisión"), "pet": choice({"id": 1})},
}


def correlation_of(states=STATES, bodies=BODIES):
    return build_correlation({"states": states}, bodies)


# --- El mapa de correlación ---

def test_petclinic_visit_links_its_nested_pet_to_the_pet_creator():
    corr = correlation_of()
    assert corr["nested_body_resources"] == {
        VISITS: {"pet": {"key": "id", "resources": ["/api/owners/{ownerId}/pets"]}},
    }
    # La ruta de la mascota sigue cogiendo el dueño, y nada niado pasa al mapa de primer nivel
    assert corr["path_resources"][PETS] == {"ownerId": "/api/owners"}
    assert corr["body_resources"] == {}


def test_nested_object_without_a_creator_stays_unlinked():
    """"type": {"id": 1} no lo crea ningún POST: se queda como lo hace payloads.py."""
    corr = correlation_of()
    assert "type" not in corr["nested_body_resources"].get(PETS, {})


def test_negative_without_the_pet_creator_nothing_is_nested():
    corr = correlation_of([OWNERS, VISITS], {OWNERS: BODIES[OWNERS], VISITS: BODIES[VISITS]})
    assert corr["nested_body_resources"] == {}


def test_negative_a_field_that_is_not_an_object_is_not_nested():
    """"pet": "Leo" (texto) o un campo que a veces es objeto y a veces no: no es una referencia."""
    for spec in (choice("Leo"), {"type": "choice", "values": [[{"id": 1}, 0.5], ["Leo", 0.5]], "presence": 1.0},
                 {"type": "number", "min": 1, "max": 3, "decimals": 0, "presence": 1.0}):
        corr = correlation_of(STATES, {**BODIES, VISITS: {"pet": spec}})
        assert corr["nested_body_resources"] == {}, spec


def test_top_level_id_fields_work_as_before():
    """Los «…Id» del primer nivel siguen en body_resources, y no se repiten como niados."""
    bodies = {**BODIES, VISITS: {"petId": choice(1), "owner": choice({"id": 1})}}
    corr = correlation_of(STATES, bodies)
    assert corr["body_resources"] == {VISITS: {"petId": "/api/owners/{ownerId}/pets"}}
    assert corr["nested_body_resources"] == {VISITS: {"owner": {"key": "id", "resources": ["/api/owners"]}}}


def test_nested_key_is_the_inner_id_field():
    """Si el objeto no lleva "id" pero sí un único «…Id», el id va en esa clave."""
    corr = correlation_of(STATES, {**BODIES, VISITS: {"pet": choice({"petId": 1, "name": "Leo"})}})
    assert corr["nested_body_resources"][VISITS]["pet"]["key"] == "petId"


def test_two_creators_of_the_same_resource_are_both_linked():
    """Verificador: con POST /api/pets y POST /api/owners/{ownerId}/pets, la visita no enlazaba nada."""
    states = [OWNERS, "POST /api/pets", PETS, VISITS]
    corr = build_correlation({"states": states}, BODIES)
    assert corr["nested_body_resources"][VISITS] == {
        "pet": {"key": "id", "resources": ["/api/owners/{ownerId}/pets", "/api/pets"]}}


def test_only_the_exact_resource_name_is_nested():
    """Verificador: "carpet" acababa en "pet" y se llevaba el id de la mascota; "lineItem", el de /api/items."""
    states = ["POST /api/pets", "POST /api/items", "POST /api/rooms"]
    bodies = {"POST /api/rooms": {"carpet": choice({"id": 3, "color": "red"}), "lineItem": choice({"id": 1})}}
    assert build_correlation({"states": states}, bodies)["nested_body_resources"] == {}


def test_an_object_without_an_id_is_not_a_reference():
    """Verificador: "address": {"street", "city"} recibía un "id" nuevo; con dos «…Id» y ningún "id", tampoco."""
    states = [OWNERS, "POST /api/addresses", "POST /api/rooms"]
    bodies = {OWNERS: {"address": choice({"street": "Main", "city": "BCN"})},
              "POST /api/rooms": {"owner": choice({"petId": 1, "ownerId": 2})}}
    assert build_correlation({"states": states}, bodies)["nested_body_resources"] == {}


def test_a_post_does_not_reference_what_it_creates():
    corr = correlation_of(STATES, {**BODIES, PETS: {"pet": choice({"id": 1})}})
    assert PETS not in corr["nested_body_resources"]


# --- Groovy de verdad, sin JMeter ---

JMETER = jmeter_binary()
needs_groovy = pytest.mark.skipif(not JMETER.exists() or shutil.which("java") is None,
                                  reason=f"no hay JMeter en {JMETER} (su Groovy) o no hay java")
FIRST = "Elegir primera petición"
NEXT = "Elegir siguiente petición (Markov)"

# Hace de JMeter con «Elegir primera petición» y «Elegir siguiente petición»: N visitas en un hilo. Cada
# petición «se envía» respondiendo 200 con el id que toca a su estado (args[2]); se guarda el body enviado.
WALK = r"""
import groovy.json.JsonOutput
import groovy.json.JsonSlurper
import org.apache.jmeter.samplers.SampleResult
import org.apache.jmeter.threads.JMeterContextService
import org.apache.jmeter.threads.JMeterVariables

def dir = new File(args[0])
int sessions = args[1] as int
def responses = new JsonSlurper().parseText(args[2])
def shell = new GroovyShell()
def scripts = ["start", "next"].collectEntries { [(it): shell.parse(new File(dir, it + ".groovy").getText("UTF-8"))] }
def vars = new JMeterVariables()
def props = new Properties()
def prev = new SampleResult()
prev.setSuccessful(true)
prev.setResponseCode("200")
def log = new Expando()
log.warn = { String message -> }
log.info = { String message -> }
def run = { name ->
    def script = scripts[name]
    script.setBinding(new Binding([vars: vars, props: props, prev: prev, log: log,
                                   ctx: JMeterContextService.getContext()]))
    script.run()
}
// Estado global de la prueba antes de la primera visita (ids creados por otros hilos): args[3]
def available = new JsonSlurper().parseText(args[3])
def deleted = new JsonSlurper().parseText(args[4])
[[available, "stormAvailableIds"], [deleted, "stormDeletedIds"]].each { pair ->
    if (pair[0]) {
        def shared = new java.util.concurrent.ConcurrentHashMap()
        pair[0].each { resource, list ->
            def set = java.util.concurrent.ConcurrentHashMap.newKeySet()
            set.addAll(list)
            shared[resource] = set
        }
        props.put(pair[1], shared)
    }
}
new File(dir, "walks.jsonl").withWriter("UTF-8") { out ->
    sessions.times {
        run("start")
        def steps = []
        while (vars.get("stormState") != "END" && vars.get("stormSkipRequest") != "true") {
            def state = vars.get("stormState")
            steps << [state: state, ownerId: vars.get("ownerId"), body: vars.get("stormBody")]
            prev.setResponseData(JsonOutput.toJson([id: responses[state] ?: 99]), "UTF-8")
            run("next")
        }
        out << JsonOutput.toJson([steps: steps]) << "\n"
    }
}
"""


def walk(tmp_path, model, bodies, sessions=50, responses=None, think_times=None, during_pause="",
         available=None, deleted=None):
    model = {"status_transitions": {}, "max_steps": 10, **model}
    plan = tmp_path / "plan.jmx"
    generate_jmx(model, think_times or {}, {"vusers": 1, "ramp_up_seconds": 1, "duration_seconds": 10}, str(plan),
                 bodies=bodies, correlation=build_correlation({"states": model["states"]}, bodies))
    scripts = {element.get("testname"): element.findtext("stringProp[@name='script']")
               for element in ET.parse(plan).getroot().iter() if element.tag.startswith("JSR223")}
    (tmp_path / "start.groovy").write_text(scripts[FIRST], encoding="utf-8")
    (tmp_path / "next.groovy").write_text(scripts[NEXT].replace("Thread.sleep(pauseMs)", during_pause), encoding="utf-8")
    (tmp_path / "walk.groovy").write_text(WALK, encoding="utf-8")
    lib = JMETER.parent.parent / "lib"
    result = subprocess.run(["java", "-cp", f"{lib}/*:{lib}/ext/ApacheJMeter_core.jar", "groovy.ui.GroovyMain",
                             str(tmp_path / "walk.groovy"), str(tmp_path), str(sessions),
                             json.dumps(responses or {OWNERS: 7, PETS: 12}),
                             json.dumps(available or {}), json.dumps(deleted or {})],
                            capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stdout + result.stderr
    walks = [json.loads(line) for line in (tmp_path / "walks.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(walks) == sessions
    return walks


CHAIN = {"states": STATES, "start": {OWNERS: 1.0},
         "transitions": {OWNERS: {PETS: 1.0}, PETS: {VISITS: 1.0}, VISITS: {END: 1.0}}}


@needs_groovy
def test_visit_carries_the_pet_created_in_the_session(tmp_path):
    """Dueño 7, mascota 12: POST /api/visits lleva "pet": {"id": 12}. El resto del body, como lo hace la Nerea."""
    for w in walk(tmp_path, CHAIN, BODIES):
        assert [step["state"] for step in w["steps"]] == STATES
        pets, visit = w["steps"][1], w["steps"][2]
        assert pets["ownerId"] == "7"
        assert json.loads(pets["body"])["type"] == {"id": 1, "name": "cat"}     # sin creador: no se toca
        assert json.loads(visit["body"]) == {"date": "2026-12-04", "description": "revisión", "pet": {"id": 12}}


@needs_groovy
def test_nested_field_is_created_when_the_body_lacks_it(tmp_path):
    """Si el body sale sin el campo (presence < 1), se crea como {"id": 12}."""
    bodies = {**BODIES, VISITS: {**BODIES[VISITS], "pet": {**choice({"id": 1}), "presence": 0.0}}}
    for w in walk(tmp_path, CHAIN, bodies, sessions=20):
        assert json.loads(w["steps"][2]["body"])["pet"] == {"id": 12}


@needs_groovy
def test_without_a_pet_in_the_session_the_visit_takes_an_available_one(tmp_path):
    """T-B7b: la sesión no tiene mascota, pero otro hilo ha creado la 33 (stormAvailableIds): la visita
    lleva "pet": {"id": 33}, como número, y no el id fijo de payloads.py."""
    model = {**CHAIN, "start": {VISITS: 1.0}}
    walks = walk(tmp_path, model, BODIES, sessions=20, available={PET_RESOURCE: ["33"]})
    for w in walks:
        assert [step["state"] for step in w["steps"]] == [VISITS]
        assert json.loads(w["steps"][0]["body"]) == {"date": "2026-12-04", "description": "revisión",
                                                     "pet": {"id": 33}}


@needs_groovy
def test_the_session_pet_wins_over_an_available_one(tmp_path):
    """T-B7b: con la mascota 33 de otro hilo disponible, una sesión que crea la 12 la sigue usando."""
    for w in walk(tmp_path, CHAIN, BODIES, sessions=20, available={PET_RESOURCE: ["33"]}):
        assert json.loads(w["steps"][2]["body"])["pet"] == {"id": 12}


@needs_groovy
def test_a_deleted_available_pet_is_not_used(tmp_path):
    """T-B7b: de las disponibles, nunca la eliminada (33). Con los dos creadores de mascotas, las disponibles
    de los dos cuentan: salen la 34 y la 40, y nunca la 33."""
    both = {"states": ["POST /api/pets", *STATES], "start": {VISITS: 1.0}, "transitions": {VISITS: {END: 1.0}}}
    bodies = {**BODIES, "POST /api/pets": BODIES[PETS]}
    walks = walk(tmp_path, both, bodies, sessions=60, available={PET_RESOURCE: ["33", "34"], "/api/pets": ["40"]},
                 deleted={PET_RESOURCE: ["33"]})
    sent = {json.loads(w["steps"][0]["body"])["pet"]["id"] for w in walks}
    assert sent == {34, 40}


@needs_groovy
def test_negative_without_any_pet_the_visit_is_skipped_not_the_session(tmp_path):
    """T-B7b: ni la sesión ni otro hilo tienen mascota: la visita no se envía nunca (ni con el id fijo 1);
    se salta la petición y la visita sigue con otra (el comportamiento del T-B6)."""
    model = {**CHAIN, "start": {OWNERS: 0.5, VISITS: 0.5}, "transitions": {OWNERS: {END: 1.0}, VISITS: {END: 1.0}}}
    walks = walk(tmp_path, model, BODIES, sessions=50)
    for w in walks:
        assert [step["state"] for step in w["steps"]] == [OWNERS]
    # Solo la visita como inicio: se salta MAX_SKIPPED veces y se acaba la visita sin enviar nada
    walks = walk(tmp_path, {**model, "start": {VISITS: 1.0}}, BODIES, sessions=5)
    assert all(w["steps"] == [] for w in walks)


@needs_groovy
def test_negative_a_deleted_pet_is_not_put_in_the_visit(tmp_path):
    """Verificador (T-B7) y T-B7b: otro hilo borra la mascota 12 mientras se espera antes de la visita, y no
    hay otra disponible. La visita no se envía: ni con el id eliminado ni con el id fijo 1 de payloads.py."""
    deleted = ('deletedIds.computeIfAbsent("/api/owners/{ownerId}/pets") '
               '{ java.util.concurrent.ConcurrentHashMap.newKeySet() }.add("12")')
    walks = walk(tmp_path, CHAIN, BODIES, sessions=10, think_times={PETS: {VISITS: [1]}}, during_pause=deleted)
    for w in walks:
        assert [step["state"] for step in w["steps"]] == [OWNERS, PETS]


@needs_groovy
def test_with_two_pet_creators_the_visit_takes_the_one_the_session_made(tmp_path):
    """Dos creadores de mascotas: la visita lleva la que ha creado la sesión, por un camino o por el otro."""
    both = [OWNERS, "POST /api/pets", PETS, VISITS]
    model = {"states": both, "start": {OWNERS: 1.0},
             "transitions": {OWNERS: {"POST /api/pets": 0.5, PETS: 0.5}, "POST /api/pets": {VISITS: 1.0},
                             PETS: {VISITS: 1.0}, VISITS: {END: 1.0}}}
    bodies = {**BODIES, "POST /api/pets": BODIES[PETS]}
    walks = walk(tmp_path, model, bodies, sessions=60, responses={OWNERS: 7, PETS: 12, "POST /api/pets": 21})
    seen = set()
    for w in walks:
        made = w["steps"][1]["state"]
        expected = 12 if made == PETS else 21
        assert json.loads(w["steps"][2]["body"])["pet"] == {"id": expected}
        seen.add(made)
    assert seen == {PETS, "POST /api/pets"}
