"""Realistic bodies (AI layer, by default with --logs; turned off with --no-realistic-bodies or --sin-ia): the three rules learned from the log.

Only from the requests the application accepted (2xx, traffic_model/status_filter.py). They are generic:
no field or path name of any application.

  - quantiles: for each numeric field, 21 quantiles of the seen values. That way JMeter can draw
               values with the shape of the log, not from a flat interval between the minimum and the maximum;
  - different: two id fields of the same body that, if they were independent, would often match and in
               the log never match (e.g. the source and the target of an operation);
  - unique:    text fields that never repeat. Their shape is learned (what they have in common at the
               start and at the end) to make new values without copying any from the log.

The rules travel in this format (T-3.4 takes them to the .jmx):

    {"POST /items": {"numbers":   {"size": {"q": [5.0, ..., 49.9], "decimals": 2}},
                     "different": [["sourceId", "targetId"]],
                     "unique":    {"code": {"prefix": "ref-", "suffix": ""}}}}

Functions main.py uses:
- learn_body_rules(table, bodies, dto_unique) -> {request: rules}
- hide_unique_values(bodies, rules)           -> the fields the rules mark as unique no longer carry the log values
"""
import json
from collections import Counter

import numpy as np

from traffic_model.dto_bodies import TEXT_PREFIX, fixed_value
from traffic_model.payloads import ID_FIELD
from traffic_model.status_filter import successful_rows

# 21 puntos: 0 %, 5 %, ..., 100 %
QUANTILES = np.linspace(0, 1, 21)

# "Different": matches that would be expected if the two fields were independent. With fewer,
# having none may be chance and nothing is learned.
MIN_EXPECTED_MATCHES = 5

# "Unique": minimum values seen (all different) so that it is not chance
MIN_UNIQUE_VALUES = 20

# Prefix of a unique value when the seen values do not start the same way
DEFAULT_PREFIX = TEXT_PREFIX


# ---------------------------------------------------------------------------
# 1. The bodies of each request
# ---------------------------------------------------------------------------

def bodies_by_request(df):
    """{"POST /items": [body, body, ...]} with the bodies that are dictionaries."""
    result = {}
    if df is None or df.empty or "body" not in df.columns:
        return result
    for (method, endpoint), group in df.dropna(subset=["body"]).groupby(["method", "endpoint"]):
        bodies = [body for body in group["body"] if isinstance(body, dict)]
        if bodies:
            result[method + " " + endpoint] = bodies
    return result


def is_number(value):
    """int or float, but not bool (in Python True is an int)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def field_values(bodies, name):
    """The values of the field `name` in the bodies that carry it."""
    return [body[name] for body in bodies if name in body]


# ---------------------------------------------------------------------------
# 2. Quantiles of the numeric fields
# ---------------------------------------------------------------------------

def quantile_table(values):
    """The 21 quantiles of a list of numbers, from lowest to highest, rounded to 6 decimals."""
    return [round(float(q), 6) for q in np.quantile(np.array(values, dtype=float), QUANTILES)]


def numeric_quantiles(bodies, fields):
    """{field: {"q": quantiles, "decimals": d}} of the fields that are "number" in `fields` (the model).

    `d` is the model's decimals. A "choice" field (e.g. an id) has no quantiles.
    """
    result = {}
    for name, spec in fields.items():
        if spec.get("type") != "number":
            continue
        values = [value for value in field_values(bodies, name) if is_number(value)]
        if values:
            result[name] = {"q": quantile_table(values), "decimals": int(spec.get("decimals", 0))}
    return result


# ---------------------------------------------------------------------------
# 3. "Different": two id fields that never match
# ---------------------------------------------------------------------------

def comparable(value):
    """Value to compare: 1 and 1.0 are the same; a text, an object or a list, by its JSON."""
    if is_number(value):
        return float(value)
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def expected_matches(a_values, b_values):
    """Expected matches in n pairs if the two fields were independent: n · Σ p_a(v) · p_b(v)."""
    n = len(a_values)
    if n == 0:
        return 0.0
    count_a = Counter(map(comparable, a_values))
    count_b = Counter(map(comparable, b_values))
    return n * sum((count_a[v] / n) * (count_b[v] / n) for v in count_a if v in count_b)


def different_pairs(bodies):
    """[[a, b], ...]: pairs of id fields (in the order they appear) that never match.

    Only the bodies that carry both fields (with a value) are looked at. The pair is kept if, being
    independent, at least MIN_EXPECTED_MATCHES matches would be expected.
    """
    names = []
    for body in bodies:
        for name in body:
            if ID_FIELD.search(name) and name not in names:
                names.append(name)

    pairs = []
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            rows = [body for body in bodies if body.get(a) is not None and body.get(b) is not None]
            if not rows:
                continue
            a_values = [body[a] for body in rows]
            b_values = [body[b] for body in rows]
            observed = sum(1 for x, y in zip(a_values, b_values) if comparable(x) == comparable(y))
            if observed == 0 and expected_matches(a_values, b_values) >= MIN_EXPECTED_MATCHES:
                pairs.append([a, b])
    return pairs


# ---------------------------------------------------------------------------
# 4. "Unique": texts that never repeat, and their shape
# ---------------------------------------------------------------------------

def common_prefix(texts):
    """The common start of all the texts ("" if there is none)."""
    if not texts:
        return ""
    # The first and the last in alphabetical order are the most different: their common start is everybody's
    first, last = min(texts), max(texts)
    size = 0
    while size < min(len(first), len(last)) and first[size] == last[size]:
        size += 1
    return first[:size]


def text_form(texts):
    """The shape of some unique texts: what they have in common at the start and at the end.

    ["ana1@x.test", "pere7@x.test"] -> {"prefix": "storm-", "suffix": "@x.test"}
    ["ref-001", "ref-002"]          -> {"prefix": "ref-00", "suffix": ""}

    - for an e-mail address, the suffix is only the domain (from the @);
    - if some text has an @ and the suffix does not, the suffix is left empty;
    - JMeter interprets ${...}: a prefix or a suffix that contains it is emptied;
    - without a common prefix, DEFAULT_PREFIX.
    """
    prefix = common_prefix(texts)
    # The suffix is searched for in what is left after the prefix, so that they do not overlap
    suffix = common_prefix([text[len(prefix):][::-1] for text in texts])[::-1]
    if "@" in suffix:
        suffix = suffix[suffix.index("@"):]
    elif any("@" in text for text in texts):
        suffix = ""
    if "${" in prefix:
        prefix = ""
    if "${" in suffix:
        suffix = ""
    return {"prefix": prefix or DEFAULT_PREFIX, "suffix": suffix}


def unique_fields(bodies):
    """{field: shape} of the fields with at least MIN_UNIQUE_VALUES values, all non-empty and different texts.

    The id fields are left out: an id is provided by the application (or the correlation), the plan does not make it up.
    """
    names = []
    for body in bodies:
        for name in body:
            if not ID_FIELD.search(name) and name not in names:
                names.append(name)

    result = {}
    for name in names:
        values = field_values(bodies, name)
        if len(values) < MIN_UNIQUE_VALUES:
            continue
        if not all(isinstance(value, str) and value for value in values):
            continue
        if len(set(values)) == len(values):
            result[name] = text_form(values)
    return result


# ---------------------------------------------------------------------------
# 5. The rules of each request, and the unique values out of the plan
# ---------------------------------------------------------------------------

def learn_body_rules(df, bodies, dto_unique=None):
    """{request: {"numbers": ..., "different": ..., "unique": ...}}, learned from the 2xx of `df`.

    - `bodies` is the model already built: the quantiles are only made from its "number" fields;
    - a request only has a rule if any of the three is not empty;
    - `dto_unique` ({request: {field: shape}}, from the .jar's DTO) is merged with those of the log, only for
      requests that are in `bodies` (if a field is already unique in the log, the log's shape stays);
    - at the end the whole rule is removed from any request whose JSON contains ${ (JMeter would interpret it).

    No cambia `bodies`.
    """
    rules = {}
    for request, request_bodies in bodies_by_request(successful_rows(df)).items():
        fields = bodies.get(request) or {}
        rule = {
            "numbers": numeric_quantiles(request_bodies, fields),
            "different": different_pairs(request_bodies),
            "unique": unique_fields(request_bodies),
        }
        if rule["numbers"] or rule["different"] or rule["unique"]:
            rules[request] = rule

    for request, forms in (dto_unique or {}).items():
        if request not in bodies or not forms:
            continue
        rule = rules.setdefault(request, {"numbers": {}, "different": [], "unique": {}})
        for name, form in forms.items():
            if name not in rule["unique"]:
                rule["unique"][name] = dict(form)

    for request in list(rules):
        if "${" in json.dumps(rules[request], ensure_ascii=False):
            del rules[request]
    return rules


def hide_unique_values(bodies, rules):
    """Replaces in `bodies` the values of each unique field with a single one, fixed_value(shape).

    That way those fields, in that request, no longer take any log value to the plan, and the fixed value already
    has the right shape in case the T-3.4 PreProcessor does not act. The field's "presence" is kept.
    It only acts on those fields: it does not stop the same texts reaching the plan another way, e.g.
    another request that repeats them (the same code in a create and in a read), a request without
    any 2xx with fields, a field with some empty or null value, or a rule removed because of a ${.
    The fixed value could match one from the log by chance (if the log already uses the same shape).
    """
    for request, rule in rules.items():
        fields = bodies.get(request)
        if not fields:
            continue
        for name, form in rule["unique"].items():
            if name not in fields:
                continue
            presence = fields[name].get("presence", 1.0)
            fields[name] = {"type": "choice", "values": [[fixed_value(form), 1.0]], "presence": presence}
