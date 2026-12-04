"""#4 (T-B4): un 404 en una petición con {param} también da el id de la ruta por eliminado.

A PetClinic se borra un dueño (DELETE /api/owners/{ownerId}) y después se le siguen añadiendo mascotas: 404.
Con este cambio, el 404 hace lo mismo que un DELETE con 200/204: cada id de la ruta enlazado con un recurso
(path_resources) pasa a stormDeletedIds y sale de stormAvailableIds, y si era el id de la sesión
(stormIds) también sale de ahí. Los tests corren los scripts del plan con el Groovy de JMeter, sin lanzar
JMeter (como test_origen.py y test_niats.py).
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
OWNER = "GET /api/owners/{ownerId}"
LIST = "GET /api/owners"

JMETER = jmeter_binary()
needs_groovy = pytest.mark.skipif(not JMETER.exists() or shutil.which("java") is None,
                                  reason=f"no hay JMeter en {JMETER} (su Groovy) o no hay java")
FIRST = "Elegir primera petición"
NEXT = "Elegir siguiente petición (Markov)"

# Hace de JMeter con «Elegir primera petición» y «Elegir siguiente petición»: N visitas en un hilo, con los
# mismos props (el registro compartido de eliminados) para todas. Cada petición «se envía» y responde el
# código de args[3] (por «estado», «estado ownerId» o «estado ownerId/petId»; 200 si no está) con el id de args[2] para su
# estado. De cada paso se guarda el estado, el ownerId y el código; de cada visita, al acabar, stormIds y
# los registros compartidos.
WALK = r"""
import groovy.json.JsonOutput
import groovy.json.JsonSlurper
import org.apache.jmeter.samplers.SampleResult
import org.apache.jmeter.threads.JMeterContextService
import org.apache.jmeter.threads.JMeterVariables

def dir = new File(args[0])
int sessions = args[1] as int
def responses = new JsonSlurper().parseText(args[2])
def codes = new JsonSlurper().parseText(args[3])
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
def registry = { name -> (props.get(name) ?: [:]).collectEntries { k, v -> [(k): v.toList().sort()] } }
new File(dir, "walks.jsonl").withWriter("UTF-8") { out ->
    sessions.times {
        run("start")
        def steps = []
        while (vars.get("stormState") != "END" && vars.get("stormSkipRequest") != "true") {
            def state = vars.get("stormState")
            def owner = state.contains("{ownerId}") ? vars.get("ownerId") : null
            def pet = state.contains("{petId}") ? vars.get("petId") : null
            def key = [owner, pet].findAll { it != null }.join("/")
            def code = codes[state + " " + key] ?: codes[state] ?: "200"
            steps << [state: state, ownerId: owner, petId: pet, code: code]
            prev.setResponseCode(code)
            prev.setSuccessful(code.startsWith("2"))
            prev.setResponseData(JsonOutput.toJson([id: responses[state] ?: 99]), "UTF-8")
            run("next")
        }
        out << JsonOutput.toJson([steps: steps, ids: vars.getObject("stormIds"),
                                  deleted: registry("stormDeletedIds"),
                                  available: registry("stormAvailableIds")]) << "\n"
    }
}
"""


def walk(tmp_path, model, sessions=30, responses=None, codes=None):
    model = {"status_transitions": {}, "max_steps": 10, **model}
    path_params = model.pop("path_params", {})
    plan = tmp_path / "plan.jmx"
    generate_jmx(model, {}, {"vusers": 1, "ramp_up_seconds": 1, "duration_seconds": 10}, str(plan),
                 path_params=path_params, bodies={},
                 correlation=build_correlation({"states": model["states"]}, {}))
    scripts = {element.get("testname"): element.findtext("stringProp[@name='script']")
               for element in ET.parse(plan).getroot().iter() if element.tag.startswith("JSR223")}
    (tmp_path / "start.groovy").write_text(scripts[FIRST], encoding="utf-8")
    (tmp_path / "next.groovy").write_text(scripts[NEXT], encoding="utf-8")
    (tmp_path / "walk.groovy").write_text(WALK, encoding="utf-8")
    lib = JMETER.parent.parent / "lib"
    result = subprocess.run(["java", "-cp", f"{lib}/*:{lib}/ext/ApacheJMeter_core.jar", "groovy.ui.GroovyMain",
                             str(tmp_path / "walk.groovy"), str(tmp_path), str(sessions),
                             json.dumps(responses or {OWNERS: 7}), json.dumps(codes or {})],
                            capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stdout + result.stderr
    walks = [json.loads(line) for line in (tmp_path / "walks.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(walks) == sessions
    return walks


def test_the_fixture_links_owner_id_to_the_owners_resource():
    """La correlación de la fixture: {ownerId} de las dos rutas va con /api/owners (lo que mira el 404)."""
    corr = build_correlation({"states": [OWNERS, PETS, OWNER, LIST]}, {})
    assert corr["path_resources"][PETS] == {"ownerId": "/api/owners"}
    assert corr["path_resources"][OWNER] == {"ownerId": "/api/owners"}
    assert LIST not in corr["path_resources"]


# Dueños aprendidos de los logs: el 7 y el 8. Añadir una mascota al 7 da 404; al 8, 200.
LEARNED = {"ownerId": [["7", 0.5], ["8", 0.5]]}
PETS_ONLY = {"states": [PETS], "start": {PETS: 1.0}, "transitions": {PETS: {PETS: 0.5, END: 0.5}},
             "path_params": {PETS: LEARNED}}


@needs_groovy
def test_after_a_404_the_owner_is_never_picked_again(tmp_path):
    """Encargo: tras un 404 en /api/owners/7/pets, el dueño 7 no se vuelve a elegir, ni en esta sesión ni en
    otra. El 8, que responde 200, se sigue eligiendo."""
    walks = walk(tmp_path, PETS_ONLY, sessions=40, codes={PETS + " 7": "404"})
    steps = [step for w in walks for step in w["steps"]]
    owners = [step["ownerId"] for step in steps]
    assert owners.count("7") == 1                        # el 404 es la única vez
    first = owners.index("7")
    assert set(owners[first + 1:]) == {"8"}              # después, en esta sesión y en las demás, solo el 8
    assert walks[-1]["deleted"] == {"/api/owners": ["7"]}


@needs_groovy
def test_negative_without_404_both_owners_keep_being_picked(tmp_path):
    """Prueba en negativo: si nadie responde 404, no se elimina nada y salen el 7 y el 8."""
    walks = walk(tmp_path, PETS_ONLY, sessions=40)
    owners = {step["ownerId"] for w in walks for step in w["steps"]}
    assert owners == {"7", "8"}
    assert walks[-1]["deleted"] == {}


# La sesión crea el dueño 7, le añade una mascota (404: otro hilo ya lo ha borrado) y después lo consulta.
CHAIN = {"states": [OWNERS, PETS, OWNER], "start": {OWNERS: 1.0},
         "transitions": {OWNERS: {PETS: 1.0}, PETS: {OWNER: 1.0}, OWNER: {END: 1.0}},
         "path_params": {OWNER: {"ownerId": [["8", 1.0]]}}}


@needs_groovy
def test_a_404_on_the_session_id_takes_it_out_of_the_session(tmp_path):
    """Encargo, punto 2: el 7 era el id de la sesión (stormIds). Tras el 404 sale de stormIds y de los
    disponibles, y la consulta siguiente ya no usa el 7 sino el dueño aprendido (8)."""
    walks = walk(tmp_path, CHAIN, sessions=1, codes={PETS: "404"})
    w = walks[0]
    assert [(s["state"], s["ownerId"], s["code"]) for s in w["steps"]] == [
        (OWNERS, None, "200"), (PETS, "7", "404"), (OWNER, "8", "200")]
    assert w["ids"] == {}                                # ni el dueño 7 ni la mascota (el 404 no crea nada)
    assert w["deleted"] == {"/api/owners": ["7"]}
    assert w["available"] == {"/api/owners": []}


@needs_groovy
def test_negative_with_200_the_session_keeps_its_owner(tmp_path):
    """Prueba en negativo de la anterior: sin 404, la consulta usa el dueño de la sesión (7)."""
    w = walk(tmp_path, CHAIN, sessions=1)[0]
    assert [(s["state"], s["ownerId"]) for s in w["steps"]] == [(OWNERS, None), (PETS, "7"), (OWNER, "7")]
    assert w["ids"]["/api/owners"] == 7
    assert w["deleted"] == {}
    assert w["available"]["/api/owners"] == ["7"]


@needs_groovy
def test_a_404_without_param_changes_nothing(tmp_path):
    """Encargo: un 404 en una petición sin {param} (GET /api/owners) no cambia nada: ni stormIds, ni los
    eliminados, ni los disponibles."""
    model = {"states": [OWNERS, LIST, OWNER], "start": {OWNERS: 1.0},
             "transitions": {OWNERS: {LIST: 1.0}, LIST: {OWNER: 1.0}, OWNER: {END: 1.0}}}
    w = walk(tmp_path, model, sessions=1, codes={LIST: "404"})[0]
    assert [(s["state"], s["ownerId"], s["code"]) for s in w["steps"]] == [
        (OWNERS, None, "200"), (LIST, None, "404"), (OWNER, "7", "200")]
    assert w["ids"] == {"/api/owners": 7}
    assert w["deleted"] == {}
    assert w["available"] == {"/api/owners": ["7"]}


@needs_groovy
def test_other_error_codes_do_not_delete(tmp_path):
    """Solo el 404: un 500, un 400, un 403 o un 410 en la misma ruta no dan el dueño por eliminado."""
    for code in ["500", "400", "403", "410"]:
        w = walk(tmp_path, CHAIN, sessions=1, codes={PETS: code})[0]
        assert [s["ownerId"] for s in w["steps"]] == [None, "7", "7"], code
        assert w["deleted"] == {}, code


# Rutas con dos ids (decisión de la central, opción A): el 404 es del ÚLTIMO {param}, el recurso al que va la
# petición. Dueños 7 y 8 y mascotas 1 y 2, aprendidos de los logs.
PET = "GET /api/owners/{ownerId}/pets/{petId}"
TWO = {"ownerId": [["7", 0.5], ["8", 0.5]], "petId": [["1", 0.5], ["2", 0.5]]}


def test_the_fixture_links_each_param_of_the_pet_route():
    corr = build_correlation({"states": [OWNERS, PETS, PET, OWNER]}, {})
    assert corr["path_resources"][PET] == {"ownerId": "/api/owners", "petId": "/api/owners/{ownerId}/pets"}


@needs_groovy
def test_a_404_of_the_child_does_not_touch_the_owner(tmp_path):
    """La mascota 2 no existe (404 con cualquier dueño); los dueños 7 y 8, sí. Solo se elimina la mascota 2:
    los dos dueños se siguen eligiendo y las visitas no se agotan (verificador: antes se borraba el dueño)."""
    model = {"states": [PET, OWNER], "start": {PET: 1.0},
             "transitions": {PET: {OWNER: 1.0}, OWNER: {END: 1.0}},
             "path_params": {PET: TWO, OWNER: {"ownerId": TWO["ownerId"]}}}
    walks = walk(tmp_path, model, sessions=40, codes={PET + " 7/2": "404", PET + " 8/2": "404"})
    assert walks[-1]["deleted"] == {"/api/owners/{ownerId}/pets": ["2"]}
    pets = [s["petId"] for w in walks for s in w["steps"] if s["state"] == PET]
    assert pets.count("2") == 1 and set(pets[pets.index("2") + 1:]) == {"1"}
    owners = {s["ownerId"] for w in walks for s in w["steps"]}
    assert owners == {"7", "8"}
    assert all(len(w["steps"]) == 2 for w in walks[-10:])      # el tráfico no se agota


@needs_groovy
def test_negative_a_404_of_the_parent_route_still_deletes_the_owner(tmp_path):
    """En la ruta de la mascota, un 404 nunca elimina al dueño, aunque sea el único con 404: solo la mascota.
    (El caso de PetClinic, POST /api/owners/{ownerId}/pets, donde el último {param} es el dueño, lo prueba
    test_after_a_404_the_owner_is_never_picked_again.)"""
    model = {"states": [PET], "start": {PET: 1.0}, "transitions": {PET: {PET: 0.5, END: 0.5}},
             "path_params": {PET: TWO}}
    walks = walk(tmp_path, model, sessions=40, codes={PET + " 7/1": "404"})
    assert walks[-1]["deleted"] == {"/api/owners/{ownerId}/pets": ["1"]}
    assert "/api/owners" not in walks[-1]["deleted"]


@needs_groovy
def test_a_404_whose_last_param_has_no_resource_changes_nothing(tmp_path):
    """Verificador (2a pasada): si nadie crea mascotas, {petId} no tiene recurso y solo {ownerId} está enlazado.
    Un 404 en la ruta de la mascota no elimina nada: no se busca otro {param} enlazado (sería el dueño)."""
    model = {"states": [OWNERS, PET, OWNER], "start": {OWNERS: 0.5, PET: 0.5},
             "transitions": {OWNERS: {PET: 1.0}, PET: {OWNER: 1.0}, OWNER: {END: 1.0}},
             "path_params": {PET: TWO, OWNER: {"ownerId": TWO["ownerId"]}}}
    assert build_correlation({"states": model["states"]}, {})["path_resources"][PET] == {"ownerId": "/api/owners"}
    walks = walk(tmp_path, model, sessions=20, codes={PET: "404"})
    assert any(s["state"] == PET and s["code"] == "404" for w in walks for s in w["steps"])
    assert walks[-1]["deleted"] == {}
    assert all(w["ids"] == {"/api/owners": 7} for w in walks if w["steps"][0]["state"] == OWNERS)
