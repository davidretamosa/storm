"""Data of each request: the values of the path {id}s and the JSON bodies.

Everything is stored as "distributions": lists [value, probability]. JMeter picks a value
at random with those probabilities, so the requests look like the real ones without repeating.

Functions main.py uses:
- build_path_params(table)            -> values of the {id}s        (section 2)
- build_body_models(table, endpoints) -> what each body looks like  (sections 3 and 4)
"""
import datetime
import json
import re
from collections import Counter
from decimal import Decimal

from traffic_model.status_filter import successful_rows
from traffic_model.regex_sample import sample as regex_sample

# A {parameter} inside a path: in "/api/accounts/{id}" it finds "id"
PATH_PARAM = re.compile(r"\{(\w+)\}")

# Fields that are identifiers: "id", "userId", "fromAccountId", "account_id"...
# They are taken from the seen values (not from a range) so as not to make up ids that do not exist.
ID_FIELD = re.compile(r"(^id$|Id$|_id$)")

# At most the 50 most frequent values of each field are kept
MAX_VALUES = 50


# ---------------------------------------------------------------------------
# 1. Common tool: from a list of values to [value, probability]
# ---------------------------------------------------------------------------

def distribution(values):
    """["3", "4", "3"] -> [["3", 0.67], ["4", 0.33]] (the MAX_VALUES most frequent)."""
    counts = Counter()
    for value in values:
        # Its JSON text version is counted, so that objects and lists can be counted too
        key = json.dumps(value, sort_keys=True, ensure_ascii=False)
        if "${" in key:
            continue  # JMeter interprets ${...}: these values cannot go into the plan
        counts[key] += 1

    top = counts.most_common(MAX_VALUES)
    total = sum(count for _, count in top)

    result = []
    for key, count in top:
        result.append([json.loads(key), count / total])
    return result


# ---------------------------------------------------------------------------
# 2. Path {id}s: /api/accounts/{id} -> which numbers are used
# ---------------------------------------------------------------------------

def path_regex(endpoint):
    """'/api/accounts/{id}/deposit' -> pattern that captures id = 3 in '/api/accounts/3/deposit'."""
    pattern = ""
    for part in re.split(r"(\{\w+\})", endpoint):   # ["/api/accounts/", "{id}", "/deposit"]
        if PATH_PARAM.fullmatch(part):
            name = part[1:-1]                        # "{id}" -> "id"
            pattern += f"(?P<{name}>[^/]+)"          # any text without "/", named "id"
        else:
            pattern += re.escape(part)               # texto fijo, tal cual
    return re.compile("^" + pattern + "$")


def build_path_params(df, only_2xx=False):
    """For each request with {parameters}, the values seen in the 'path' column and their frequency:

    {"GET /api/accounts/{id}": {"id": [["3", 0.4], ["1", 0.3], ...]}, ...}

    With only_2xx=True (usual traffic, by default; turned off with --no-habitual-traffic or --sin-ia), the values come only from 2xx responses
    (and from the lines without a code), except for the requests that have no 2xx at all.

    Without logs it returns {}: JMeter will use 1.
    """
    result = {}
    if df is None or df.empty:
        return result

    for (method, endpoint), group in df.groupby(["method", "endpoint"]):
        params = PATH_PARAM.findall(endpoint)        # "/api/accounts/{id}" -> ["id"]
        if not params:
            continue                                 # path without {parameters}: nothing to do

        if only_2xx:
            # Only the {id}s of the requests the app accepted; if a request has no
            # 2xx at all, it stays whole (otherwise, it would disappear from the plan)
            accepted = successful_rows(group)
            if not accepted.empty:
                group = accepted

        # We take the value of each parameter from each concrete path in the log
        regex = path_regex(endpoint)
        values = {}
        for name in params:
            values[name] = []
        for path in group["path"].dropna():          # "/api/accounts/3", "/api/accounts/4"...
            path = path.split("?")[0]                # "/api/accounts/1/transactions?page=0" -> without "?page=0"
            match = regex.match(path)
            if match:
                for name in params:
                    values[name].append(match[name])  # "3", "4"...

        request = method + " " + endpoint
        result[request] = {}
        for name in params:
            result[request][name] = distribution(values[name])
    return result

def build_query_params(df):
    """Learns the combinations of query parameters per request."""
    result = {}

    if df is None or df.empty or "query" not in df.columns:
        return result

    for (method, endpoint), group in df.groupby(["method", "endpoint"]):
        values = group["query"].fillna("").tolist()

        # We only model requests with query parameters
        if any(values):
            request = method + " " + endpoint
            result[request] = distribution(values)

    return result

# ---------------------------------------------------------------------------
# 3. Bodies from the logs: what each field looks like
# ---------------------------------------------------------------------------

def build_body_models(df, endpoints=None, only_2xx=False):
    """What the body of each request looks like, field by field:

    {"POST /api/transfers": {"amount":  {"type": "number", "min": 5.2, "max": 250.0, "decimals": 2, "presence": 1.0},
                             "concept": {"type": "choice", "values": [["luz", 0.5], ...], "presence": 1.0}}}

    - number:   a random value between the minimum and the maximum seen (amounts, quantities).
    - choice:   one of the seen values, according to its frequency (texts, ids, objects).
    - presence: in what share of the bodies the field appears (1.0 = in all of them).

    If the .jar is passed (endpoints), the requests WITHOUT any body in the logs generate it
    from their DTO (section 4). If there are bodies in the logs, the logs rule.
    With only_2xx=True (AI layer), each request with 2xx bodies that carry fields uses only those bodies.
    """
    result = models_from_logs(df)
    if only_2xx:
        # The requests without 2xx bodies with fields keep the model of all the rows
        good = models_from_logs(successful_rows(df))
        for request, fields in good.items():
            if fields:
                result[request] = fields
    if endpoints:
        add_bodies_from_dto(result, endpoints)
    return result


def models_from_logs(df):
    """Model of each field from the bodies seen in the logs."""
    result = {}
    if df is None or df.empty or "body" not in df.columns:
        return result

    with_body = df.dropna(subset=["body"])           # only the requests that carry a body
    for (method, endpoint), group in with_body.groupby(["method", "endpoint"]):
        bodies = []
        for body in group["body"]:
            if isinstance(body, dict):
                bodies.append(body)
        if not bodies:
            continue

        # We gather the values of each field: {"amount": [55.6, 200.0, ...], "concept": ["luz", ...]}
        values = {}
        for body in bodies:
            for name, value in body.items():
                if name not in values:
                    values[name] = []
                values[name].append(value)

        fields = {}
        for name, field_values in values.items():
            presence = len(field_values) / len(bodies)
            fields[name] = field_model(name, field_values, presence)
        result[method + " " + endpoint] = fields
    return result


def field_model(name, values, presence):
    """Model of a field: "number" if all its values are numbers (and it is not an id), otherwise "choice"."""
    numbers = []
    for value in values:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            numbers.append(value)

    all_numbers = len(numbers) == len(values)
    if all_numbers and not ID_FIELD.search(name):
        decimals = 0
        for number in numbers:
            decimals = max(decimals, decimals_of(number))
        return {
            "type": "number",
            "min": min(numbers),
            "max": max(numbers),
            "decimals": min(2, decimals),   # at most 2 decimals (cents)
            "presence": presence,
        }
    return {"type": "choice", "values": distribution(values), "presence": presence}


def decimals_of(value):
    """55.6 -> 1 ; 200.25 -> 2 ; 3 -> 0."""
    exponent = Decimal(str(value)).as_tuple().exponent
    if not isinstance(exponent, int):
        return 0                            # infinity or "not a number"
    return max(0, -exponent)


# ---------------------------------------------------------------------------
# 4. Bodies from the .jar: if there is none in the logs, from the DTO fields
# ---------------------------------------------------------------------------

NUMBER_TYPES = {"int", "long", "short", "byte", "Integer", "Long", "Short", "Byte", "BigInteger"}
DECIMAL_TYPES = {"double", "float", "Double", "Float", "BigDecimal"}


def add_bodies_from_dto(result, endpoints):
    """Adds to `result` the body of the requests that have none in the logs,
    from the fields of their DTO."""
    for e in endpoints:
        if not e["body"] or not e["body"]["fields"]:
            continue                        # the request carries no body
        request = e["method"] + " " + e["endpoint"]
        if request in result:
            continue                        # it already has bodies from the logs: the logs rule

        fields = {}
        schema = e["body"].get("schema")
        if schema:
            # With the .jar schema: types, lists, objects and validation rules
            for name, entry in schema.items():
                model = schema_field_model(name, entry)
                if model is not None:
                    fields[name] = model
        else:
            for name, java_type in e["body"]["fields"].items():   # {"amount": "BigDecimal", ...}
                model = default_field_model(name, java_type)
                if model is not None:
                    fields[name] = model
        if fields:
            result[request] = fields


def default_field_model(name, java_type):
    """Model of a field without examples, according to its Java type. None if we do not know how to generate it.

    They are ASSUMPTIONS (not app data): see GUIA.md, section 5.
    """
    if ID_FIELD.search(name) and java_type in NUMBER_TYPES:
        return {"type": "choice", "values": [[1, 1.0]], "presence": 1.0}       # an id that usually exists
    if java_type in NUMBER_TYPES:
        return {"type": "number", "min": 1, "max": 100, "decimals": 0, "presence": 1.0}
    if java_type in DECIMAL_TYPES:
        return {"type": "number", "min": 1, "max": 100, "decimals": 2, "presence": 1.0}
    if java_type == "String":
        return {"type": "choice", "values": [["test", 1.0]], "presence": 1.0}
    if java_type in ("boolean", "Boolean"):
        return {"type": "choice", "values": [[True, 0.5], [False, 0.5]], "presence": 1.0}
    if java_type == "LocalDate":
        return {"type": "choice", "values": [["2026-01-01", 1.0]], "presence": 1.0}
    if java_type == "LocalDateTime":
        return {"type": "choice", "values": [["2026-01-01T12:00:00", 1.0]], "presence": 1.0}
    return None                             # lists, nested objects...: not generated


# ---------------------------------------------------------------------------
# 5. Bodies from the .jar with their validation rules (@Pattern, @Size, @Min, @Email...)
# ---------------------------------------------------------------------------

# Sample date: neither past nor future if the DTO says nothing; 2030 if it requires @Future; 2020 if it requires @Past
SAMPLE_DATES = {"neutral": (2026, 6, 15), "future": (2030, 6, 15), "past": (2020, 6, 15)}
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December"]
DATE_TYPES = {"LocalDate", "LocalDateTime", "LocalTime", "Instant", "OffsetDateTime", "ZonedDateTime", "Date"}
TEXT_TYPES = {"String", "CharSequence", "UUID"}


def format_java_date(pattern, year, month, day):
    """Writes a date (at 14:30:45) with a Java pattern: 'dd/MM/yyyy' -> '15/06/2030'."""
    out = []
    i = 0
    while i < len(pattern):
        char = pattern[i]
        if char == "'":                                   # texto literal entre comillas simples
            end = pattern.find("'", i + 1)
            if end == -1:
                break
            out.append(pattern[i + 1:end] or "'")
            i = end + 1
            continue
        if not char.isalpha():
            out.append(char)
            i += 1
            continue
        count = 1
        while i + count < len(pattern) and pattern[i + count] == char:
            count += 1
        i += count
        if char in "yu":
            out.append(f"{year % 100:02d}" if count == 2 else f"{year:0{count}d}")
        elif char in "ML":
            out.append(MONTHS[month - 1][:3] if count == 3 else MONTHS[month - 1] if count > 3 else f"{month:0{count}d}")
        elif char == "d":
            out.append(f"{day:0{count}d}")
        elif char == "H":
            out.append(f"{14:0{count}d}")
        elif char == "h":
            out.append(f"{2:0{count}d}")
        elif char == "m":
            out.append(f"{30:0{count}d}")
        elif char == "s":
            out.append(f"{45:0{count}d}")
        elif char == "S":
            out.append("0" * count)
        elif char == "a":
            out.append("PM")
        elif char == "X":
            out.append("Z")
        elif char in "Zx":
            out.append("+0000")
        else:
            out.append(char * count)
    return "".join(out)


DATE_VARIETY = 365   # how many different dates are spread (one year)


def date_values(java_type, rules, name=""):
    """Different dates for a date field, one per day over a year.

    With a single fixed date, apps with a calendar (bookings, appointments) answer 409 as soon as
    that day is taken. The dates go forwards (backwards if the DTO requires @Past or it is a date of birth).
    """
    values = []
    for offset in range(DATE_VARIETY):
        value = date_value(java_type, rules, name, offset)
        if value not in values:
            values.append(value)
    return values


def date_value(java_type, rules, name="", offset=0):
    """Sample date or date-time, with the format @JsonFormat asks for and respecting @Future/@Past.

    offset: days away from the base date (forwards, or backwards if it is a past date).
    """
    past = rules.get("past") or re.search(r"birth|dob", name, re.IGNORECASE)
    kind = "future" if rules.get("future") else "past" if past else "neutral"
    base = datetime.date(*SAMPLE_DATES[kind])
    day_date = base - datetime.timedelta(days=offset) if kind == "past" else base + datetime.timedelta(days=offset)
    year, month, day = day_date.year, day_date.month, day_date.day
    if rules.get("format"):
        return format_java_date(rules["format"], year, month, day)
    date = f"{year}-{month:02d}-{day:02d}"
    if java_type == "LocalDate":
        return date
    if java_type == "LocalTime":
        return "14:30:45"
    if java_type == "LocalDateTime":
        return date + "T14:30:45"
    return date + "T14:30:45Z"                  # Instant, OffsetDateTime, ZonedDateTime, Date


def text_value(java_type, name, rules):
    """A text that meets @Pattern, @Email and @Size."""
    min_len = rules.get("min_len", 0)
    max_len = rules.get("max_len")
    if java_type == "UUID":
        return "123e4567-e89b-12d3-a456-426614174000"
    patterns = ([rules["pattern"]] if rules.get("pattern") else []) + rules.get("patterns", [])
    if rules.get("digits") and not patterns:
        patterns = [r"\d{%d}" % rules["digits"]]       # @Digits on a text: exactly those digits
    if patterns:
        # A text that matches all the expressions at once
        for pattern in patterns:
            value = regex_sample(pattern, min_len, max_len)
            if value is not None and all(re.fullmatch(other, value) for other in patterns):
                return value
    if rules.get("email") or "email" in name.lower() and not rules.get("pattern"):
        value = "test@example.com"
    else:
        value = "test"
    if len(value) < min_len:
        value = value + "x" * (min_len - len(value))
    if max_len is not None and len(value) > max_len:
        value = value[:max_len]
    return value


def number_model(java_type, rules):
    """Number between the minimum and the maximum the DTO declares (by default, from 1 to 100)."""
    decimal = java_type in DECIMAL_TYPES
    low, high = rules.get("min"), rules.get("max")
    if low is None and high is None:
        low, high = 1, 100
    elif high is None:
        high = low + 99
    elif low is None:
        low = min(1, high)
        if low > high - 1 and high < 1:
            low = high - 99
    if low > high:
        low = high
    if not decimal:
        low, high = int(-(-low // 1)), int(high // 1)
    decimals = min(2, rules.get("decimals", 2)) if decimal else 0
    return {"type": "number", "min": low, "max": high, "decimals": decimals, "presence": 1.0}


def static_value(model):
    """A fixed value from the model of a field (to put inside lists and objects)."""
    if model["type"] == "number":
        value = model["min"]
        return float(value) if model["decimals"] else int(value)
    return model["values"][0][0]


def schema_field_model(name, entry):
    """Model of a field from its entry in the .jar schema. None if we do not know how to generate it."""
    java_type = entry["type"]
    rules = entry.get("rules", {})

    if entry.get("collection"):
        # Empty list, unless the DTO requires at least one element (@NotEmpty, @Size(min=1))
        items = []
        element = entry.get("element")
        if rules.get("min_len", 0) >= 1 and element:
            # The element of a list is always sent (the list already requires it), even if it is an object
            model = schema_field_model(name, dict(element, rules={**element.get("rules", {}), "required": True}))
            if model is not None:
                items = [static_value(model)]
        return {"type": "choice", "values": [[items, 1.0]], "presence": 1.0}

    if entry.get("enum"):
        constants = entry["enum"]
        return {"type": "choice", "values": [[value, 1 / len(constants)] for value in constants], "presence": 1.0}

    if entry.get("fields") is not None:
        # A nested object is usually a reference to another entity ("category": {"category_id": 1}).
        # With a made-up id the app fails (non-existent foreign key), so it is only sent if the DTO
        # requires it (@NotNull); if it is optional it is left out.
        if not rules.get("required"):
            return None
        nested = {}
        for field_name, field_entry in entry["fields"].items():
            model = schema_field_model(field_name, field_entry)
            if model is not None:
                nested[field_name] = static_value(model)
        return {"type": "choice", "values": [[nested, 1.0]], "presence": 1.0}

    if ID_FIELD.search(name) and java_type in NUMBER_TYPES:
        return {"type": "choice", "values": [[1, 1.0]], "presence": 1.0}    # an id that usually exists
    if java_type in NUMBER_TYPES or java_type in DECIMAL_TYPES:
        return number_model(java_type, rules)
    if java_type in TEXT_TYPES:
        return {"type": "choice", "values": [[text_value(java_type, name, rules), 1.0]], "presence": 1.0}
    if java_type in DATE_TYPES:
        dates = date_values(java_type, rules, name)
        return {"type": "choice", "values": [[value, 1 / len(dates)] for value in dates], "presence": 1.0}
    return default_field_model(name, java_type)
