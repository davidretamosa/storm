"""#6 (T-B6): that each {id} has an origin, and that a request without an id is skipped without ending the visit.

The EMP and PetClinic fixtures are made up: the list of endpoints written by hand, as in
test_realistic_bodies.py. The Groovy tests run the plan scripts with JMeter's Groovy,
without launching JMeter.
"""
import json
import shutil
import subprocess
import xml.etree.ElementTree as ET

import pytest

from bench.jmeter import jmeter_binary
from jmx_generator.generator import generate_jmx
from traffic_model.correlation import build_correlation, created_resource, resource_of_param, unlinked_params
from traffic_model.markov import END

EMP = [
    "GET /api/employees/{id}", "PUT /api/employees/{id}", "DELETE /api/employees/{id}", "POST /api/employees",
    "GET /employees/{id}", "GET /employees/{id}/edit", "POST /employees", "POST /employees/{id}",
    "POST /employees/{id}/delete",
]
PETCLINIC = [
    "POST /api/owners", "POST /api/owners/{ownerId}/pets",
    "GET /api/pets/{petId}", "PUT /api/pets/{petId}", "DELETE /api/pets/{petId}",
    "GET /api/owners/{ownerId}/pets/{petId}", "PUT /api/owners/{ownerId}/pets/{petId}",
    "POST /api/owners/{ownerId}/pets/{petId}/visits",
]


def correlation_of(states):
    return build_correlation({"states": states}, {})


# --- 1. Creador niado ---

def test_post_to_a_collection_under_a_parent_creates_the_child():
    assert created_resource("POST /api/owners/{ownerId}/pets") == "/api/owners/{ownerId}/pets"
    assert created_resource("POST /api/owners/{ownerId}/pets/{petId}/visits") == \
        "/api/owners/{ownerId}/pets/{petId}/visits"


def test_actions_under_a_parent_still_create_nothing():
    for state in ("POST /api/accounts/{id}/deposit", "POST /employees/{id}/delete", "POST /employees/{id}",
                  "POST /api/orders/{id}/status", "POST /api/reports/{id}/analysis",
                  "POST /api/events/addattendee/{eventId}"):
        assert created_resource(state) is None, state
    # The paths with a verb that already worked stay the same
    assert created_resource("POST /api/attendees/addattendee/{eventId}") == "/api/attendees/addattendee"


def test_nested_creator_only_creates_its_last_segment():
    """/api/owners/{ownerId}/pets/{petId}/visits creates visits, not owners or pets."""
    states = ["POST /api/owners", "POST /api/owners/{ownerId}/pets/{petId}/visits", "GET /api/pets/{petId}"]
    pr = correlation_of(states)["path_resources"]
    assert pr["POST /api/owners/{ownerId}/pets/{petId}/visits"] == {"ownerId": "/api/owners"}
    assert "GET /api/pets/{petId}" not in pr


# --- 2. Tie-break by the longest path prefix ---

def test_generic_id_tie_goes_to_the_longest_shared_prefix():
    resources = {"/api/employees", "/employees"}
    assert resource_of_param("/api/employees/{id}", "id", resources) == "/api/employees"
    assert resource_of_param("/employees/{id}", "id", resources) == "/employees"
    assert resource_of_param("/employees/{id}/edit", "id", resources) == "/employees"


def test_generic_id_still_none_when_the_prefix_ties_too():
    resources = {"/api/v1/employees", "/api/v2/employees"}
    assert resource_of_param("/api/employees/{id}", "id", resources) is None


def test_nested_creator_does_not_take_its_parent_id_from_itself():
    """Regression the verifier found: with a generic {id}, the nested POST was linked to itself."""
    for parent, child in (("/api/owners", "pets"), ("/api/accounts", "transactions")):
        states = [f"POST {parent}", f"POST {parent}/{{id}}/{child}"]
        pr = correlation_of(states)["path_resources"]
        assert pr[f"POST {parent}/{{id}}/{child}"] == {"id": parent}


def test_requests_under_a_nested_creator_take_the_parent_id_from_the_parent():
    """The siblings of the nested POST (GET/PUT/DELETE under /owners/{id}/pets) do not take the pet's id
    for the owner either (second pass of the verifier)."""
    states = ["POST /api/owners", "POST /api/owners/{id}/pets", "GET /api/owners/{id}/pets",
              "PUT /api/owners/{id}/pets", "DELETE /api/owners/{id}/pets/{petId}",
              "POST /api/owners/{id}/pets/{petId}/visits", "POST /api/accounts",
              "POST /api/accounts/{id}/transactions", "GET /api/accounts/{id}/transactions"]
    pr = correlation_of(states)["path_resources"]
    for state in ("POST /api/owners/{id}/pets", "GET /api/owners/{id}/pets", "PUT /api/owners/{id}/pets"):
        assert pr[state] == {"id": "/api/owners"}, state
    for state in ("DELETE /api/owners/{id}/pets/{petId}", "POST /api/owners/{id}/pets/{petId}/visits"):
        assert pr[state] == {"id": "/api/owners", "petId": "/api/owners/{id}/pets"}, state
    assert pr["GET /api/accounts/{id}/transactions"] == {"id": "/api/accounts"}


def test_only_a_nested_creator_keeps_the_rest_route_for_the_parent():
    """If the only creator is the nested one, the parent stays as without creators (the REST path, as before):
    the parent's DELETE is not lost (third pass of the verifier)."""
    states = ["POST /api/owners/{ownerId}/pets", "GET /api/owners/{ownerId}", "DELETE /api/owners/{ownerId}"]
    corr = correlation_of(states)
    for state in states:
        assert corr["path_resources"][state] == {"ownerId": "/api/owners"}, state
    assert corr["deletes"] == {"DELETE /api/owners/{ownerId}": {"resource": "/api/owners", "param": "ownerId"}}


def test_named_param_with_two_creators_goes_to_the_closest():
    """Regression the verifier found: {orderId} with two order creators was left without an origin."""
    states = ["POST /api/orders", "POST /api/users/{userId}/orders", "POST /api/users",
              "GET /api/users/{userId}/orders/{orderId}", "GET /api/orders/{orderId}"]
    pr = correlation_of(states)["path_resources"]
    assert pr["GET /api/users/{userId}/orders/{orderId}"]["orderId"] == "/api/users/{userId}/orders"
    assert pr["GET /api/orders/{orderId}"] == {"orderId": "/api/orders"}


# --- The prediction: 0 parameters without an origin ---

def test_emp_has_no_param_without_origin():
    corr = correlation_of(EMP)
    assert unlinked_params({"states": EMP}, corr, {}) == []
    pr = corr["path_resources"]
    for state in ("GET /api/employees/{id}", "PUT /api/employees/{id}", "DELETE /api/employees/{id}"):
        assert pr[state] == {"id": "/api/employees"}, state
    for state in ("GET /employees/{id}", "GET /employees/{id}/edit", "POST /employees/{id}",
                  "POST /employees/{id}/delete"):
        assert pr[state] == {"id": "/employees"}, state
    assert corr["deletes"]["DELETE /api/employees/{id}"] == {"resource": "/api/employees", "param": "id"}


def test_petclinic_has_no_param_without_origin():
    corr = correlation_of(PETCLINIC)
    assert unlinked_params({"states": PETCLINIC}, corr, {}) == []
    pets = "/api/owners/{ownerId}/pets"
    assert corr["creates"]["POST /api/owners/{ownerId}/pets"] == pets
    pr = corr["path_resources"]
    for state in ("GET /api/pets/{petId}", "PUT /api/pets/{petId}", "DELETE /api/pets/{petId}"):
        assert pr[state] == {"petId": pets}, state
    for state in ("GET /api/owners/{ownerId}/pets/{petId}", "PUT /api/owners/{ownerId}/pets/{petId}",
                  "POST /api/owners/{ownerId}/pets/{petId}/visits"):
        assert pr[state] == {"ownerId": "/api/owners", "petId": pets}, state
    assert pr["POST /api/owners/{ownerId}/pets"] == {"ownerId": "/api/owners"}


def test_negative_without_creators_the_params_stay_without_origin():
    """Negative test: without any POST that creates, the {id}s are still without an origin (nothing is made up)."""
    # (with any other creator: without any POST that creates, the chain links each {id} to its path)
    emp = [s for s in EMP if s not in ("POST /api/employees", "POST /employees")] + ["POST /api/departments"]
    assert unlinked_params({"states": emp}, correlation_of(emp), {}) == [
        s for s in EMP if s not in ("POST /api/employees", "POST /employees")]
    clinic = [s for s in PETCLINIC if s != "POST /api/owners/{ownerId}/pets"]
    assert unlinked_params({"states": clinic}, correlation_of(clinic), {}) == [
        "GET /api/pets/{petId}", "PUT /api/pets/{petId}", "DELETE /api/pets/{petId}",
        "GET /api/owners/{ownerId}/pets/{petId}", "PUT /api/owners/{ownerId}/pets/{petId}",
        "POST /api/owners/{ownerId}/pets/{petId}/visits",
    ]


# --- 3. Skip the request, not the visit (real Groovy, without JMeter) ---

JMETER = jmeter_binary()
needs_groovy = pytest.mark.skipif(not JMETER.exists() or shutil.which("java") is None,
                                  reason=f"no JMeter at {JMETER} (its Groovy) or no java")
FIRST = "Pick first request"
NEXT = "Pick next request (Markov)"
ITEM = "GET /items/{id}"

# Plays JMeter with the plan's «Pick first request» and «Pick next request» scripts: N visits
# in one thread; all the answers are 200 with {"id": 7}. It counts the skipped request warnings of each visit.
WALK = r"""
import groovy.json.JsonOutput
import org.apache.jmeter.samplers.SampleResult
import org.apache.jmeter.threads.JMeterContextService
import org.apache.jmeter.threads.JMeterVariables

def dir = new File(args[0])
int sessions = args[1] as int
def shell = new GroovyShell()
def scripts = ["start", "next"].collectEntries { [(it): shell.parse(new File(dir, it + ".groovy").getText("UTF-8"))] }
def vars = new JMeterVariables()
def props = new Properties()
def prev = new SampleResult()
prev.setSuccessful(true)
prev.setResponseCode("200")
prev.setResponseData('{"id": 7}', "UTF-8")
int omitted = 0
def log = new Expando()
log.warn = { String message -> if (message.contains("skipped")) { omitted++ } }
log.info = { String message -> }
def run = { name ->
    def script = scripts[name]
    script.setBinding(new Binding([vars: vars, props: props, prev: prev, log: log,
                                   ctx: JMeterContextService.getContext()]))
    script.run()
}
new File(dir, "walks.jsonl").withWriter("UTF-8") { out ->
    sessions.times {
        omitted = 0
        run("start")
        def steps = []
        while (vars.get("stormState") != "END" && vars.get("stormSkipRequest") != "true") {
            steps << [vars.get("stormState"), vars.get("id")]
            run("next")
        }
        out << JsonOutput.toJson([steps: steps, skipped: vars.get("stormSkipRequest") == "true",
                                  omitted: omitted]) << "\n"
    }
}
"""


def walk(tmp_path, model, sessions=200, think_times=None, during_pause=""):
    """Generates the model's plan and makes `sessions` visits with its scripts; returns one line per visit.

    Instead of sleeping, next_request.groovy runs `during_pause` (Groovy).
    """
    model = {"status_transitions": {}, "max_steps": 10, **model}
    plan = tmp_path / "plan.jmx"
    generate_jmx(model, think_times or {}, {"vusers": 1, "ramp_up_seconds": 1, "duration_seconds": 10}, str(plan),
                 correlation=correlation_of(model["states"]))
    scripts = {element.get("testname"): element.findtext("stringProp[@name='script']")
               for element in ET.parse(plan).getroot().iter() if element.tag.startswith("JSR223")}
    (tmp_path / "start.groovy").write_text(scripts[FIRST], encoding="utf-8")
    (tmp_path / "next.groovy").write_text(scripts[NEXT].replace("Thread.sleep(pauseMs)", during_pause), encoding="utf-8")
    (tmp_path / "walk.groovy").write_text(WALK, encoding="utf-8")
    lib = JMETER.parent.parent / "lib"
    result = subprocess.run(["java", "-cp", f"{lib}/*:{lib}/ext/ApacheJMeter_core.jar", "groovy.ui.GroovyMain",
                             str(tmp_path / "walk.groovy"), str(tmp_path), str(sessions)],
                            capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stdout + result.stderr
    walks = [json.loads(line) for line in (tmp_path / "walks.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(walks) == sessions
    return walks


@needs_groovy
def test_request_without_id_is_skipped_and_the_visit_goes_on(tmp_path):
    """From GET /a, half of the times GET /items/{id} is picked, which has no id: it is skipped and the visit
    goes on with GET /b from the same state. Before, those visits ended at GET /a."""
    walks = walk(tmp_path, {"states": ["GET /a", ITEM, "GET /b"], "start": {"GET /a": 1.0},
                            "transitions": {"GET /a": {ITEM: 0.5, "GET /b": 0.5}, ITEM: {END: 1.0},
                                            "GET /b": {END: 1.0}}})
    for w in walks:
        assert [state for state, _ in w["steps"]] == ["GET /a", "GET /b"]
        assert not w["skipped"]
    omitted = sum(1 for w in walks if w["omitted"])
    assert 0.3 * len(walks) < omitted < 0.95 * len(walks)     # it has really been tried (and skipped)


@needs_groovy
def test_first_request_without_id_is_skipped_too(tmp_path):
    walks = walk(tmp_path, {"states": ["GET /a", ITEM], "start": {ITEM: 0.5, "GET /a": 0.5},
                            "transitions": {"GET /a": {END: 1.0}, ITEM: {END: 1.0}}})
    for w in walks:
        assert [state for state, _ in w["steps"]] == ["GET /a"]
        assert not w["skipped"]
    assert any(w["omitted"] for w in walks)


@needs_groovy
def test_a_visit_with_nothing_possible_ends_after_20_attempts(tmp_path):
    """Limit: if from GET /a it can only go to requests without an id, after 20 attempts the visit ends."""
    walks = walk(tmp_path, {"states": ["GET /a", ITEM], "start": {"GET /a": 1.0},
                            "transitions": {"GET /a": {ITEM: 1.0}, ITEM: {END: 1.0}}}, sessions=20)
    for w in walks:
        assert [state for state, _ in w["steps"]] == ["GET /a"]
        assert w["skipped"]
        assert w["omitted"] == 20
    # And if not even the first one can be made, the visit does nothing and ends all the same
    walks = walk(tmp_path, {"states": [ITEM], "start": {ITEM: 1.0}, "transitions": {ITEM: {END: 1.0}}},
                 sessions=5)
    assert all(w["steps"] == [] and w["skipped"] and w["omitted"] == 20 for w in walks)


@needs_groovy
def test_negative_with_an_origin_nothing_is_skipped(tmp_path):
    """Negative test: if a POST creates the resource, GET /items/{id} is made with the returned id (7)."""
    walks = walk(tmp_path, {"states": ["POST /items", ITEM], "start": {"POST /items": 1.0},
                            "transitions": {"POST /items": {ITEM: 1.0}, ITEM: {END: 1.0}}})
    for w in walks:
        assert [state for state, _ in w["steps"]] == ["POST /items", ITEM]
        assert w["steps"][1][1] == "7"
        assert not w["skipped"] and w["omitted"] == 0


@needs_groovy
def test_id_deleted_during_the_pause_counts_as_a_skip(tmp_path):
    """Another thread deletes id 7 while waiting: goTo fails after the pause, counts as a skipped attempt
    and the visit ends after 20 (19 more without an id), without a loop."""
    deleted = ('deletedIds.computeIfAbsent("/items") { java.util.concurrent.ConcurrentHashMap.newKeySet() }'
               '.add("7")')
    walks = walk(tmp_path, {"states": ["POST /items", ITEM], "start": {"POST /items": 1.0},
                            "transitions": {"POST /items": {ITEM: 1.0}, ITEM: {END: 1.0}}},
                 sessions=10, think_times={"POST /items": {ITEM: [1]}}, during_pause=deleted)
    for w in walks:
        assert [state for state, _ in w["steps"]] == ["POST /items"]
        assert w["skipped"] and w["omitted"] == 20
