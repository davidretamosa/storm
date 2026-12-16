"""#4 (T-B4): a 404 on a request with a {param} also takes the path id as deleted.

In PetClinic an owner is deleted (DELETE /api/owners/{ownerId}) and then pets keep being added to it: 404.
With this change, the 404 does the same as a DELETE with 200/204: each path id linked to a resource
(path_resources) goes to stormDeletedIds and leaves stormAvailableIds, and if it was the session's id
(stormIds) it also leaves there. The tests run the plan scripts with JMeter's Groovy, without launching
JMeter (like test_origen.py and test_niats.py).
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
                                  reason=f"no JMeter at {JMETER} (its Groovy) or no java")
FIRST = "Pick first request"
NEXT = "Pick next request (Markov)"

# Plays JMeter with «Pick first request» and «Pick next request»: N visits in one thread, with the
# same props (the shared registry of deleted ones) for all of them. Each request "is sent" and answers the
# code of args[3] (by «state», «state ownerId» or «state ownerId/petId»; 200 if it is not there) with the id of args[2] for its
# state. For each step the state, the ownerId and the code are saved; for each visit, at the end, stormIds and
# the shared registries.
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
    """The fixture's correlation: {ownerId} of both paths goes with /api/owners (what the 404 looks at)."""
    corr = build_correlation({"states": [OWNERS, PETS, OWNER, LIST]}, {})
    assert corr["path_resources"][PETS] == {"ownerId": "/api/owners"}
    assert corr["path_resources"][OWNER] == {"ownerId": "/api/owners"}
    assert LIST not in corr["path_resources"]


# Owners learned from the logs: 7 and 8. Adding a pet to 7 gives 404; to 8, 200.
LEARNED = {"ownerId": [["7", 0.5], ["8", 0.5]]}
PETS_ONLY = {"states": [PETS], "start": {PETS: 1.0}, "transitions": {PETS: {PETS: 0.5, END: 0.5}},
             "path_params": {PETS: LEARNED}}


@needs_groovy
def test_after_a_404_the_owner_is_never_picked_again(tmp_path):
    """Brief: after a 404 on /api/owners/7/pets, owner 7 is not picked again, neither in this session nor in
    another one. 8, which answers 200, keeps being picked."""
    walks = walk(tmp_path, PETS_ONLY, sessions=40, codes={PETS + " 7": "404"})
    steps = [step for w in walks for step in w["steps"]]
    owners = [step["ownerId"] for step in steps]
    assert owners.count("7") == 1                        # the 404 is the only time
    first = owners.index("7")
    assert set(owners[first + 1:]) == {"8"}              # afterwards, in this session and the others, only 8
    assert walks[-1]["deleted"] == {"/api/owners": ["7"]}


@needs_groovy
def test_negative_without_404_both_owners_keep_being_picked(tmp_path):
    """Negative test: if nobody answers 404, nothing is deleted and 7 and 8 come out."""
    walks = walk(tmp_path, PETS_ONLY, sessions=40)
    owners = {step["ownerId"] for w in walks for step in w["steps"]}
    assert owners == {"7", "8"}
    assert walks[-1]["deleted"] == {}


# The session creates owner 7, adds a pet to it (404: another thread has already deleted it) and then reads it.
CHAIN = {"states": [OWNERS, PETS, OWNER], "start": {OWNERS: 1.0},
         "transitions": {OWNERS: {PETS: 1.0}, PETS: {OWNER: 1.0}, OWNER: {END: 1.0}},
         "path_params": {OWNER: {"ownerId": [["8", 1.0]]}}}


@needs_groovy
def test_a_404_on_the_session_id_takes_it_out_of_the_session(tmp_path):
    """Brief, point 2: 7 was the session's id (stormIds). After the 404 it leaves stormIds and the
    available ones, and the next read no longer uses 7 but the learned owner (8)."""
    walks = walk(tmp_path, CHAIN, sessions=1, codes={PETS: "404"})
    w = walks[0]
    assert [(s["state"], s["ownerId"], s["code"]) for s in w["steps"]] == [
        (OWNERS, None, "200"), (PETS, "7", "404"), (OWNER, "8", "200")]
    assert w["ids"] == {}                                # neither owner 7 nor the pet (the 404 creates nothing)
    assert w["deleted"] == {"/api/owners": ["7"]}
    assert w["available"] == {"/api/owners": []}


@needs_groovy
def test_negative_with_200_the_session_keeps_its_owner(tmp_path):
    """Negative test of the previous one: without a 404, the read uses the session's owner (7)."""
    w = walk(tmp_path, CHAIN, sessions=1)[0]
    assert [(s["state"], s["ownerId"]) for s in w["steps"]] == [(OWNERS, None), (PETS, "7"), (OWNER, "7")]
    assert w["ids"]["/api/owners"] == 7
    assert w["deleted"] == {}
    assert w["available"]["/api/owners"] == ["7"]


@needs_groovy
def test_a_404_without_param_changes_nothing(tmp_path):
    """Brief: a 404 on a request without a {param} (GET /api/owners) changes nothing: not stormIds, not the
    deleted ones, not the available ones."""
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
    """Only the 404: a 500, a 400, a 403 or a 410 on the same path do not take the owner as deleted."""
    for code in ["500", "400", "403", "410"]:
        w = walk(tmp_path, CHAIN, sessions=1, codes={PETS: code})[0]
        assert [s["ownerId"] for s in w["steps"]] == [None, "7", "7"], code
        assert w["deleted"] == {}, code


# Paths with two ids (decision of the hub, option A): the 404 belongs to the LAST {param}, the resource the
# request goes to. Owners 7 and 8 and pets 1 and 2, learned from the logs.
PET = "GET /api/owners/{ownerId}/pets/{petId}"
TWO = {"ownerId": [["7", 0.5], ["8", 0.5]], "petId": [["1", 0.5], ["2", 0.5]]}


def test_the_fixture_links_each_param_of_the_pet_route():
    corr = build_correlation({"states": [OWNERS, PETS, PET, OWNER]}, {})
    assert corr["path_resources"][PET] == {"ownerId": "/api/owners", "petId": "/api/owners/{ownerId}/pets"}


@needs_groovy
def test_a_404_of_the_child_does_not_touch_the_owner(tmp_path):
    """Pet 2 does not exist (404 with any owner); owners 7 and 8 do. Only pet 2 is deleted:
    both owners keep being picked and the visits do not run out (verifier: before, the owner was deleted)."""
    model = {"states": [PET, OWNER], "start": {PET: 1.0},
             "transitions": {PET: {OWNER: 1.0}, OWNER: {END: 1.0}},
             "path_params": {PET: TWO, OWNER: {"ownerId": TWO["ownerId"]}}}
    walks = walk(tmp_path, model, sessions=40, codes={PET + " 7/2": "404", PET + " 8/2": "404"})
    assert walks[-1]["deleted"] == {"/api/owners/{ownerId}/pets": ["2"]}
    pets = [s["petId"] for w in walks for s in w["steps"] if s["state"] == PET]
    assert pets.count("2") == 1 and set(pets[pets.index("2") + 1:]) == {"1"}
    owners = {s["ownerId"] for w in walks for s in w["steps"]}
    assert owners == {"7", "8"}
    assert all(len(w["steps"]) == 2 for w in walks[-10:])      # the traffic does not run out


@needs_groovy
def test_negative_a_404_of_the_parent_route_still_deletes_the_owner(tmp_path):
    """On the pet's path, a 404 never deletes the owner, even if it is the only one with a 404: only the pet.
    (The PetClinic case, POST /api/owners/{ownerId}/pets, where the last {param} is the owner, is tested by
    test_after_a_404_the_owner_is_never_picked_again.)"""
    model = {"states": [PET], "start": {PET: 1.0}, "transitions": {PET: {PET: 0.5, END: 0.5}},
             "path_params": {PET: TWO}}
    walks = walk(tmp_path, model, sessions=40, codes={PET + " 7/1": "404"})
    assert walks[-1]["deleted"] == {"/api/owners/{ownerId}/pets": ["1"]}
    assert "/api/owners" not in walks[-1]["deleted"]


@needs_groovy
def test_a_404_whose_last_param_has_no_resource_changes_nothing(tmp_path):
    """Verifier (2nd pass): if nobody creates pets, {petId} has no resource and only {ownerId} is linked.
    A 404 on the pet's path deletes nothing: no other linked {param} is searched for (it would be the owner)."""
    model = {"states": [OWNERS, PET, OWNER], "start": {OWNERS: 0.5, PET: 0.5},
             "transitions": {OWNERS: {PET: 1.0}, PET: {OWNER: 1.0}, OWNER: {END: 1.0}},
             "path_params": {PET: TWO, OWNER: {"ownerId": TWO["ownerId"]}}}
    assert build_correlation({"states": model["states"]}, {})["path_resources"][PET] == {"ownerId": "/api/owners"}
    walks = walk(tmp_path, model, sessions=20, codes={PET: "404"})
    assert any(s["state"] == PET and s["code"] == "404" for w in walks for s in w["steps"])
    assert walks[-1]["deleted"] == {}
    assert all(w["ids"] == {"/api/owners": 7} for w in walks if w["steps"][0]["state"] == OWNERS)
