"""#7 (T-B7): the ids created in the session also go to the nested references of the body ("pet": {"id": …}).

The fixture has the shape of PetClinic, written by hand: an owner is created, then a pet of theirs and then
a visit, which carries the pet as an object ("pet": {"id": 1}, the fixed id payloads.py sets). The Groovy
tests run the plan scripts with JMeter's Groovy, without launching JMeter (like test_origen.py).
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
PET_RESOURCE = "/api/owners/{ownerId}/pets"     # the resource that creates PETS (stormAvailableIds goes by resource)


def choice(value):
    return {"type": "choice", "values": [[value, 1.0]], "presence": 1.0}


# The bodies as payloads.py leaves them: the nested objects with their fixed id (1)
BODIES = {
    OWNERS: {"firstName": choice("Ana"), "lastName": choice("Puig")},
    PETS: {"name": choice("Leo"), "birthDate": choice("2020-01-01"), "type": choice({"id": 1, "name": "cat"})},
    VISITS: {"date": choice("2026-12-04"), "description": choice("revisión"), "pet": choice({"id": 1})},
}


def correlation_of(states=STATES, bodies=BODIES):
    return build_correlation({"states": states}, bodies)


# --- The correlation map ---

def test_petclinic_visit_links_its_nested_pet_to_the_pet_creator():
    corr = correlation_of()
    assert corr["nested_body_resources"] == {
        VISITS: {"pet": {"key": "id", "resources": ["/api/owners/{ownerId}/pets"]}},
    }
    # The pet's path still takes the owner, and nothing nested goes to the first-level map
    assert corr["path_resources"][PETS] == {"ownerId": "/api/owners"}
    assert corr["body_resources"] == {}


def test_nested_object_without_a_creator_stays_unlinked():
    """"type": {"id": 1} is not created by any POST: it stays as payloads.py makes it."""
    corr = correlation_of()
    assert "type" not in corr["nested_body_resources"].get(PETS, {})


def test_negative_without_the_pet_creator_nothing_is_nested():
    corr = correlation_of([OWNERS, VISITS], {OWNERS: BODIES[OWNERS], VISITS: BODIES[VISITS]})
    assert corr["nested_body_resources"] == {}


def test_negative_a_field_that_is_not_an_object_is_not_nested():
    """"pet": "Leo" (text) or a field that is sometimes an object and sometimes not: it is not a reference."""
    for spec in (choice("Leo"), {"type": "choice", "values": [[{"id": 1}, 0.5], ["Leo", 0.5]], "presence": 1.0},
                 {"type": "number", "min": 1, "max": 3, "decimals": 0, "presence": 1.0}):
        corr = correlation_of(STATES, {**BODIES, VISITS: {"pet": spec}})
        assert corr["nested_body_resources"] == {}, spec


def test_top_level_id_fields_work_as_before():
    """The first-level "…Id" fields are still in body_resources, and they are not repeated as nested."""
    bodies = {**BODIES, VISITS: {"petId": choice(1), "owner": choice({"id": 1})}}
    corr = correlation_of(STATES, bodies)
    assert corr["body_resources"] == {VISITS: {"petId": "/api/owners/{ownerId}/pets"}}
    assert corr["nested_body_resources"] == {VISITS: {"owner": {"key": "id", "resources": ["/api/owners"]}}}


def test_nested_key_is_the_inner_id_field():
    """If the object does not carry "id" but does carry a single "…Id", the id goes in that key."""
    corr = correlation_of(STATES, {**BODIES, VISITS: {"pet": choice({"petId": 1, "name": "Leo"})}})
    assert corr["nested_body_resources"][VISITS]["pet"]["key"] == "petId"


def test_two_creators_of_the_same_resource_are_both_linked():
    """Verifier: with POST /api/pets and POST /api/owners/{ownerId}/pets, the visit did not link anything."""
    states = [OWNERS, "POST /api/pets", PETS, VISITS]
    corr = build_correlation({"states": states}, BODIES)
    assert corr["nested_body_resources"][VISITS] == {
        "pet": {"key": "id", "resources": ["/api/owners/{ownerId}/pets", "/api/pets"]}}


def test_only_the_exact_resource_name_is_nested():
    """Verifier: "carpet" ended in "pet" and took the pet's id; "lineItem", that of /api/items."""
    states = ["POST /api/pets", "POST /api/items", "POST /api/rooms"]
    bodies = {"POST /api/rooms": {"carpet": choice({"id": 3, "color": "red"}), "lineItem": choice({"id": 1})}}
    assert build_correlation({"states": states}, bodies)["nested_body_resources"] == {}


def test_an_object_without_an_id_is_not_a_reference():
    """Verifier: "address": {"street", "city"} got a new "id"; with two "…Id" and no "id", neither."""
    states = [OWNERS, "POST /api/addresses", "POST /api/rooms"]
    bodies = {OWNERS: {"address": choice({"street": "Main", "city": "BCN"})},
              "POST /api/rooms": {"owner": choice({"petId": 1, "ownerId": 2})}}
    assert build_correlation({"states": states}, bodies)["nested_body_resources"] == {}


def test_a_post_does_not_reference_what_it_creates():
    corr = correlation_of(STATES, {**BODIES, PETS: {"pet": choice({"id": 1})}})
    assert PETS not in corr["nested_body_resources"]


# --- Real Groovy, without JMeter ---

JMETER = jmeter_binary()
needs_groovy = pytest.mark.skipif(not JMETER.exists() or shutil.which("java") is None,
                                  reason=f"no JMeter at {JMETER} (its Groovy) or no java")
FIRST = "Pick first request"
NEXT = "Pick next request (Markov)"

# Plays JMeter with «Pick first request» and «Pick next request»: N visits in one thread. Each
# request "is sent" answering 200 with the id that belongs to its state (args[2]); the body sent is saved.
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
// args[5]: the thread of each visit (list); each thread has its variables and they all share props
def threads = new JsonSlurper().parseText(args[5])
def varsOf = [:]
def vars = null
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
// Global state of the test before the first visit (ids created by other threads): args[3]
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
    sessions.times { n ->
        def thread = threads ? String.valueOf(threads[n]) : "0"
        vars = varsOf.computeIfAbsent(thread) { new JMeterVariables() }
        def answers = responses.containsKey(thread) ? responses[thread] : responses
        run("start")
        def steps = []
        while (vars.get("stormState") != "END" && vars.get("stormSkipRequest") != "true") {
            def state = vars.get("stormState")
            def params = (state =~ /\{(\w+)\}/).collect { it[1] }.collectEntries { [(it): vars.get(it)] }
            steps << [state: state, ownerId: vars.get("ownerId"), params: params, body: vars.get("stormBody")]
            prev.setResponseData(JsonOutput.toJson([id: answers[state] ?: 99]), "UTF-8")
            run("next")
        }
        out << JsonOutput.toJson([thread: thread, steps: steps]) << "\n"
    }
}
"""


def walk(tmp_path, model, bodies, sessions=50, responses=None, think_times=None, during_pause="",
         available=None, deleted=None, threads=None, path_params=None):
    model = {"status_transitions": {}, "max_steps": 10, **model}
    plan = tmp_path / "plan.jmx"
    generate_jmx(model, think_times or {}, {"vusers": 1, "ramp_up_seconds": 1, "duration_seconds": 10}, str(plan),
                 bodies=bodies, correlation=build_correlation({"states": model["states"]}, bodies),
                 path_params=path_params or {})
    scripts = {element.get("testname"): element.findtext("stringProp[@name='script']")
               for element in ET.parse(plan).getroot().iter() if element.tag.startswith("JSR223")}
    (tmp_path / "start.groovy").write_text(scripts[FIRST], encoding="utf-8")
    (tmp_path / "next.groovy").write_text(scripts[NEXT].replace("Thread.sleep(pauseMs)", during_pause), encoding="utf-8")
    (tmp_path / "walk.groovy").write_text(WALK, encoding="utf-8")
    lib = JMETER.parent.parent / "lib"
    result = subprocess.run(["java", "-cp", f"{lib}/*:{lib}/ext/ApacheJMeter_core.jar", "groovy.ui.GroovyMain",
                             str(tmp_path / "walk.groovy"), str(tmp_path), str(sessions),
                             json.dumps(responses or {OWNERS: 7, PETS: 12}),
                             json.dumps(available or {}), json.dumps(deleted or {}), json.dumps(threads or [])],
                            capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stdout + result.stderr
    walks = [json.loads(line) for line in (tmp_path / "walks.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(walks) == sessions
    return walks


CHAIN = {"states": STATES, "start": {OWNERS: 1.0},
         "transitions": {OWNERS: {PETS: 1.0}, PETS: {VISITS: 1.0}, VISITS: {END: 1.0}}}


@needs_groovy
def test_visit_carries_the_pet_created_in_the_session(tmp_path):
    """Owner 7, pet 12: POST /api/visits carries "pet": {"id": 12}. The rest of the body, as Nerea does it."""
    for w in walk(tmp_path, CHAIN, BODIES):
        assert [step["state"] for step in w["steps"]] == STATES
        pets, visit = w["steps"][1], w["steps"][2]
        assert pets["ownerId"] == "7"
        assert json.loads(pets["body"])["type"] == {"id": 1, "name": "cat"}     # without a creator: not touched
        assert json.loads(visit["body"]) == {"date": "2026-12-04", "description": "revisión", "pet": {"id": 12}}


@needs_groovy
def test_nested_field_is_created_when_the_body_lacks_it(tmp_path):
    """If the body comes out without the field (presence < 1), it is created as {"id": 12}."""
    bodies = {**BODIES, VISITS: {**BODIES[VISITS], "pet": {**choice({"id": 1}), "presence": 0.0}}}
    for w in walk(tmp_path, CHAIN, bodies, sessions=20):
        assert json.loads(w["steps"][2]["body"])["pet"] == {"id": 12}


# A request that creates nothing (it is not a child's POST): its nested reference may take an available id
PUT_VISIT = "PUT /api/visits"
WITH_PUT = {"states": [*STATES, PUT_VISIT], "start": {PUT_VISIT: 1.0}, "transitions": {PUT_VISIT: {END: 1.0}}}
PUT_BODIES = {**BODIES, PUT_VISIT: BODIES[VISITS]}


@needs_groovy
def test_without_a_pet_in_the_session_a_put_takes_an_available_one(tmp_path):
    """T-B7b: the session has no pet, but another thread has created 33 (stormAvailableIds): the PUT carries
    "pet": {"id": 33}, as a number, and not the fixed id of payloads.py."""
    walks = walk(tmp_path, WITH_PUT, PUT_BODIES, sessions=20, available={PET_RESOURCE: ["33"]})
    for w in walks:
        assert [step["state"] for step in w["steps"]] == [PUT_VISIT]
        assert json.loads(w["steps"][0]["body"]) == {"date": "2026-12-04", "description": "revisión",
                                                     "pet": {"id": 33}}


@needs_groovy
def test_a_post_that_creates_a_child_never_takes_another_threads_parent(tmp_path):
    """T-B7b (addenda 1): POST /api/visits creates a visit, child of the pet. Without a pet of the session, it does not
    take 33 from another thread: the request is skipped and the visit ends without sending anything."""
    model = {**CHAIN, "start": {VISITS: 1.0}}
    walks = walk(tmp_path, model, BODIES, sessions=5, available={PET_RESOURCE: ["33"]})
    assert all(w["steps"] == [] for w in walks)


@needs_groovy
def test_the_session_pet_wins_over_an_available_one(tmp_path):
    """T-B7b: with pet 33 of another thread available, a session that creates 12 keeps using it."""
    for w in walk(tmp_path, CHAIN, BODIES, sessions=20, available={PET_RESOURCE: ["33"]}):
        assert json.loads(w["steps"][2]["body"])["pet"] == {"id": 12}


@needs_groovy
def test_a_deleted_available_pet_is_not_used(tmp_path):
    """T-B7b: of the available ones, never the deleted one (33). With the two pet creators, the available ones
    of both count: 34 and 40 come out, and never 33 (in a PUT, which creates nothing)."""
    both = {"states": ["POST /api/pets", *STATES, PUT_VISIT], "start": {PUT_VISIT: 1.0},
            "transitions": {PUT_VISIT: {END: 1.0}}}
    bodies = {**PUT_BODIES, "POST /api/pets": BODIES[PETS]}
    walks = walk(tmp_path, both, bodies, sessions=60, available={PET_RESOURCE: ["33", "34"], "/api/pets": ["40"]},
                 deleted={PET_RESOURCE: ["33"]})
    sent = {json.loads(w["steps"][0]["body"])["pet"]["id"] for w in walks}
    assert sent == {34, 40}


@needs_groovy
def test_negative_without_any_pet_the_visit_is_skipped_not_the_session(tmp_path):
    """T-B7b: neither the session nor another thread has a pet: the visit is never sent (not even with the fixed id 1);
    the request is skipped and the visit goes on with another one (the T-B6 behaviour)."""
    model = {**CHAIN, "start": {OWNERS: 0.5, VISITS: 0.5}, "transitions": {OWNERS: {END: 1.0}, VISITS: {END: 1.0}}}
    walks = walk(tmp_path, model, BODIES, sessions=50)
    for w in walks:
        assert [step["state"] for step in w["steps"]] == [OWNERS]
    # Only the visit as the start: it is skipped MAX_SKIPPED times and the visit ends without sending anything
    walks = walk(tmp_path, {**model, "start": {VISITS: 1.0}}, BODIES, sessions=5)
    assert all(w["steps"] == [] for w in walks)


@needs_groovy
def test_negative_a_deleted_pet_is_not_put_in_the_visit(tmp_path):
    """Verifier (T-B7) and T-B7b: another thread deletes pet 12 while waiting before the visit, and there is
    no other available. The visit is not sent: neither with the deleted id nor with the fixed id 1 of payloads.py."""
    deleted = ('deletedIds.computeIfAbsent("/api/owners/{ownerId}/pets") '
               '{ java.util.concurrent.ConcurrentHashMap.newKeySet() }.add("12")')
    walks = walk(tmp_path, CHAIN, BODIES, sessions=10, think_times={PETS: {VISITS: [1]}}, during_pause=deleted)
    for w in walks:
        assert [step["state"] for step in w["steps"]] == [OWNERS, PETS]


@needs_groovy
def test_with_two_pet_creators_the_visit_takes_the_one_the_session_made(tmp_path):
    """Two pet creators: the visit carries the one the session has created, by one path or the other."""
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


ADD_EVENT = "POST /api/events/addevent"
ADD_ATTENDEE = "POST /api/attendees/addattendee/{eventId}"
DELETE_EVENT = "DELETE /api/events/deleteevent/{event_id}"


@needs_groovy
def test_thread_b_cannot_add_an_attendee_to_the_event_of_thread_a(tmp_path):
    """T-B7b (addenda 1): two threads with shared props. Thread A creates event 5 and B creates 6. An attendee
    (child of the event) only goes to the event of its own session: B never puts it on A's 5 (which is in
    stormAvailableIds), and a visit that starts with addattendee without its own event is skipped.
    That way A's event DELETE does not find children of another thread (the FK 500 in Event)."""
    model = {"states": [ADD_EVENT, ADD_ATTENDEE, DELETE_EVENT], "start": {ADD_EVENT: 0.5, ADD_ATTENDEE: 0.5},
             "transitions": {ADD_EVENT: {ADD_ATTENDEE: 0.5, END: 0.5}, ADD_ATTENDEE: {END: 1.0}}}
    bodies = {ADD_EVENT: {"name": choice("fira")}, ADD_ATTENDEE: {"name": choice("Ana")}}
    threads = [0] * 10 + [1, 0] * 30
    walks = walk(tmp_path, model, bodies, sessions=len(threads), threads=threads,
                 responses={"0": {ADD_EVENT: 5, ADD_ATTENDEE: 50}, "1": {ADD_EVENT: 6, ADD_ATTENDEE: 60}})
    own = {"0": "5", "1": "6"}
    attendees = 0
    for w in walks:
        states = [step["state"] for step in w["steps"]]
        assert states in ([ADD_EVENT], [ADD_EVENT, ADD_ATTENDEE]), states
        for step in w["steps"]:
            if step["state"] == ADD_ATTENDEE:
                attendees += 1
                assert step["params"] == {"eventId": own[w["thread"]]}
    assert attendees > 0


@needs_groovy
def test_negative_other_params_still_take_available_ids(tmp_path):
    """T-B7b: the rule only applies to the parent in the POST that creates the child. A GET of the event without its own event
    still takes the available id of another thread (5), as before."""
    get_event = "GET /api/events/getevent/{event_id}"
    model = {"states": [ADD_EVENT, get_event], "start": {get_event: 1.0}, "transitions": {get_event: {END: 1.0}}}
    walks = walk(tmp_path, model, {ADD_EVENT: {"name": choice("fira")}}, sessions=10,
                 available={"/api/events/addevent": ["5"]})
    for w in walks:
        assert [(step["state"], step["params"]) for step in w["steps"]] == [(get_event, {"event_id": "5"})]


@needs_groovy
def test_negative_a_deleted_own_parent_is_not_used(tmp_path):
    """T-B7b (verifier, mutant MG): the session has created owner 7, but another thread deletes it while waiting
    before the pet. POST /api/owners/{ownerId}/pets does not go against the deleted 7: it is skipped."""
    deleted = ('deletedIds.computeIfAbsent("/api/owners") '
               '{ java.util.concurrent.ConcurrentHashMap.newKeySet() }.add("7")')
    walks = walk(tmp_path, CHAIN, BODIES, sessions=10, think_times={OWNERS: {PETS: [1]}}, during_pause=deleted)
    for w in walks:
        assert [step["state"] for step in w["steps"]] == [OWNERS]


DELETE_OWNER = "DELETE /api/owners/{ownerId}"


@needs_groovy
def test_a_parent_from_the_logs_can_take_a_child_and_no_delete_removes_it(tmp_path):
    """T-B7b (addenda 2): without an owner of the session, POST /api/owners/{ownerId}/pets takes owner 7 from the logs
    (it was already in the app), even if 33 of another thread is available. And the DELETE of owner 7 is never made:
    the session has not created it (T-B5)."""
    model = {"states": [OWNERS, PETS, DELETE_OWNER], "start": {PETS: 1.0},
             "transitions": {PETS: {DELETE_OWNER: 1.0}, DELETE_OWNER: {END: 1.0}}}
    learned = {PETS: {"ownerId": [["7", 1.0]]}, DELETE_OWNER: {"ownerId": [["7", 1.0]]}}
    walks = walk(tmp_path, model, BODIES, sessions=10, available={"/api/owners": ["33"]}, path_params=learned)
    for w in walks:
        assert [(step["state"], step["params"]) for step in w["steps"]] == [(PETS, {"ownerId": "7"})]


@needs_groovy
def test_negative_without_logs_nor_session_the_child_post_is_skipped(tmp_path):
    """T-B7b (addenda 2), in negative: without an owner of the session or of the logs, 33 of another thread is not valid:
    the child's POST is skipped."""
    model = {"states": [OWNERS, PETS], "start": {PETS: 1.0}, "transitions": {PETS: {END: 1.0}}}
    walks = walk(tmp_path, model, BODIES, sessions=5, available={"/api/owners": ["33"]})
    assert all(w["steps"] == [] for w in walks)
