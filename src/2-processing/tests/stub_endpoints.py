"""The endpoints of the tests/stub_apps.py apps, with the shape jar_parser.parser.parse_jar returns.

They are used to generate the plan «with the .jar alone» (as Nerea does) without any real .jar:

    monkeypatch.setattr(main, "parse_jar", lambda path: endpoints_of("petclinic"))

The bodies carry `fields` (name -> Java type) and `schema` (types and rules), like those of parse_jar. The
references to another resource (`"pet": {"id": ...}`) are nested objects with `required`: without it, payloads.py
does not send them.
"""
import copy


def text(required=False):
    return {"type": "String", "rules": {"required": True} if required else {}}


def number(java_type="Integer"):
    return {"type": java_type, "rules": {}}


def date():
    return {"type": "LocalDate", "rules": {}}


def reference(class_name):
    """A required nested object that only carries the resource id: {"id": ...}."""
    return {"type": class_name, "fields": {"id": number()}, "rules": {"required": True}}


def body(class_name, schema):
    return {
        "type": f"com.stub.dto.{class_name}",
        "fields": {name: entry["type"] for name, entry in schema.items()},
        "schema": schema,
    }


def endpoint(method, path, request_body=None, controller="StubController", handler="handle"):
    return {"method": method, "endpoint": path, "controller": f"com.stub.controller.{controller}",
            "handler": handler, "body": request_body}


OWNER = body("OwnerFieldsDto", {"firstName": text(True), "lastName": text(True), "address": text(),
                                "city": text(), "telephone": text()})
PET = body("PetFieldsDto", {"name": text(True), "birthDate": date()})
VISIT = body("VisitDto", {"date": date(), "description": text(True), "pet": reference("PetDto")})

EVENT = body("Event", {"name": text(True), "location": text(), "date": date()})
ATTENDEE = body("Attendee", {"name": text(True), "email": text()})

EMPLOYEE = body("Employee", {"firstName": text(True), "lastName": text(True), "email": text()})

CATEGORY = body("Category", {"name": text(True)})
PRODUCT = body("Product", {"name": text(True), "price": number("BigDecimal"), "category": reference("Category")})

ENDPOINTS = {
    "petclinic": [
        endpoint("POST", "/api/owners", OWNER),
        endpoint("GET", "/api/owners/{ownerId}"),
        endpoint("DELETE", "/api/owners/{ownerId}"),
        endpoint("POST", "/api/owners/{ownerId}/pets", PET),
        endpoint("GET", "/api/owners/{ownerId}/pets/{petId}"),
        endpoint("GET", "/api/pets/{petId}"),
        endpoint("PUT", "/api/pets/{petId}", PET),
        endpoint("DELETE", "/api/pets/{petId}"),
        endpoint("POST", "/api/visits", VISIT),
    ],
    "event": [
        endpoint("POST", "/api/events/addevent", EVENT),
        endpoint("GET", "/api/events/getevent/{event_id}"),
        endpoint("DELETE", "/api/events/deleteevent/{event_id}"),
        endpoint("POST", "/api/attendees/addattendee/{eventId}", ATTENDEE),
        endpoint("DELETE", "/api/attendees/deleteattendee/{attendee_id}"),
    ],
    "emp": [
        endpoint("POST", "/api/employees", EMPLOYEE),
        endpoint("GET", "/api/employees/{id}"),
        endpoint("PUT", "/api/employees/{id}", EMPLOYEE),
        endpoint("DELETE", "/api/employees/{id}"),
        endpoint("POST", "/employees", EMPLOYEE, controller="EmployeeWebController"),
        endpoint("GET", "/employees/{id}", controller="EmployeeWebController"),
    ],
    "niats": [
        endpoint("POST", "/api/categories", CATEGORY),
        endpoint("POST", "/api/products", PRODUCT),
        endpoint("GET", "/api/products/{id}"),
    ],
}

# T-B8: the petclinic with FK has the same routes as the petclinic
ENDPOINTS["petclinic-fk"] = list(ENDPOINTS["petclinic"])

# Like parse_jar: sorted by path and method
for _app in ENDPOINTS.values():
    _app.sort(key=lambda e: (e["endpoint"], e["method"]))


def endpoints_of(app):
    """A new copy (the chain may modify the list it receives)."""
    return copy.deepcopy(ENDPOINTS[app])
