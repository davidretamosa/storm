"""Valores que cumplen las reglas de validación del DTO (@Pattern, @Size, @Min, @Email, @JsonFormat...).

El .jar de prueba está compilado desde tests/fixtures/validation-app/src (anotaciones y Spring simulados).
"""
import re
from pathlib import Path

from jar_parser.parser import parse_jar
from traffic_model.payloads import (build_body_models, format_java_date, drop_typed_links, jar_header_models, jar_path_params, jar_query_params,
                                    schema_field_model, simple_value)
from traffic_model.regex_sample import sample

JAR = str(Path(__file__).parent / "fixtures" / "validation-app" / "validation-app.jar")


def models():
    return build_body_models(None, parse_jar(JAR))


def only(model):
    """El único valor posible de un campo 'choice'."""
    assert len(model["values"]) == 1
    return model["values"][0][0]


def test_regex_sample_matches_the_pattern():
    for pattern in [r"^[0-9]*$", r"\d{10}", r"[A-Z]{2}\d{22}", r"^(\+34)?[6-9][0-9]{8}$", r"[a-z]+@[a-z]+\.com", r"^[^@]+$"]:
        assert re.fullmatch(pattern, sample(pattern)), pattern


def test_regex_sample_tries_to_fit_the_length():
    value = sample(r"^[0-9]*$", 10, 20)
    assert 10 <= len(value) <= 20


def test_regex_sample_gives_up_on_java_only_syntax():
    assert sample(r"\p{Alpha}+") is None


def test_java_date_patterns():
    assert format_java_date("dd/MM/yyyy", 2030, 6, 15) == "15/06/2030"
    assert format_java_date("yyyy-MM-dd'T'HH:mm:ss", 2026, 1, 2) == "2026-01-02T14:30:45"
    assert format_java_date("d MMM yy", 2026, 3, 5) == "5 Mar 26"


def test_parser_reads_validation_rules_from_fields_and_getters():
    endpoints = {e["endpoint"]: e for e in parse_jar(JAR)}
    owner = endpoints["/api/owners"]["body"]["schema"]
    assert owner["firstName"]["rules"] == {"min_len": 1, "max_len": 30}              # anotación en el campo
    assert owner["telephone"]["rules"]["pattern"] == "^[0-9]*$"                       # anotación en el getter
    assert owner["telephone"]["rules"]["max_len"] == 20
    assert "id" in owner                                                              # campo heredado
    booking = endpoints["/api/bookings"]["body"]["schema"]
    assert booking["roomNumber"]["rules"] == {"min": 1, "max": 9}
    assert booking["checkIn"]["rules"] == {"future": True, "format": "dd/MM/yyyy"}
    assert booking["status"]["enum"] == ["ACTIVE", "CLOSED"]


def test_owner_phone_matches_its_pattern():
    owner = models()["POST /api/owners"]
    assert re.fullmatch(r"^[0-9]*$", only(owner["telephone"]))
    assert re.fullmatch(r"\d{10}", only(owner["telephone"]))      # la regla de la entidad Owner también
    assert 1 <= len(only(owner["firstName"])) <= 30


def test_rules_of_the_entity_with_the_same_name_are_added():
    """El DTO (OwnerDto) solo pide dígitos; la entidad (Owner) pide exactamente 10 y @Digits(integer=5)."""
    owner = {e["endpoint"]: e for e in parse_jar(JAR)}["/api/owners"]["body"]["schema"]
    assert owner["telephone"]["rules"]["pattern"] == "^[0-9]*$"
    assert owner["telephone"]["rules"]["patterns"] == ["\\d{10}"]
    assert re.fullmatch(r"\d{5}", only(models()["POST /api/owners"]["zip"]))


def test_numbers_and_dates_follow_the_rules():
    booking = models()["POST /api/bookings"]
    assert (booking["roomNumber"]["min"], booking["roomNumber"]["max"]) == (1, 9)
    dates = [value for value, _ in booking["checkIn"]["values"]]
    assert dates[0] == "15/06/2030"                           # dd/MM/yyyy y en el futuro
    assert len(set(dates)) == 365                             # una fecha distinta por día: sin 409 por reservas repetidas
    assert dates[1] == "16/06/2030" and dates[-1] == "14/06/2031"
    assert all(re.fullmatch(r"\d\d/\d\d/(2030|2031)", value) for value in dates)
    assert re.fullmatch(r"[^@]+@[^@]+\.[a-z]+", only(booking["guestEmail"]))
    assert [value for value, _ in booking["status"]["values"]] == ["ACTIVE", "CLOSED"]


def test_lists_are_empty_unless_the_dto_asks_for_elements():
    vet = models()["POST /api/vets"]
    assert only(vet["specialties"]) == []                    # @NotNull: vale una lista vacía
    booking = models()["POST /api/bookings"]
    assert only(booking["extras"]) == [{"id": 1, "name": "test"}]   # @NotEmpty: un elemento
    assert only(booking["main"]) == {"id": 1, "name": "test"}       # objeto anidado obligatorio (@NotNull)
    assert "optionalRef" not in booking                              # objeto anidado opcional: se omite (suele ser una referencia a otra entidad)


def test_unknown_types_are_still_skipped():
    assert schema_field_model("thing", {"type": "Object", "rules": {}}) is None


def test_entity_of_dto_names():
    from jar_parser.parser import entity_of
    classes = {name: {} for name in ["a.Owner", "a.OwnerDto", "a.OwnerFieldsDto", "a.PetType", "a.PetTypeDto", "a.Thing"]}
    assert entity_of(classes, "a.OwnerDto") == "a.Owner"
    assert entity_of(classes, "a.OwnerFieldsDto") == "a.Owner"      # OwnerFields -> Owner
    assert entity_of(classes, "a.PetTypeDto") == "a.PetType"
    assert entity_of(classes, "a.Thing") is None                    # no es un DTO
    assert entity_of({"a.OwnerDto": {}}, "a.OwnerDto") is None      # sin entidad


def test_past_dates_go_backwards():
    model = schema_field_model("birthDate", {"type": "LocalDate", "rules": {}})
    dates = [value for value, _ in model["values"]]
    assert dates[0] == "2020-06-15" and dates[1] == "2020-06-14"


# ---------------------------------------------------------------------------
# Cabeceras y parámetros de consulta obligatorios (@RequestHeader, @RequestParam)
# ---------------------------------------------------------------------------

def cart():
    return {e["endpoint"]: e for e in parse_jar(JAR)}["/api/cart"]


def test_parser_reads_only_the_required_headers_and_params():
    endpoint = cart()
    assert [h["name"] for h in endpoint["headers"]] == ["X-Owner-Id"]
    # page (required=false), size (defaultValue) y note (Optional) no hacen falta; kind usa name = "kind"
    assert [q["name"] for q in endpoint["query"]] == ["keyword", "kind"]
    assert endpoint["query"][1]["enum"] == ["ACTIVE", "CLOSED"]


def test_endpoints_without_inputs_have_empty_lists():
    owners = {e["endpoint"]: e for e in parse_jar(JAR)}["/api/owners"]
    assert owners["headers"] == [] and owners["query"] == []


def test_required_inputs_get_a_valid_value():
    assert jar_header_models(parse_jar(JAR), {}) == {"GET /api/cart": [[{"X-Owner-Id": ["1"]}, 1.0]]}
    assert jar_query_params(parse_jar(JAR), {}) == {"GET /api/cart": [["keyword=test&kind=ACTIVE", 1.0]]}


def test_simple_values_by_type_and_name():
    assert simple_value("productId", "java.lang.Long") == "1"
    assert simple_value("page", "int") == "0"
    assert simple_value("size", "int") == "10"
    assert simple_value("active", "boolean") == "true"
    assert simple_value("email", "java.lang.String") == "test@example.com"
    assert simple_value("X-User-Id", "java.lang.String") == "1"              # un id en texto: la app lo busca
    assert simple_value("keyword", "java.lang.String") == "test"
    assert re.fullmatch(r"\d{4}-\d\d-\d\d", simple_value("from", "java.time.LocalDate"))


def test_inputs_from_the_logs_are_kept_and_completed():
    endpoints = parse_jar(JAR)
    queries = jar_query_params(endpoints, {"GET /api/cart": [["keyword=shoes", 0.7], ["keyword=bags&kind=CLOSED", 0.3]]})
    assert queries["GET /api/cart"] == [["keyword=shoes&kind=ACTIVE", 0.7], ["keyword=bags&kind=CLOSED", 0.3]]
    headers = jar_header_models(endpoints, {"GET /api/cart": [[{"x-owner-id": ["7"], "accept": ["*/*"]}, 1.0]]})
    assert headers["GET /api/cart"] == [[{"x-owner-id": ["7"], "accept": ["*/*"]}, 1.0]]


# ---------------------------------------------------------------------------
# Parámetros de ruta que no son ids ({status} booleano, enums, fechas)
# ---------------------------------------------------------------------------

def test_parser_reads_the_type_of_the_path_variables():
    endpoints = {e["endpoint"]: e for e in parse_jar(JAR)}
    assert endpoints["/api/items/completed/{status}"]["path_types"]["status"]["type"] == "boolean"
    assert endpoints["/api/items/{itemId}"]["path_types"]["itemId"]["type"] == "java.lang.Long"
    assert endpoints["/api/items/kind/{kind}"]["path_types"]["kind"]["enum"] == ["ACTIVE", "CLOSED"]


def test_boolean_and_enum_path_params_get_their_own_values_but_ids_do_not():
    params = jar_path_params(parse_jar(JAR), {})
    assert params["GET /api/items/completed/{status}"] == {"status": [["true", 0.5], ["false", 0.5]]}
    assert params["GET /api/items/kind/{kind}"] == {"kind": [["ACTIVE", 0.5], ["CLOSED", 0.5]]}
    assert "GET /api/items/{itemId}" not in params                         # un Long sí puede ser un id


def test_path_params_learned_from_the_logs_win():
    existing = {"GET /api/items/completed/{status}": {"status": [["false", 1.0]]}}
    assert "GET /api/items/completed/{status}" not in jar_path_params(parse_jar(JAR), existing)


def test_typed_params_are_removed_from_the_correlation():
    correlation = {"path_resources": {"GET /api/items/completed/{status}": {"status": "/api/items"},
                                      "GET /api/items/{itemId}": {"itemId": "/api/items"}}}
    drop_typed_links(correlation, jar_path_params(parse_jar(JAR), {}))
    assert correlation["path_resources"] == {"GET /api/items/{itemId}": {"itemId": "/api/items"}}
