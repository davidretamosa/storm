"""Fake server WITH STATE to test the deletion chain (#4-#7) end to end, without the real apps.

    python tests/stub_apps.py --app petclinic --port 8140 --log received.jsonl [--stop-after 40]

Unlike tools/demo_server.py and bench/echo_server.py (always 200/201, without memory), this one remembers
what has been created and answers like a real app: 404 if the resource is not there, 500 if a parent with
children is deleted (the foreign key), cascade deletion... Four apps, one per server (--app):

- petclinic: owners -> pets -> visits. The POST of a pet and that of a visit give 404 if the parent is not there;
  deleting an owner deletes its pets and their visits.
- event: events <- attendees. Deleting an event that still has attendees gives 500 (the FK).
- emp: the JSON API (/api/employees, 201 with {id}) and the web (/employees, HTML, 200 without id).
- niats: the minimum of a nested reference in the body: POST /api/products with "category": {"id": ...}.

No seeded data: the ids are given by a single counter per app that starts at 100 (like demo_server), so
that a made-up id (1) never exists.

Each request ends up in a JSON line of --log, with the format of bench/echo_server.py (method, endpoint,
path, status, durationMs, body...), which parse_logs reads back.
"""
import argparse
import json
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BENCH_HEADER = "X-Storm-Bench"


class StubApp:
    """An app: the routes (method, template, function) and its state, protected with a single lock."""

    def __init__(self):
        self.lock = threading.Lock()
        self.next_id = 100
        self.routes = []          # (method, template, regex, function)
        self.setup()

    def setup(self):
        raise NotImplementedError

    def route(self, method, template, function):
        pattern = re.compile("^" + re.sub(r"\\\{\w+\\\}", "([^/]+)", re.escape(template)) + "$")
        self.routes.append((method, template, pattern, function))

    def new_id(self):
        value = self.next_id
        self.next_id += 1
        return value

    def endpoints(self):
        """{(method, template)} of all the routes."""
        return {(method, template) for method, template, _, _ in self.routes}

    def match(self, method, path):
        """(template, function, parameters) of the matching route; (None, None, None) if none."""
        path = path.split("?")[0]
        for route_method, template, pattern, function in self.routes:
            found = pattern.match(path)
            if found and route_method == method:
                return template, function, found.groups()
        return None, None, None

    def handle(self, method, path, body):
        """-> (template, or the path if there is none, status, response in bytes, content-type)."""
        template, function, params = self.match(method, path)
        if function is None:
            return path.split("?")[0], 404, b'{"error": "Not Found"}', "application/json"
        try:
            ids = [int(p) for p in params]
        except ValueError:            # /api/pets/abc: like Spring, no resource with that id
            return template, 404, b'{"error": "Not Found"}', "application/json"
        with self.lock:
            status, response = function(body if isinstance(body, dict) else None, *ids)
        if isinstance(response, str):
            return template, status, response.encode(), "text/html"
        return template, status, json.dumps(response).encode(), "application/json"


NOT_FOUND = (404, {"error": "Not Found"})


def as_id(value):
    """The id of a nested reference, as Jackson would read it: 101 and "101" are the same; the rest, None."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class PetClinic(StubApp):
    def setup(self):
        self.owners, self.pets, self.visits = {}, {}, {}
        self.route("POST", "/api/owners", self.create_owner)
        self.route("GET", "/api/owners/{ownerId}", self.get_owner)
        self.route("DELETE", "/api/owners/{ownerId}", self.delete_owner)
        self.route("POST", "/api/owners/{ownerId}/pets", self.create_pet)
        self.route("GET", "/api/owners/{ownerId}/pets/{petId}", self.get_owner_pet)
        self.route("GET", "/api/pets/{petId}", self.get_pet)
        self.route("PUT", "/api/pets/{petId}", self.update_pet)
        self.route("DELETE", "/api/pets/{petId}", self.delete_pet)
        self.route("POST", "/api/visits", self.create_visit)

    def create_owner(self, body):
        owner_id = self.new_id()
        self.owners[owner_id] = {**(body or {}), "id": owner_id}
        return 201, self.owners[owner_id]

    def get_owner(self, body, owner_id):
        return (200, self.owners[owner_id]) if owner_id in self.owners else NOT_FOUND

    def delete_owner(self, body, owner_id):
        if owner_id not in self.owners:
            return NOT_FOUND
        del self.owners[owner_id]
        for pet_id in [p for p, pet in self.pets.items() if pet["ownerId"] == owner_id]:
            self.delete_pet(None, pet_id)            # cascade: pets and their visits
        return 204, {}

    def create_pet(self, body, owner_id):
        if owner_id not in self.owners:
            return NOT_FOUND
        pet_id = self.new_id()
        self.pets[pet_id] = {**(body or {}), "id": pet_id, "ownerId": owner_id}
        return 201, self.pets[pet_id]

    def get_owner_pet(self, body, owner_id, pet_id):
        """T-B8: like the real PetClinic REST, 404 if the pet does not belong to this owner."""
        pet = self.pets.get(pet_id)
        return (200, pet) if pet and pet["ownerId"] == owner_id else NOT_FOUND

    def get_pet(self, body, pet_id):
        return (200, self.pets[pet_id]) if pet_id in self.pets else NOT_FOUND

    def update_pet(self, body, pet_id):
        if pet_id not in self.pets:
            return NOT_FOUND
        self.pets[pet_id] = {**self.pets[pet_id], **(body or {}), "id": pet_id,
                             "ownerId": self.pets[pet_id]["ownerId"]}
        return 200, self.pets[pet_id]

    def delete_pet(self, body, pet_id):
        if pet_id not in self.pets:
            return NOT_FOUND
        del self.pets[pet_id]
        for visit_id in [v for v, visit in self.visits.items() if visit["petId"] == pet_id]:
            del self.visits[visit_id]
        return 204, {}

    def create_visit(self, body):
        pet = (body or {}).get("pet")
        if not isinstance(pet, dict) or "id" not in pet:
            return 400, {"error": "pet is required"}
        pet_id = as_id(pet["id"])
        if pet_id not in self.pets:
            return NOT_FOUND
        visit_id = self.new_id()
        self.visits[visit_id] = {**body, "id": visit_id, "petId": pet_id}
        return 201, self.visits[visit_id]


class PetClinicFK(PetClinic):
    """T-B8: the petclinic with a foreign key, like event: deleting an owner that still has pets gives 500
    (no cascade). Only this app; the default petclinic still deletes in cascade."""

    def delete_owner(self, body, owner_id):
        if owner_id in self.owners and any(pet["ownerId"] == owner_id for pet in self.pets.values()):
            return 500, {"error": "fk_pet_owner"}
        return super().delete_owner(body, owner_id)


class Event(StubApp):
    def setup(self):
        self.events, self.attendees = {}, {}
        self.route("POST", "/api/events/addevent", self.add_event)
        self.route("GET", "/api/events/getevent/{event_id}", self.get_event)
        self.route("DELETE", "/api/events/deleteevent/{event_id}", self.delete_event)
        self.route("POST", "/api/attendees/addattendee/{eventId}", self.add_attendee)
        self.route("DELETE", "/api/attendees/deleteattendee/{attendee_id}", self.delete_attendee)

    def add_event(self, body):
        event_id = self.new_id()
        self.events[event_id] = {**(body or {}), "event_id": event_id}
        return 201, self.events[event_id]

    def get_event(self, body, event_id):
        return (200, self.events[event_id]) if event_id in self.events else NOT_FOUND

    def delete_event(self, body, event_id):
        if event_id not in self.events:
            return NOT_FOUND
        if any(a["eventId"] == event_id for a in self.attendees.values()):
            # The FK attendee.event_id: the database does not let the parent be deleted
            return 500, {"error": "Internal Server Error",
                         "message": "could not execute statement; constraint [fk_attendee_event]"}
        del self.events[event_id]
        return 200, {"deleted": event_id}

    def add_attendee(self, body, event_id):
        if event_id not in self.events:
            return NOT_FOUND
        attendee_id = self.new_id()
        # Without any other field ending in _id: rememberCreatedId takes the first one it finds
        self.attendees[attendee_id] = {**{k: v for k, v in (body or {}).items() if not k.endswith("_id")},
                                       "attendee_id": attendee_id, "eventId": event_id}
        return 201, self.attendees[attendee_id]

    def delete_attendee(self, body, attendee_id):
        if attendee_id not in self.attendees:
            return NOT_FOUND
        del self.attendees[attendee_id]
        return 200, {"deleted": attendee_id}


class Emp(StubApp):
    def setup(self):
        self.employees = {}
        self.route("POST", "/api/employees", self.create_api)
        self.route("GET", "/api/employees/{id}", self.get_api)
        self.route("PUT", "/api/employees/{id}", self.update_api)
        self.route("DELETE", "/api/employees/{id}", self.delete_api)
        self.route("POST", "/employees", self.create_web)
        self.route("GET", "/employees/{id}", self.get_web)

    def create_api(self, body):
        employee_id = self.new_id()
        self.employees[employee_id] = {**(body or {}), "id": employee_id}
        return 201, self.employees[employee_id]

    def get_api(self, body, employee_id):
        return (200, self.employees[employee_id]) if employee_id in self.employees else NOT_FOUND

    def update_api(self, body, employee_id):
        if employee_id not in self.employees:
            return NOT_FOUND
        self.employees[employee_id] = {**self.employees[employee_id], **(body or {}), "id": employee_id}
        return 200, self.employees[employee_id]

    def delete_api(self, body, employee_id):
        if employee_id not in self.employees:
            return NOT_FOUND
        del self.employees[employee_id]
        return 204, {}

    def create_web(self, body):
        # The web form: creates the employee and returns a page, without the id
        employee_id = self.new_id()
        self.employees[employee_id] = {**(body or {}), "id": employee_id}
        return 200, "<html><body><p>Employee saved</p></body></html>"

    def get_web(self, body, employee_id):
        if employee_id not in self.employees:
            return 404, "<html><body><p>Not found</p></body></html>"
        return 200, f"<html><body><p>Employee {employee_id}</p></body></html>"


class Niats(StubApp):
    def setup(self):
        self.categories, self.products = {}, {}
        self.route("POST", "/api/categories", self.create_category)
        self.route("POST", "/api/products", self.create_product)
        self.route("GET", "/api/products/{id}", self.get_product)

    def create_category(self, body):
        category_id = self.new_id()
        self.categories[category_id] = {**(body or {}), "id": category_id}
        return 201, self.categories[category_id]

    def create_product(self, body):
        category = (body or {}).get("category")
        if not isinstance(category, dict) or "id" not in category:
            return 400, {"error": "category is required"}
        if as_id(category["id"]) not in self.categories:
            return NOT_FOUND
        product_id = self.new_id()
        self.products[product_id] = {**body, "id": product_id}
        return 201, self.products[product_id]

    def get_product(self, body, product_id):
        return (200, self.products[product_id]) if product_id in self.products else NOT_FOUND


APPS = {"petclinic": PetClinic, "petclinic-fk": PetClinicFK, "event": Event, "emp": Emp, "niats": Niats}

_write_lock = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    app = None    # the StubApp this server serves
    out = None    # the log file, open

    def handle_request(self):
        started = time.time()
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw) if raw else None
        except ValueError:
            body = None
        endpoint, status, response, content_type = self.app.handle(self.command, self.path, body)
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)
        self.record(started, endpoint, status, raw, body, response)

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = handle_request

    def record(self, started, endpoint, status, raw, body, response):
        """A line like those of bench/echo_server.py."""
        if self.out is None:
            return
        line = {
            "timestamp": datetime.fromtimestamp(started, timezone.utc).isoformat(timespec="milliseconds")
                         .replace("+00:00", "Z"),
            "timestampKind": "start",
            "requestId": str(uuid.uuid4()),
            "sessionId": self.headers.get(BENCH_HEADER) or self.headers.get("X-Session-Id"),
            "userId": None,
            "method": self.command,
            "endpoint": endpoint,
            "path": self.path,
            "status": status,
            "durationMs": round((time.time() - started) * 1000),
            "requestSizeBytes": len(raw),
            "responseSizeBytes": len(response),
            "body": body if isinstance(body, dict) else None,
            "appSessionId": self.headers.get("X-Session-Id"),
        }
        with _write_lock:
            self.out.write(json.dumps(line, ensure_ascii=False) + "\n")
            self.out.flush()

    def log_message(self, *args):
        pass


class StubServer:
    """The server in a thread: `with StubServer("event", 8141, log) as server: ...`; server.app is the state."""

    def __init__(self, app, port, log=None):
        self.app = APPS[app]()
        self.port = port
        self.log = log

    def __enter__(self):
        self.out = open(self.log, "w", encoding="utf-8") if self.log else None
        handler = type("StubHandler", (Handler,), {"app": self.app, "out": self.out})
        self.server = ThreadingHTTPServer(("127.0.0.1", self.port), handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        if self.out:
            self.out.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Fake server with state (petclinic, event, emp, niats).")
    parser.add_argument("--app", required=True, choices=sorted(APPS))
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--log", help="JSON Lines file where each request is written")
    parser.add_argument("--stop-after", type=float, help="stop by itself after these seconds")
    opts = parser.parse_args(argv)
    with StubServer(opts.app, opts.port, opts.log) as stub:
        print(f"{opts.app} listening on http://127.0.0.1:{opts.port}", flush=True)
        try:
            if opts.stop_after:
                time.sleep(opts.stop_after)
            else:
                stub.thread.join()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
