"""Realistic bodies (AI layer, by default with --logs; turned off with --no-realistic-bodies or --sin-ia): the body of a request from its DTO in the .jar.

When the logs only store empty bodies ({}), nothing can be learned from them. Then the
body is built with the fields of the class the application expects (the DTO), with synthetic
values that respect the standard Java validations. No real data at all: texts
"storm-<field>" and e-mail addresses at example.com (domain reserved by RFC 2606, it belongs to nobody).

Annotations that are understood (from any Java application, jakarta.* or javax.*):
  - @JsonProperty(access = READ_ONLY)            the field is not sent
  - @Email                                       synthetic e-mail address
  - @Size(min, max)                              text length
  - @DecimalMin / @DecimalMax / @Min / @Max      numeric range
  - @Positive / @PositiveOrZero                  numeric range
  - @Column(unique = true) in an @Entity         the field with the same name cannot be repeated

Not understood: @Pattern and the validations that are methods (@AssertTrue).

Function main.py uses:
- add_dto_bodies(bodies, table, endpoints, classes) -> (changed requests, shapes of the unique fields)
"""
import math
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from traffic_model.payloads import ID_FIELD, default_field_model

# The same annotations exist in javax.* (Java EE) and in jakarta.* (Jakarta EE)
VALIDATION = ("jakarta.validation.constraints.", "javax.validation.constraints.")
PERSISTENCE = ("jakarta.persistence.", "javax.persistence.")
JSON_PROPERTY = "com.fasterxml.jackson.annotation.JsonProperty"

TEXT_PREFIX = "storm-"
EMAIL_PREFIX = "storm."
EMAIL_SUFFIX = "@example.com"


# ---------------------------------------------------------------------------
# 1. Read the annotations of the fields
# ---------------------------------------------------------------------------

def annotation(annotations, *types):
    """The first annotation in `annotations` that is of one of the types (full name), or None."""
    for item in annotations:
        if item["type"] in types:
            return item
    return None


def validation(annotations, simple_name):
    """The `simple_name` validation ("Size", "Min"...), from jakarta.* or javax.*; None if it is not there."""
    return annotation(annotations, *(package + simple_name for package in VALIDATION))


def unique_names(classes):
    """Names of the fields with @Column(unique = true) in the @Entity classes.

    Only the name is looked at: if an entity has @Column(unique = true) on "contact",
    any DTO with a "contact" field inherits it.
    """
    entity_types = [package + "Entity" for package in PERSISTENCE]
    column_types = [package + "Column" for package in PERSISTENCE]
    names = set()
    for info in classes.values():
        if not annotation(info.get("annotations", []), *entity_types):
            continue                        # only entities: a loose @Column does not count
        for field in info["fields"]:
            column = annotation(field.get("annotations", []), *column_types)
            if column and column["values"].get("unique"):
                names.add(field["name"])
    return names


def read_only(annotations):
    """True if the field has @JsonProperty(access = READ_ONLY): the application provides it, it is not sent."""
    json_property = annotation(annotations, JSON_PROPERTY)
    return bool(json_property) and json_property["values"].get("access") == "READ_ONLY"


# ---------------------------------------------------------------------------
# 2. Numbers: the range the validations allow
# ---------------------------------------------------------------------------

def as_number(value):
    """The value of an annotation as a number (the "0.5" of @DecimalMin, the 2 of @Min); None if it is not one."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value                                       # the long of @Min, as is (without losing digits)
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None     # "NaN" or "Infinity" say nothing


def annotated_bounds(annotations, step):
    """(minimum, maximum) the validations say; None where they say nothing.

    With inclusive = false, the limit moves one `step` inwards.
    """
    low = high = None
    for simple_name in ("DecimalMin", "Min"):
        found = validation(annotations, simple_name)
        value = as_number(found["values"].get("value")) if found else None
        if value is not None:
            if not found["values"].get("inclusive", True):
                value += step
            low = value if low is None else max(low, value)
    for simple_name in ("DecimalMax", "Max"):
        found = validation(annotations, simple_name)
        value = as_number(found["values"].get("value")) if found else None
        if value is not None:
            if not found["values"].get("inclusive", True):
                value -= step
            high = value if high is None else min(high, value)
    if validation(annotations, "Positive"):
        low = step if low is None else max(low, step)
    if validation(annotations, "PositiveOrZero"):
        low = 0 if low is None else max(low, 0)
    return low, high


def number_range(model, annotations):
    """The numeric model of default_field_model, with the range narrowed by the validations.

    If the default range does not fit in what they require, it is moved:
      (a) no annotated maximum:  [minimum, minimum + width]  @DecimalMin("500")             -> [500, 599]
      (b) no annotated minimum:  [maximum, maximum]          @DecimalMax("0.5")             -> [0.5, 0.5]
      (c) both, compatible:      [minimum, maximum]          @Positive + @DecimalMax("0.5") -> [0.01, 0.5]
      (d) contradictory:         [minimum, minimum]          @DecimalMin("10") + @DecimalMax("5") -> [10, 10]
    """
    decimals = model["decimals"]
    step = 10 ** -decimals if decimals else 1
    width = model["max"] - model["min"]
    low_a, high_a = annotated_bounds(annotations, step)
    low = model["min"] if low_a is None else max(model["min"], low_a)
    high = model["max"] if high_a is None else min(model["max"], high_a)
    if low > high:
        if high_a is None:                      # (a)
            high = low + width
        elif low_a is None:                     # (b)
            low = high = high_a
        elif low_a <= high_a:                   # (c)
            low, high = low_a, high_a
        else:                                   # (d)
            low = high = low_a
    low, high = inward(low, decimals, up=True), inward(high, decimals, up=False)
    if low > high:                              # no value with those decimals fits in [low, high]
        if low_a is None:
            low = high                          # there is only a maximum: the maximum, which does comply
        else:
            high = low                          # there is a minimum: the minimum, as in (d)
    return {**model, "min": low, "max": high}


def inward(value, decimals, up):
    """Rounds to `decimals` towards the inside of the range: the minimum upwards and the maximum downwards.

    If some value with those decimals meets the validations, the range only has values the
    validation accepts: @DecimalMax("9.5") on an integer -> 9. It is rounded in decimal, not in binary,
    so that 0.57 does not become 0.56. Numbers without decimals stay integers.
    """
    if isinstance(value, float):
        value = repr(round(value, 12))          # removes the noise of subtractions: 0.30000000000000004 -> 0.3
    exact = Decimal(value).quantize(Decimal(1).scaleb(-decimals),
                                    rounding=ROUND_CEILING if up else ROUND_FLOOR)
    return int(exact) if decimals == 0 else float(exact)


# ---------------------------------------------------------------------------
# 3. Texts: a fixed value and the "shape" to make it unique (used by T-3.3 and T-3.4)
# ---------------------------------------------------------------------------

def fixed_value(form, middle="storm"):
    """prefix + middle + suffix, with the length the shape requires.

    With "max" `middle` is kept (in T-3.4 it is the mark that makes the value unique): the prefix is
    shortened first, and `middle` only if it does not fit even without a prefix. With "min", it is padded with "x" right after
    the prefix.
    """
    prefix, suffix = form["prefix"], form["suffix"]
    if form.get("max") is not None:
        high = int(form["max"])
        middle = middle[:max(0, high - len(suffix))]
        prefix = prefix[:max(0, high - len(middle) - len(suffix))]
    value = prefix + middle + suffix
    if form.get("min") is not None and len(value) < int(form["min"]):
        value = prefix + "x" * (int(form["min"]) - len(value)) + middle + suffix
    if form.get("max") is not None:
        value = value[:int(form["max"])]        # if not even the suffix fits, it is cut too
    return value


def text_model(name, annotations):
    """(value, shape) of a String field.

    - without @Email: value "storm-<name>", shape {"prefix": "storm-<name>-", "suffix": ""};
    - with @Email: shape {"prefix": "storm.", "suffix": "@example.com"} and value fixed_value(shape);
    - @Size(min, max): the value is lengthened with "x" up to min and shortened down to max; the shape carries them.
    """
    address = validation(annotations, "Email")
    value = TEXT_PREFIX + name
    if address:
        form = {"prefix": EMAIL_PREFIX, "suffix": EMAIL_SUFFIX}
    else:
        form = {"prefix": value + "-", "suffix": ""}
    size = validation(annotations, "Size")
    if size:
        values = size["values"]
        if values.get("min") is not None:
            form["min"] = int(values["min"])
            value = value.ljust(form["min"], "x")
        if values.get("max") is not None:
            form["max"] = int(values["max"])
            value = value[:form["max"]]
    if address:
        value = fixed_value(form)
    return value, form


# ---------------------------------------------------------------------------
# 4. The DTO body and the replacement in the bodies model
# ---------------------------------------------------------------------------

def dto_body(classes, class_name, unique=frozenset()):
    """(fields, unique shapes) of the DTO `class_name`, or None if the class is not in the .jar.

    fields: {"contact": {"type": "choice", "values": [["storm.storm@example.com", 1.0]], "presence": 1.0},
             "sourceId": {"type": "choice", "values": [[1, 1.0]], "presence": 1.0}, ...}
    unique shapes: {"contact": {"prefix": "storm.", "suffix": "@example.com"}, ...}

    Static and READ_ONLY fields are skipped. Those that cannot be generated (lists, objects) do not go in.
    """
    info = classes.get(class_name)
    if info is None:
        return None
    fields, unique_forms = {}, {}
    for field in info["fields"]:
        name, annotations = field["name"], field.get("annotations", [])
        if field["static"] or read_only(annotations):
            continue
        java_type = field["type"].split(".")[-1]       # java.lang.String -> String
        if java_type == "String":
            value, form = text_model(name, annotations)
            fields[name] = {"type": "choice", "values": [[value, 1.0]], "presence": 1.0}
            if name in unique and not ID_FIELD.search(name):   # an id is provided by the application, not the plan
                unique_forms[name] = form
            continue
        model = default_field_model(name, java_type)
        if model is None:
            continue
        if model["type"] == "number":
            model = number_range(model, annotations)
        fields[name] = model
    return fields, unique_forms


def requests_with_fields(df):
    """{"POST /items", ...}: the requests with some body from the logs (of any status) with fields."""
    result = set()
    if df is None or df.empty or "body" not in df.columns:
        return result
    for method, endpoint, body in zip(df["method"], df["endpoint"], df["body"]):
        if isinstance(body, dict) and body:
            result.add(method + " " + endpoint)
    return result


def add_dto_bodies(bodies, df, endpoints, classes):
    """Replaces in `bodies` the model of the requests that never carry fields in the logs with that of their DTO.

    Only those already in `bodies` (so it does not change which requests carry a body): those from the logs with {}
    and those that are only in the .jar. If the request appears twice in `endpoints`, the first one rules.

    Returns (changed requests, sorted; {request: {field: shape}} of those that have unique fields).
    """
    replaced, forms = [], {}
    if not endpoints or not classes:
        return replaced, forms
    taught = requests_with_fields(df)
    unique = unique_names(classes)
    seen = set()
    for e in endpoints:
        body = e.get("body")
        if not body or not body.get("type"):
            continue
        request = e["method"] + " " + e["endpoint"]
        if request in seen:
            continue                        # it appears twice: the first one rules
        seen.add(request)
        if request not in bodies or request in taught:
            continue                        # it carries no body, or the logs show it: the logs rule
        built = dto_body(classes, body["type"], unique)
        if built is None or not built[0]:
            continue                        # the DTO is not there or has no fields that can be generated
        fields, unique_forms = built
        bodies[request] = fields
        replaced.append(request)
        if unique_forms:
            forms[request] = unique_forms
    return sorted(replaced), forms
