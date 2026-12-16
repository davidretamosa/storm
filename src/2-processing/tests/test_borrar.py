"""#5 (T-B5): a DELETE only deletes what the session has created, and children before parents.

Event gave 500 when deleting an event that still had attendees (a foreign key), and in PetClinic the sessions
deleted owners of other threads. Now:
- the session keeps a list of the ids it creates, per resource and in order (stormCreatedIds);
- a DELETE only picks ids from that list; if there is none, the request is skipped (as in T-B6);
- the parent→child map (correlation.children) comes from what the POST that creates the child carries, and a parent is not
  deleted while the session has undeleted children of it.

The Event and PetClinic fixtures are made up (the list of endpoints written by hand, as in test_origen.py).
The Groovy tests run the plan scripts with JMeter's Groovy, without launching JMeter.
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


# --- The parent→child map (Python) ---

def test_event_attendee_is_a_child_of_its_event():
    """The attendee POST carries {eventId} in the path: the attendee is a child of the event."""
    children = build_correlation({"states": EVENT}, {})["children"]
    assert children == {"/api/events/addevent": {ADD_ATTENDEE: {"param": "eventId"}}}


def test_petclinic_pet_is_a_child_of_its_owner_and_the_visit_of_its_pet():
    children = build_correlation({"states": PETCLINIC}, PETCLINIC_BODIES)["children"]
    pets = "/api/owners/{ownerId}/pets"
    assert children == {
        # The pets POST and the visits POST carry {ownerId}
        "/api/owners": {PETS: {"param": "ownerId"}, VISITS: {"param": "ownerId"}},
        # The visit carries {petId} in the path, or "pet": {"id": …} in the body
        pets: {VISITS: {"param": "petId"}, FLAT_VISITS: {"field": "pet", "key": "id"}},
    }


def test_a_body_id_field_makes_a_child():
    """bankapp: the account carries userId (child of the user) and the transfer fromAccountId (child of the account)."""
    states = ["POST /api/users", "POST /api/accounts", "POST /api/transfers", "DELETE /api/accounts/{id}"]
    bodies = {"POST /api/accounts": {"userId": choice(1)}, "POST /api/transfers": {"fromAccountId": choice(1)}}
    assert build_correlation({"states": states}, bodies)["children"] == {
        "/api/users": {"POST /api/accounts": {"field": "userId"}},
        "/api/accounts": {"POST /api/transfers": {"field": "fromAccountId"}},
    }


def test_a_parent_carried_twice_keeps_the_route_first():
    """If the POST carries the id of the same parent in the path and in the body, the path counts; and the field before
    the nested reference."""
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
    """With nothing that carries the id of another resource there are no parents; a resource is not its own parent."""
    assert build_correlation({"states": [OWNERS, "POST /api/vets", DEL_OWNER]}, {})["children"] == {}
    assert parent_child_map({"POST /api/a": "/api/a"}, {"POST /api/a": {"id": "/api/a"}}, {}, {}) == {}
    assert build_correlation({"states": [OWNER, DEL_OWNER]}, {})["children"] == {}


# --- Groovy ---

JMETER = jmeter_binary()
needs_groovy = pytest.mark.skipif(not JMETER.exists() or shutil.which("java") is None,
                                  reason=f"no JMeter at {JMETER} (its Groovy) or no java")
FIRST = "Pick first request"
NEXT = "Pick next request (Markov)"

# Plays JMeter with «Pick first request» and «Pick next request»: N visits in one thread, with the
# same props (the shared registries of deleted and available ones) for all of them: for a visit, the
# previous ones are "other threads". Each POST answers the fixed id of args[2] for its state or, if there is none, a
# new one (1001, 1002…). A DELETE answers 204 and the rest 200. For each step the state, the value of
# each path {parameter} and the body are saved; for each visit, at the end, stormIds and stormCreatedIds.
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


# A PetClinic visit without order: it creates owners, reads them and deletes them, in any order.
# The logs carry owner 100 (path_params): the read can use it; the DELETE never.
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
                assert owner not in deleted          # never the same one twice
                deleted.append(owner)
    return deletes


@needs_groovy
def test_a_delete_never_uses_an_id_of_the_logs(tmp_path):
    model = {**OWNERS_MODEL, "path_params": {OWNER: {"ownerId": [[100, 1.0]]}, DEL_OWNER: {"ownerId": [[100, 1.0]]}}}
    walks = walk(tmp_path, model, sessions=40)
    assert _check_deletes_only_use_ids_of_the_session(walks) > 0
    # The read does keep using the id from the logs, as before (only the DELETE changes)
    assert any(step["state"] == OWNER and step["params"]["ownerId"] == "100"
               for visit in walks for step in visit["steps"])


@needs_groovy
def test_a_delete_never_uses_an_id_of_another_thread(tmp_path):
    """Without logs, the reads take ids other visits have created (stormAvailableIds); the DELETE never."""
    walks = walk(tmp_path, OWNERS_MODEL, sessions=40)
    assert _check_deletes_only_use_ids_of_the_session(walks) > 0
    foreign = 0
    for visit in walks:
        mine = [str(step["id"]) for step in visit["steps"] if step["state"] == OWNERS]
        foreign += sum(1 for step in visit["steps"] if step["state"] == OWNER and step["params"]["ownerId"] not in mine)
    assert foreign > 0     # the harness does offer ids from other threads


@needs_groovy
def test_a_delete_without_ids_of_the_session_is_skipped_and_the_visit_goes_on(tmp_path):
    """The visit starts with the DELETE (with nothing created): it is skipped and goes on with another request (T-B6)."""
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
    """The list keeps all the ids of the session, in order; stormIds is still the last one."""
    model = {"states": [OWNERS], "start": {OWNERS: 1.0}, "transitions": {OWNERS: {OWNERS: 1.0}}, "max_steps": 3}
    walks = walk(tmp_path, model, sessions=2)
    assert walks[0]["created"] == {"/api/owners": [{"id": "1001", "parents": {}}, {"id": "1002", "parents": {}},
                                                   {"id": "1003", "parents": {}}]}
    assert walks[0]["ids"] == {"/api/owners": 1003}
    # It is emptied when the next session starts
    assert [entry["id"] for entry in walks[1]["created"]["/api/owners"]] == ["1004", "1005", "1006"]


# Event: event 3 and attendee 5 (with eventId=3). After the attendee, the model picks at random
# deleting the event or the attendee; the event can only be deleted when the attendee is already deleted.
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
            (DEL_ATTENDEE, {"id": "5"}),      # the event DELETE has been skipped until here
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
    """The visit creates one or several events and then an attendee of the last one. The DELETE deletes the previous
    event, which has no attendees; if there is only one, the DELETE is skipped and the visit ends (MAX_SKIPPED)."""
    # high max_steps: with 10, a visit that created 9 events ended before the DELETE (2 out of 25, verifier)
    model = {**EVENT_MODEL, "max_steps": 200,
             "transitions": {ADD_EVENT: {ADD_EVENT: 0.5, ADD_ATTENDEE: 0.5},
                             ADD_ATTENDEE: {DEL_EVENT: 1.0},
                             DEL_EVENT: {END: 1.0}}}
    walks = walk(tmp_path, model, sessions=40)
    seen = set()
    for visit in walks:
        events = [str(step["id"]) for step in visit["steps"] if step["state"] == ADD_EVENT]
        states = [step["state"] for step in visit["steps"]]
        assert visit["steps"][len(events)]["params"] == {"eventId": events[-1]}   # the attendee belongs to the last one
        if len(events) == 1:
            assert states == [ADD_EVENT, ADD_ATTENDEE]
        else:
            assert states == [ADD_EVENT] * len(events) + [ADD_ATTENDEE, DEL_EVENT]
            assert visit["steps"][-1]["params"] == {"event_id": events[-2]}
        seen.add(len(events) == 1)
    assert seen == {True, False}


@needs_groovy
def test_a_nested_body_reference_makes_the_pet_wait_for_its_visit(tmp_path):
    """PetClinic: the visit carries "pet": {"id": 12} in the body; the pet is not deleted until the visit is deleted
    (here there is no DELETE of visits: the session's pet is never deleted), and the owner waits for the pet."""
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
    """Two POSTs create pets (/api/pets and /api/owners/{ownerId}/pets). The session has only created the owner's one:
    the visit is a child of that one, not of /api/pets (even if the body says "pet": {"id": 12} for both)."""
    model = {"states": [OWNERS, PETS, "POST /api/pets", FLAT_VISITS],
             "start": {OWNERS: 1.0},
             "transitions": {OWNERS: {PETS: 1.0}, PETS: {FLAT_VISITS: 1.0}, FLAT_VISITS: {END: 1.0}}}
    walks = walk(tmp_path, model, sessions=5, fixed={OWNERS: 7, PETS: 12, FLAT_VISITS: 40},
                 bodies={FLAT_VISITS: {"pet": choice({"id": 1})}})
    for visit in walks:
        assert visit["created"]["/api/visits"] == [{"id": "40", "parents": {"/api/owners/{ownerId}/pets": "12"}}]


@needs_groovy
def test_a_delete_with_two_params_takes_the_parent_of_the_child(tmp_path):
    """E1b of the verifier (addenda 1): the session creates owner 7, pet 12 with ownerId=7 and owner 8.
    DELETE /api/owners/{ownerId}/pets/{petId} with pet 12 carries ownerId=7 (its parent), not 8 (the last one).
    If it carried 8, the app would answer 404, pet 12 would be taken as deleted (T-B4) and owner 7 would be deleted
    with its child alive."""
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
    assert deletes > 0 and not_last > 0     # there are cases where the parent is not the last owner


@needs_groovy
def test_a_get_with_parent_and_child_takes_the_parent_of_the_child(tmp_path):
    """T-B8 (formerly "addenda 1 only applies to DELETEs"): in GET /owners/{ownerId}/pets/{petId} the pet is picked
    first and the owner is its own (stormParentOf), also if the pet belongs to another visit (another thread).
    Before, the owner was the last one of the session: the app gave 404."""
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
    assert gets > 0 and not_last > 0     # there are cases where the owner is not the last one of the session


@needs_groovy
def test_a_delete_with_three_params_takes_each_parent_of_the_child(tmp_path):
    """DELETE /owners/{ownerId}/pets/{petId}/visits/{visitId}: the owner and the pet are the ones the visit has
    recorded, each one by its resource."""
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
    """DELETE /api/carts/{cartId}/items does not say what it deletes (it is not in correlation.deletes): it is never sent."""
    carts = "POST /api/carts"
    clear = "DELETE /api/carts/{cartId}/items"
    model = {"states": [carts, clear, "GET /api/carts/{cartId}"],
             "start": {carts: 1.0}, "transitions": {carts: {clear: 1.0}, clear: {END: 1.0}}}
    walks = walk(tmp_path, model, sessions=5)
    for visit in walks:
        assert [step["state"] for step in visit["steps"]] == [carts]
