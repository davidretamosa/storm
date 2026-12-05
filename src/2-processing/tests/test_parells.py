"""T-B8: en una ruta con padre e hijo (/api/owners/{ownerId}/pets/{petId}) el padre es el del hijo.

El verificador del bloque borrado lo refutó sobre f5798e6: pickPathParams llenaba cada {param} por separado (el
owner, el último de la sesión; el pet, uno de la sesión o de otro hilo). Si el pet no era de ese owner, la app
daba 404, el #4 daba el pet por borrado (aunque seguía vivo), el #5 veía al owner sin hijos, y el DELETE del
owner daba 500 por la FK. Ahora se elige primero el hijo y el padre es el que el hijo tiene apuntado en el
registro compartido stormParentOf (también los hijos de otros hilos).

Son los arneses del verificador (det_mismatch.py y det_cross.py) convertidos en tests: corren los scripts del
plan con el Groovy de JMeter, sin lanzar JMeter, contra una PetClinic simulada con la FK (500 al borrar un
owner con pets). Cada hilo sigue una secuencia forzada: antes de cada «next» se cambia la transición del
estado actual por la petición siguiente de la secuencia.
"""
import json
import shutil
import subprocess
import xml.etree.ElementTree as ET
from collections import Counter

import pytest

from bench.jmeter import jmeter_binary
from jmx_generator.generator import generate_jmx
from traffic_model.correlation import build_correlation
from traffic_model.markov import END

OWNERS = "POST /api/owners"
PETS = "POST /api/owners/{ownerId}/pets"
OWNER_PET = "GET /api/owners/{ownerId}/pets/{petId}"
DEL_OWNER = "DELETE /api/owners/{ownerId}"
DEL_PET = "DELETE /api/pets/{petId}"
STATES = [OWNERS, PETS, OWNER_PET, DEL_OWNER, DEL_PET]

JMETER = jmeter_binary()
needs_groovy = pytest.mark.skipif(not JMETER.exists() or shutil.which("java") is None,
                                  reason=f"no hay JMeter en {JMETER} (su Groovy) o no hay java")

# Hilos con sus propias variables y los mismos props. args[1]: {hilo: [secuencia tras la primera petición]};
# args[2]: el orden de los envíos (una lista de hilos). Cada envío manda la petición actual del hilo a la
# PetClinic simulada y llama a «next». Escribe una línea JSON por petición enviada.
WALK = r"""
import groovy.json.*
import org.apache.jmeter.samplers.SampleResult
import org.apache.jmeter.threads.*

def dir = new File(args[0])
def seqs = new JsonSlurper().parseText(args[1])
def sends = new JsonSlurper().parseText(args[2])
def forced = new JsonSlurper().parseText(args[3])   // {"estado": código}: se responde ese código sin tocar la app
def shell = new GroovyShell()
def scripts = ["start", "next"].collectEntries { [(it): shell.parse(new File(dir, it + ".groovy").getText("UTF-8"))] }
def props = new Properties()
def log = new Expando(); log.warn = { String m -> }; log.info = { String m -> }
def T = seqs.collectEntries { name, seq -> [(name): [vars: new JMeterVariables(), prev: new SampleResult(), seq: new ArrayList(seq)]] }
def run = { t, n ->
    def s = scripts[n]
    s.setBinding(new Binding([vars: T[t].vars, props: props, prev: T[t].prev, log: log, ctx: JMeterContextService.getContext()]))
    s.run()
}
def owners = [:], pets = [:]
int nextId = 100
def out = new File(dir, "sent.jsonl").newWriter("UTF-8")
def send = { t ->
    def vars = T[t].vars
    def st = vars.get("stormState")
    if (st == "END" || vars.get("stormSkipRequest") == "true") {
        return
    }
    def o = vars.get("ownerId"), p = vars.get("petId")
    def code = "200", resp = [:]
    if (forced[st]) { code = forced[st] }
    else if (st == "POST /api/owners") { def id = nextId++; owners[id] = true; code = "201"; resp = [id: id] }
    else if (st == "POST /api/owners/{ownerId}/pets") {
        if (owners[o as int]) { def id = nextId++; pets[id] = o as int; code = "201"; resp = [id: id] } else { code = "404" }
    }
    else if (st == "GET /api/owners/{ownerId}/pets/{petId}") { code = (pets[p as int] == (o as int)) ? "200" : "404" }
    else if (st == "DELETE /api/owners/{ownerId}") {
        def oi = o as int
        if (!owners[oi]) { code = "404" } else if (pets.any { it.value == oi }) { code = "500" } else { owners.remove(oi); code = "204" }
    }
    else if (st == "DELETE /api/pets/{petId}") { code = pets.remove(p as int) != null ? "204" : "404" }
    else if (st.startsWith("POST ")) { def id = nextId++; code = "201"; resp = [id: id] }   // otro POST: crea algo
    def params = [:]
    def matcher = st =~ /\{(\w+)\}/
    while (matcher.find()) { params[matcher.group(1)] = vars.get(matcher.group(1)) }
    out << JsonOutput.toJson([thread: t, state: st, ownerId: st.contains("{ownerId}") ? o : null,
                              petId: st.contains("{petId}") ? p : null, params: params, code: code]) << "\n"
    T[t].prev.setResponseCode(code)
    T[t].prev.setSuccessful(code.startsWith("2"))
    T[t].prev.setResponseData(JsonOutput.toJson(resp), "UTF-8")
    def model = vars.getObject("stormModel")
    model.transitions[st] = [(T[t].seq ? T[t].seq.remove(0) : "END"): 1.0]
    run(t, "next")
}
T.keySet().each { run(it, "start") }
sends.each { send(it) }
out.close()
new File(dir, "parents.json").text = JsonOutput.toJson(props.get("stormParentOf") ?: [:])
"""


def run(tmp_path, seqs, sends, forced=None, states=STATES, path_params=None):
    corr = build_correlation({"states": states}, {})
    # Cada hilo tiene su propio modelo (stormModel es por hilo): la secuencia se fuerza cambiando sus transiciones
    model = {"states": states, "start": {OWNERS: 1.0}, "transitions": {s: {END: 1.0} for s in states},
             "status_transitions": {}, "max_steps": 50}
    plan = tmp_path / "plan.jmx"
    generate_jmx(model, {}, {"vusers": 1, "ramp_up_seconds": 1, "duration_seconds": 10}, str(plan),
                 path_params=path_params or {}, bodies={}, correlation=corr)
    scripts = {e.get("testname"): e.findtext("stringProp[@name='script']")
               for e in ET.parse(plan).getroot().iter() if e.tag.startswith("JSR223")}
    (tmp_path / "start.groovy").write_text(scripts["Elegir primera petición"], encoding="utf-8")
    (tmp_path / "next.groovy").write_text(scripts["Elegir siguiente petición (Markov)"], encoding="utf-8")
    (tmp_path / "walk.groovy").write_text(WALK, encoding="utf-8")
    lib = JMETER.parent.parent / "lib"
    result = subprocess.run(["java", "-cp", f"{lib}/*:{lib}/ext/ApacheJMeter_core.jar", "groovy.ui.GroovyMain",
                             str(tmp_path / "walk.groovy"), str(tmp_path), json.dumps(seqs), json.dumps(sends),
                             json.dumps(forced or {})],
                            capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stdout + result.stderr
    return [json.loads(line) for line in (tmp_path / "sent.jsonl").read_text(encoding="utf-8").splitlines()]


def codes(sent):
    return Counter((s["state"], s["code"]) for s in sent)


@needs_groovy
def test_one_session_owner_pet_owner_then_get_the_pair(tmp_path):
    """det_mismatch: owner 100, pet 101 (del 100), owner 102, GET del par, DELETE owner ×2, DELETE pet.
    El GET lleva owner 100 (el del pet), no el 102: 200. El DELETE borra el 102 (sin pets) y nunca el 100
    con su pet vivo: 0 × 500."""
    sent = run(tmp_path, {"A": [PETS, OWNERS, OWNER_PET, DEL_OWNER, DEL_OWNER, DEL_PET]}, ["A"] * 7)
    get = [s for s in sent if s["state"] == OWNER_PET]
    assert [(g["thread"], g["ownerId"], g["petId"], g["code"]) for g in get] == [("A", "100", "101", "200")]
    assert codes(sent)[(OWNER_PET, "404")] == 0
    assert codes(sent)[(DEL_OWNER, "500")] == 0
    assert [s["ownerId"] for s in sent if s["state"] == DEL_OWNER and s["code"] == "204"] == ["102"]


@needs_groovy
def test_another_thread_takes_the_owner_of_the_pet(tmp_path):
    """det_cross: el hilo A crea el owner 100 y el pet 101; el hilo B crea el owner 102 y hace el GET del par
    con el pet de A (no tiene ninguno). El owner es el 100 (stormParentOf, el de A), no el 102: 200, y el pet
    no queda por borrado. Después A no borra el owner 100 con su pet vivo: 0 × 500."""
    sent = run(tmp_path,
               {"A": [PETS, OWNERS, DEL_OWNER, DEL_OWNER, DEL_PET], "B": [OWNER_PET]},
               ["A", "A", "B", "B", "A", "A", "A", "A"])
    get = [s for s in sent if s["state"] == OWNER_PET]
    assert [(g["thread"], g["ownerId"], g["petId"], g["code"]) for g in get] == [("B", "100", "101", "200")]
    assert codes(sent)[(DEL_OWNER, "500")] == 0
    assert (DEL_OWNER, "204") in codes(sent)


@needs_groovy
def test_negative_a_child_whose_parent_is_deleted_is_not_used(tmp_path):
    """Owner 100 y pet 101; un 404 en GET /api/owners/{ownerId} da el owner 100 por eliminado (#4) con el pet
    vivo. El pet 101 ya no se usa en el GET del par (su padre está eliminado) y no hay otro: se salta."""
    get_owner = "GET /api/owners/{ownerId}"
    sent = run(tmp_path, {"A": [PETS, get_owner, OWNER_PET]}, ["A"] * 4, forced={get_owner: "404"},
               states=STATES + [get_owner])
    assert [s["state"] for s in sent] == [OWNERS, PETS, get_owner]


@needs_groovy
def test_negative_without_a_pet_the_get_of_the_pair_is_skipped(tmp_path):
    """Sin ningún pet (ni de la sesión ni de otro hilo) el GET del par no se envía, como antes (T-B6)."""
    sent = run(tmp_path, {"A": [OWNER_PET]}, ["A"] * 2)
    assert [s["state"] for s in sent] == [OWNERS]


@needs_groovy
def test_negative_a_post_under_a_child_whose_parent_is_deleted_is_skipped(tmp_path):
    """POST /api/owners/{ownerId}/pets/{petId}/visits (crea una visita bajo el pet): el pet de la sesión tiene
    el owner 100 apuntado, que un 404 ha dado por eliminado. Ese pet no se usa y, sin otro, se salta."""
    get_owner = "GET /api/owners/{ownerId}"
    visits = "POST /api/owners/{ownerId}/pets/{petId}/visits"
    sent = run(tmp_path, {"A": [PETS, get_owner, visits]}, ["A"] * 4, forced={get_owner: "404"},
               states=STATES + [get_owner, visits])
    assert [s["state"] for s in sent] == [OWNERS, PETS, get_owner]
    # Control: sin el 404, la visita sale con el owner del pet
    sent = run(tmp_path, {"A": [PETS, get_owner, visits]}, ["A"] * 4, states=STATES + [get_owner, visits])
    assert [(s["state"], s["ownerId"], s["petId"]) for s in sent][-1] == (visits, "100", "101")


@needs_groovy
def test_three_levels_the_parent_of_the_parent_comes_from_the_middle_child(tmp_path):
    """C1 del verificador: la visita 102 se crea con POST /api/pets/{petId}/visits (solo lleva el pet 101, no el
    owner). En GET /api/owners/{ownerId}/pets/{petId}/visits/{visitId} la visita pone el pet 101, y el pet pone
    su owner (100), no el último de la sesión (103)."""
    flat_visits = "POST /api/pets/{petId}/visits"
    deep_get = "GET /api/owners/{ownerId}/pets/{petId}/visits/{visitId}"
    sent = run(tmp_path, {"A": [PETS, flat_visits, OWNERS, deep_get]}, ["A"] * 5,
               states=STATES + [flat_visits, deep_get])
    assert [s["state"] for s in sent] == [OWNERS, PETS, flat_visits, OWNERS, deep_get]
    assert sent[-1]["params"] == {"ownerId": "100", "petId": "101", "visitId": "102"}


VISITS_UNDER = "POST /api/owners/{ownerId}/pets/{petId}/visits"


@needs_groovy
def test_a_log_id_that_is_a_live_child_of_another_thread_is_not_used(tmp_path):
    """C9 (verificador del T-B8 y de la central): el petId de POST /api/owners/{ownerId}/pets/{petId}/visits
    sale de los logs (101) y coincide con el pet vivo 101 del hilo A. Antes salía con el owner de B (102) o de A:
    un par mal emparejado, 404, el #4 daba el pet 101 por borrado y A borraba su owner con el pet vivo (500).
    Ahora ese id no se usa y, sin otro, la petición se salta."""
    sent = run(tmp_path, {"A": [PETS], "B": [VISITS_UNDER]}, ["A", "A", "B", "B"],
               states=STATES + [VISITS_UNDER], path_params={VISITS_UNDER: {"petId": [[101, 1.0]]}})
    assert [(s["thread"], s["state"]) for s in sent] == [("A", OWNERS), ("A", PETS), ("B", OWNERS)]


@needs_groovy
def test_a_child_from_the_logs_takes_its_parent_from_the_logs(tmp_path):
    """Si el pet sale de los logs (900, no lo ha creado nadie), el owner también sale de los logs (800), no de la
    sesión (100): el owner de la sesión no tiene pets de los logs."""
    sent = run(tmp_path, {"A": [VISITS_UNDER]}, ["A"] * 2, states=STATES + [VISITS_UNDER],
               path_params={VISITS_UNDER: {"petId": [[900, 1.0]], "ownerId": [[800, 1.0]]}})
    assert [(s["state"], s["params"]) for s in sent] == [
        (OWNERS, {}), (VISITS_UNDER, {"ownerId": "800", "petId": "900"})]


@needs_groovy
def test_negative_a_child_from_the_logs_without_a_parent_in_the_logs_is_skipped(tmp_path):
    """El pet de los logs (900) sin ningún owner en los logs: no se usa el owner de la sesión; se salta."""
    sent = run(tmp_path, {"A": [VISITS_UNDER]}, ["A"] * 2, states=STATES + [VISITS_UNDER],
               path_params={VISITS_UNDER: {"petId": [[900, 1.0]]}})
    assert [s["state"] for s in sent] == [OWNERS]


@needs_groovy
def test_negative_the_own_pet_still_goes_with_its_owner(tmp_path):
    """Control: con un pet de la sesión (101, del owner 100) la visita sale con ese par, aunque los logs traigan
    otros (900 y 800)."""
    sent = run(tmp_path, {"A": [PETS, VISITS_UNDER]}, ["A"] * 3, states=STATES + [VISITS_UNDER],
               path_params={VISITS_UNDER: {"petId": [[900, 1.0]], "ownerId": [[800, 1.0]]}})
    assert sent[-1]["state"] == VISITS_UNDER and sent[-1]["params"] == {"ownerId": "100", "petId": "101"}


def _parents(tmp_path):
    return json.loads((tmp_path / "parents.json").read_text(encoding="utf-8"))


@needs_groovy
def test_the_parent_registry_forgets_a_deleted_child(tmp_path):
    """Addenda 1 (memoria): stormParentOf no crece sin fin. Al borrar el pet (DELETE 204) sale del registro,
    igual que de stormAvailableIds."""
    sent = run(tmp_path, {"A": [PETS, DEL_PET]}, ["A"] * 3)
    assert [s["state"] for s in sent] == [OWNERS, PETS, DEL_PET]
    assert _parents(tmp_path) == {"/api/owners/{ownerId}/pets": {}}


@needs_groovy
def test_the_parent_registry_forgets_a_child_after_a_404(tmp_path):
    """Y si el pet da 404 (#4: ya no existe), también sale del registro."""
    sent = run(tmp_path, {"A": [PETS, OWNER_PET]}, ["A"] * 3, forced={OWNER_PET: "404"})
    assert [s["state"] for s in sent] == [OWNERS, PETS, OWNER_PET]
    assert _parents(tmp_path) == {"/api/owners/{ownerId}/pets": {}}


@needs_groovy
def test_the_parent_registry_stays_bounded_over_many_children(tmp_path):
    """20 hilos × 10 vueltas de crear y borrar un pet: el registro acaba vacío (antes, 200 entradas; ~320 bytes
    cada una, ~320 MB por millón de hijos, scratchpad/v2/atk/mem.groovy del verificador)."""
    seq = [PETS, DEL_PET] * 10
    threads = {f"T{i}": list(seq) for i in range(20)}
    sends = [name for name in threads for _ in range(len(seq) + 1)]
    sent = run(tmp_path, threads, sends)
    assert sum(1 for s in sent if s["state"] == DEL_PET and s["code"] == "204") == 200
    assert _parents(tmp_path) == {"/api/owners/{ownerId}/pets": {}}


@needs_groovy
def test_a_colliding_log_id_is_not_used_even_with_an_owner_in_the_logs(tmp_path):
    """Como el C9, pero con un owner en los logs (800): la regla «el padre del hijo de los logs sale de los logs»
    sí encontraría pareja (800, 101), mal emparejada con el pet vivo 101 de A (404, el #4 lo marcaría y A daría
    500 al borrar su owner). El filtro de colisión no deja usar el 101: se salta (mutante m3 del verificador)."""
    sent = run(tmp_path, {"A": [PETS], "B": [VISITS_UNDER]}, ["A", "A", "B", "B"],
               states=STATES + [VISITS_UNDER],
               path_params={VISITS_UNDER: {"petId": [[101, 1.0]], "ownerId": [[800, 1.0]]}})
    assert [(s["thread"], s["state"]) for s in sent] == [("A", OWNERS), ("A", PETS), ("B", OWNERS)]
