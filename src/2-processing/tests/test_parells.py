"""T-B8: in a path with parent and child (/api/owners/{ownerId}/pets/{petId}) the parent is the child's.

The verifier of the deletion block refuted it on f5798e6: pickPathParams filled each {param} separately (the
owner, the last one of the session; the pet, one of the session or of another thread). If the pet did not belong to that owner, the app
gave 404, #4 took the pet as deleted (even though it was still alive), #5 saw the owner without children, and the DELETE of the
owner gave 500 because of the FK. Now the child is picked first and the parent is the one the child has recorded in the
shared registry stormParentOf (also the children of other threads).

They are the verifier's harnesses (det_mismatch.py and det_cross.py) turned into tests: they run the plan
scripts with JMeter's Groovy, without launching JMeter, against a simulated PetClinic with the FK (500 when deleting an
owner with pets). Each thread follows a forced sequence: before each «next» the transition of the
current state is changed to the next request of the sequence.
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
                                  reason=f"no JMeter at {JMETER} (its Groovy) or no java")

# Threads with their own variables and the same props. args[1]: {thread: [sequence after the first request]};
# args[2]: the order of the sends (a list of threads). Each send sends the thread's current request to the
# simulated PetClinic and calls «next». It writes one JSON line per request sent.
WALK = r"""
import groovy.json.*
import org.apache.jmeter.samplers.SampleResult
import org.apache.jmeter.threads.*

def dir = new File(args[0])
def seqs = new JsonSlurper().parseText(args[1])
def sends = new JsonSlurper().parseText(args[2])
def forced = new JsonSlurper().parseText(args[3])   // {"state": code}: that code is answered without touching the app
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
    else if (st.startsWith("POST ")) { def id = nextId++; code = "201"; resp = [id: id] }   // another POST: creates something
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
    # Each thread has its own model (stormModel is per thread): the sequence is forced by changing its transitions
    model = {"states": states, "start": {OWNERS: 1.0}, "transitions": {s: {END: 1.0} for s in states},
             "status_transitions": {}, "max_steps": 50}
    plan = tmp_path / "plan.jmx"
    generate_jmx(model, {}, {"vusers": 1, "ramp_up_seconds": 1, "duration_seconds": 10}, str(plan),
                 path_params=path_params or {}, bodies={}, correlation=corr)
    scripts = {e.get("testname"): e.findtext("stringProp[@name='script']")
               for e in ET.parse(plan).getroot().iter() if e.tag.startswith("JSR223")}
    (tmp_path / "start.groovy").write_text(scripts["Pick first request"], encoding="utf-8")
    (tmp_path / "next.groovy").write_text(scripts["Pick next request (Markov)"], encoding="utf-8")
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
    """det_mismatch: owner 100, pet 101 (of 100), owner 102, GET of the pair, DELETE owner ×2, DELETE pet.
    The GET carries owner 100 (the pet's), not 102: 200. The DELETE deletes 102 (without pets) and never 100
    with its pet alive: 0 × 500."""
    sent = run(tmp_path, {"A": [PETS, OWNERS, OWNER_PET, DEL_OWNER, DEL_OWNER, DEL_PET]}, ["A"] * 7)
    get = [s for s in sent if s["state"] == OWNER_PET]
    assert [(g["thread"], g["ownerId"], g["petId"], g["code"]) for g in get] == [("A", "100", "101", "200")]
    assert codes(sent)[(OWNER_PET, "404")] == 0
    assert codes(sent)[(DEL_OWNER, "500")] == 0
    assert [s["ownerId"] for s in sent if s["state"] == DEL_OWNER and s["code"] == "204"] == ["102"]


@needs_groovy
def test_another_thread_takes_the_owner_of_the_pet(tmp_path):
    """det_cross: thread A creates owner 100 and pet 101; thread B creates owner 102 and makes the GET of the pair
    with A's pet (it has none). The owner is 100 (stormParentOf, A's), not 102: 200, and the pet
    is not taken as deleted. Then A does not delete owner 100 with its pet alive: 0 × 500."""
    sent = run(tmp_path,
               {"A": [PETS, OWNERS, DEL_OWNER, DEL_OWNER, DEL_PET], "B": [OWNER_PET]},
               ["A", "A", "B", "B", "A", "A", "A", "A"])
    get = [s for s in sent if s["state"] == OWNER_PET]
    assert [(g["thread"], g["ownerId"], g["petId"], g["code"]) for g in get] == [("B", "100", "101", "200")]
    assert codes(sent)[(DEL_OWNER, "500")] == 0
    assert (DEL_OWNER, "204") in codes(sent)


@needs_groovy
def test_negative_a_child_whose_parent_is_deleted_is_not_used(tmp_path):
    """Owner 100 and pet 101; a 404 on GET /api/owners/{ownerId} takes owner 100 as deleted (#4) with the pet
    alive. Pet 101 is no longer used in the GET of the pair (its parent is deleted) and there is no other: it is skipped."""
    get_owner = "GET /api/owners/{ownerId}"
    sent = run(tmp_path, {"A": [PETS, get_owner, OWNER_PET]}, ["A"] * 4, forced={get_owner: "404"},
               states=STATES + [get_owner])
    assert [s["state"] for s in sent] == [OWNERS, PETS, get_owner]


@needs_groovy
def test_negative_without_a_pet_the_get_of_the_pair_is_skipped(tmp_path):
    """Without any pet (neither the session's nor another thread's) the GET of the pair is not sent, as before (T-B6)."""
    sent = run(tmp_path, {"A": [OWNER_PET]}, ["A"] * 2)
    assert [s["state"] for s in sent] == [OWNERS]


@needs_groovy
def test_negative_a_post_under_a_child_whose_parent_is_deleted_is_skipped(tmp_path):
    """POST /api/owners/{ownerId}/pets/{petId}/visits (creates a visit under the pet): the session's pet has
    owner 100 recorded, which a 404 has taken as deleted. That pet is not used and, without another, it is skipped."""
    get_owner = "GET /api/owners/{ownerId}"
    visits = "POST /api/owners/{ownerId}/pets/{petId}/visits"
    sent = run(tmp_path, {"A": [PETS, get_owner, visits]}, ["A"] * 4, forced={get_owner: "404"},
               states=STATES + [get_owner, visits])
    assert [s["state"] for s in sent] == [OWNERS, PETS, get_owner]
    # Control: without the 404, the visit goes out with the pet's owner
    sent = run(tmp_path, {"A": [PETS, get_owner, visits]}, ["A"] * 4, states=STATES + [get_owner, visits])
    assert [(s["state"], s["ownerId"], s["petId"]) for s in sent][-1] == (visits, "100", "101")


@needs_groovy
def test_three_levels_the_parent_of_the_parent_comes_from_the_middle_child(tmp_path):
    """C1 of the verifier: visit 102 is created with POST /api/pets/{petId}/visits (it only carries pet 101, not the
    owner). In GET /api/owners/{ownerId}/pets/{petId}/visits/{visitId} the visit sets pet 101, and the pet sets
    its owner (100), not the last one of the session (103)."""
    flat_visits = "POST /api/pets/{petId}/visits"
    deep_get = "GET /api/owners/{ownerId}/pets/{petId}/visits/{visitId}"
    sent = run(tmp_path, {"A": [PETS, flat_visits, OWNERS, deep_get]}, ["A"] * 5,
               states=STATES + [flat_visits, deep_get])
    assert [s["state"] for s in sent] == [OWNERS, PETS, flat_visits, OWNERS, deep_get]
    assert sent[-1]["params"] == {"ownerId": "100", "petId": "101", "visitId": "102"}


VISITS_UNDER = "POST /api/owners/{ownerId}/pets/{petId}/visits"


@needs_groovy
def test_a_log_id_that_is_a_live_child_of_another_thread_is_not_used(tmp_path):
    """C9 (verifier of T-B8 and of the hub): the petId of POST /api/owners/{ownerId}/pets/{petId}/visits
    comes from the logs (101) and matches thread A's live pet 101. Before, it went out with B's owner (102) or A's:
    a mismatched pair, 404, #4 took pet 101 as deleted and A deleted its owner with the pet alive (500).
    Now that id is not used and, without another, the request is skipped."""
    sent = run(tmp_path, {"A": [PETS], "B": [VISITS_UNDER]}, ["A", "A", "B", "B"],
               states=STATES + [VISITS_UNDER], path_params={VISITS_UNDER: {"petId": [[101, 1.0]]}})
    assert [(s["thread"], s["state"]) for s in sent] == [("A", OWNERS), ("A", PETS), ("B", OWNERS)]


@needs_groovy
def test_a_child_from_the_logs_takes_its_parent_from_the_logs(tmp_path):
    """If the pet comes from the logs (900, nobody has created it), the owner also comes from the logs (800), not from the
    session (100): the session's owner has no pets from the logs."""
    sent = run(tmp_path, {"A": [VISITS_UNDER]}, ["A"] * 2, states=STATES + [VISITS_UNDER],
               path_params={VISITS_UNDER: {"petId": [[900, 1.0]], "ownerId": [[800, 1.0]]}})
    assert [(s["state"], s["params"]) for s in sent] == [
        (OWNERS, {}), (VISITS_UNDER, {"ownerId": "800", "petId": "900"})]


@needs_groovy
def test_negative_a_child_from_the_logs_without_a_parent_in_the_logs_is_skipped(tmp_path):
    """The pet from the logs (900) without any owner in the logs: the session's owner is not used; it is skipped."""
    sent = run(tmp_path, {"A": [VISITS_UNDER]}, ["A"] * 2, states=STATES + [VISITS_UNDER],
               path_params={VISITS_UNDER: {"petId": [[900, 1.0]]}})
    assert [s["state"] for s in sent] == [OWNERS]


@needs_groovy
def test_negative_the_own_pet_still_goes_with_its_owner(tmp_path):
    """Control: with a pet of the session (101, of owner 100) the visit goes out with that pair, even if the logs carry
    others (900 and 800)."""
    sent = run(tmp_path, {"A": [PETS, VISITS_UNDER]}, ["A"] * 3, states=STATES + [VISITS_UNDER],
               path_params={VISITS_UNDER: {"petId": [[900, 1.0]], "ownerId": [[800, 1.0]]}})
    assert sent[-1]["state"] == VISITS_UNDER and sent[-1]["params"] == {"ownerId": "100", "petId": "101"}


def _parents(tmp_path):
    return json.loads((tmp_path / "parents.json").read_text(encoding="utf-8"))


@needs_groovy
def test_the_parent_registry_forgets_a_deleted_child(tmp_path):
    """Addenda 1 (memory): stormParentOf does not grow forever. When the pet is deleted (DELETE 204) it leaves the registry,
    as it leaves stormAvailableIds."""
    sent = run(tmp_path, {"A": [PETS, DEL_PET]}, ["A"] * 3)
    assert [s["state"] for s in sent] == [OWNERS, PETS, DEL_PET]
    assert _parents(tmp_path) == {"/api/owners/{ownerId}/pets": {}}


@needs_groovy
def test_the_parent_registry_forgets_a_child_after_a_404(tmp_path):
    """And if the pet gives 404 (#4: it no longer exists), it also leaves the registry."""
    sent = run(tmp_path, {"A": [PETS, OWNER_PET]}, ["A"] * 3, forced={OWNER_PET: "404"})
    assert [s["state"] for s in sent] == [OWNERS, PETS, OWNER_PET]
    assert _parents(tmp_path) == {"/api/owners/{ownerId}/pets": {}}


@needs_groovy
def test_the_parent_registry_stays_bounded_over_many_children(tmp_path):
    """20 threads × 10 rounds of creating and deleting a pet: the registry ends empty (before, 200 entries; ~320 bytes
    each, ~320 MB per million children, the verifier's scratchpad/v2/atk/mem.groovy)."""
    seq = [PETS, DEL_PET] * 10
    threads = {f"T{i}": list(seq) for i in range(20)}
    sends = [name for name in threads for _ in range(len(seq) + 1)]
    sent = run(tmp_path, threads, sends)
    assert sum(1 for s in sent if s["state"] == DEL_PET and s["code"] == "204") == 200
    assert _parents(tmp_path) == {"/api/owners/{ownerId}/pets": {}}


@needs_groovy
def test_a_colliding_log_id_is_not_used_even_with_an_owner_in_the_logs(tmp_path):
    """Like C9, but with an owner in the logs (800): the rule "the parent of the child from the logs comes from the logs"
    would find a pair (800, 101), mismatched with A's live pet 101 (404, #4 would mark it and A would give
    500 when deleting its owner). The collision filter does not let 101 be used: it is skipped (mutant m3 of the verifier)."""
    sent = run(tmp_path, {"A": [PETS], "B": [VISITS_UNDER]}, ["A", "A", "B", "B"],
               states=STATES + [VISITS_UNDER],
               path_params={VISITS_UNDER: {"petId": [[101, 1.0]], "ownerId": [[800, 1.0]]}})
    assert [(s["thread"], s["state"]) for s in sent] == [("A", OWNERS), ("A", PETS), ("B", OWNERS)]
