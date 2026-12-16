"""Tests of the --realistic-bodies flag (AI layer, T-3 chain).

Each subpart of the chain adds its section here.
"""
import copy
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from jar_parser.class_file import Reader, read_constant_pool, read_element_value
from jar_parser.parser import parse_jar, read_jar_classes
from log_parser.parser import COLUMNS, parse_logs
from traffic_model.body_rules import (MIN_EXPECTED_MATCHES, MIN_UNIQUE_VALUES, bodies_by_request, different_pairs,
                                     expected_matches, hide_unique_values, is_number, learn_body_rules,
                                     numeric_quantiles, quantile_table, text_form, unique_fields)
from traffic_model.dto_bodies import (add_dto_bodies, dto_body, fixed_value, number_range, text_model,
                                      unique_names)
from traffic_model.payloads import build_body_models
from traffic_model.status_filter import successful_rows

ROOT = Path(__file__).resolve().parents[1]   # src/2-processing
LOG = "samples/access_sample.log"
JAR = "samples/demo-bankapp.jar"
WITHDRAW = "POST /api/accounts/{id}/withdraw"


def frame(rows):
    """DataFrame with the parse_logs columns; each row is a dict with the columns needed."""
    return pd.DataFrame(rows, columns=list(COLUMNS.values()))


def row(status, body, method="POST", endpoint="/api/transfers"):
    return {"method": method, "endpoint": endpoint, "path": endpoint, "status": status, "body": body}


# ---------------------------------------------------------------------------
# Section 1 · 2xx (T-3.1): the bodies model comes only from 2xx requests
# ---------------------------------------------------------------------------

# The filter shared with T-1.2: it has to be this text, byte for byte
STATUS_FILTER_TEXT = '''"""Filter of requests by HTTP response code."""


def successful_rows(df):
    """Rows the application accepted (2xx) and rows without a response code.

    If the log does not have the `status` column, or has it empty, it returns it as is.
    """
    if df is None or df.empty or "status" not in df.columns or df["status"].isna().all():
        return df
    status = df["status"]
    return df[status.isna() | ((status >= 200) & (status < 300))]
'''


def test_successful_rows_keeps_2xx_and_rows_without_status():
    df = frame([row(s, {"a": 1}) for s in (200, 201, 299, 300, 400, 500, np.nan)])
    kept = successful_rows(df)["status"].tolist()
    assert kept[:3] == [200, 201, 299]
    assert len(kept) == 4 and pd.isna(kept[3])


def test_successful_rows_returns_the_same_object_without_status():
    empty = frame([])
    no_column = pd.DataFrame([{"method": "POST", "endpoint": "/x", "body": {"a": 1}}])
    all_nan = frame([row(np.nan, {"a": 1}), row(np.nan, {"a": 2})])
    assert successful_rows(None) is None
    for df in (empty, no_column, all_nan):
        assert successful_rows(df) is df


def test_status_filter_is_the_shared_file():
    path = ROOT / "traffic_model" / "status_filter.py"
    expected = hashlib.sha256(STATUS_FILTER_TEXT.encode("utf-8")).hexdigest()
    assert hashlib.sha256(path.read_bytes()).hexdigest() == expected


def test_only_2xx_narrows_the_numeric_range():
    # Positive control: in access_sample.log, 3 of the 9 withdrawals are 400 and carry the big amounts
    bodies = build_body_models(parse_logs(LOG), only_2xx=True)
    assert bodies[WITHDRAW]["amount"]["max"] == 188.05


def test_without_only_2xx_the_range_is_the_team_one():
    # Negative control: without the parameter, the usual model (all the rows)
    df = parse_logs(LOG)
    default = build_body_models(df)
    off = build_body_models(df, only_2xx=False)
    assert default[WITHDRAW]["amount"]["max"] == 4917.51
    assert default == off


def test_a_request_with_only_failed_bodies_keeps_its_model():
    df = frame([
        row(201, {"amount": 10}),
        row(400, {"code": "x"}, endpoint="/api/loans"),
        row(400, {"code": "y"}, endpoint="/api/loans"),
    ])
    with_flag = build_body_models(df, only_2xx=True)
    assert with_flag["POST /api/loans"] == build_body_models(df)["POST /api/loans"]


def test_empty_successes_and_failed_bodies_keep_the_full_model():
    # The 2xx only carry {}: the model is that of all the rows, not {}
    df = frame([row(201, {}), row(201, {}), row(400, {"amount": 5000}), row(400, {"amount": 7000})])
    with_flag = build_body_models(df, only_2xx=True)
    assert with_flag == build_body_models(df)
    assert with_flag["POST /api/transfers"] != {}


def test_the_set_of_requests_with_body_does_not_change():
    df = parse_logs(LOG)
    endpoints = parse_jar(JAR)
    on = build_body_models(df, endpoints, only_2xx=True)
    off = build_body_models(df, endpoints, only_2xx=False)
    assert set(on) == set(off)
    # Without the .jar too: the DTO cannot cover a request that has been lost through the filter
    assert set(build_body_models(df, only_2xx=True)) == set(build_body_models(df))


def test_presence_comes_from_the_2xx_bodies():
    df = frame([
        row(201, {"amount": 10, "concept": "luz"}),
        row(201, {"amount": 20}),
        row(400, {"amount": 9000}),
        row(400, {"amount": 9500}),
    ])
    fields = build_body_models(df, only_2xx=True)["POST /api/transfers"]
    assert fields["concept"]["presence"] == 0.5
    assert fields["amount"]["max"] == 20


def test_reference_log_does_not_change():
    # In the reference log all the requests are 2xx: that is why the bench cannot show this subpart
    log = Path(__file__).parents[1] / "bench/data/bankapp_vall_pic_3h.jsonl"
    df = parse_logs(str(log))
    assert build_body_models(df, only_2xx=True) == build_body_models(df)


def markov_script(plan):
    """The script of the JSR223PostProcessor «Pick next request (Markov)», already without XML escapes."""
    tree = ET.parse(plan)
    for node in tree.iter("JSR223PostProcessor"):
        if node.get("testname") == "Pick next request (Markov)":
            for prop in node.iter("stringProp"):
                if prop.get("name") == "script":
                    return prop.text
    raise AssertionError("the Markov script is not in the plan")


def generate(args, output):
    """`python main.py <args> --output <output>` in a subprocess with PYTHONHASHSEED=0 (like bench/tests)."""
    env = {**os.environ, "PYTHONHASHSEED": "0"}
    command = [sys.executable, "main.py", *args, "--output", str(output)]
    result = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return output


def test_main_with_the_flag_uses_the_2xx_model(tmp_path):
    off = markov_script(generate(["--logs", LOG, "--sin-ia"], tmp_path / "off.jmx"))
    on = markov_script(generate(["--logs", LOG, "--sin-ia", "--realistic-bodies"], tmp_path / "on.jmx"))
    # The model goes compact (separators=(",", ":")), as generator.py writes it
    assert '"max":4917.51' in off
    assert '"max":188.05' in on
    assert "4917.51" not in on


# ---------------------------------------------------------------------------
# Section 2 · DTO (T-3.2): the requests without fields in the logs come from the .jar's DTO
# ---------------------------------------------------------------------------

FIXTURE_JAR = ROOT / "tests" / "data" / "bodies_fixture.jar"
SIGNUP = "POST /signup"
SIGNUP_ENDPOINT = {"method": "POST", "endpoint": "/signup",
                   "body": {"type": "com.example.SignupForm", "fields": {"handle": "String"}}}

# The terms of the bank app that cannot appear in the new modules, and the exact exceptions
APP_TERMS = ("account", "transfer", "iban", "deposit", "withdraw", "bankapp", "balance", "saldo",
             "cuenta", "ingreso", "amount", "concept", "email", "user")
ALLOWED = ("@Email", '"Email"', "EMAIL_PREFIX", "EMAIL_SUFFIX", "vusers")


@pytest.fixture
def classes():
    return read_jar_classes(str(FIXTURE_JAR))


def field_annotations(classes, class_name, field_name):
    """{short name: values} of the annotations of a field."""
    for field in classes[class_name]["fields"]:
        if field["name"] == field_name:
            return {a["type"].split(".")[-1]: a["values"] for a in field["annotations"]}
    raise AssertionError(f"the field {field_name} is not there")


def made(simple_name, **values):
    """A hand-made validation annotation, like the ones class_file.py reads."""
    return {"type": "jakarta.validation.constraints." + simple_name, "values": values}


def text_of(fields, name):
    return fields[name]["values"][0][0]


def app_terms(paths):
    """[(file, line, term)] of the bank app terms that appear in `paths`."""
    found = []
    for path in paths:
        for number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), start=1):
            for allowed in ALLOWED:
                line = line.replace(allowed, "")
            lower = line.lower()
            for term in APP_TERMS:
                if term in lower:
                    found.append((str(path), number, term))
    return found


def test_read_class_keeps_field_annotations(classes):
    annotations = field_annotations(classes, "com.example.SignupForm", "handle")
    assert "NotBlank" in annotations
    assert annotations["Size"] == {"min": 3, "max": 12}


def test_long_and_double_annotation_values_are_read(classes):
    # @Min and @Max store a long: class_file.py used to read it as None
    annotations = field_annotations(classes, "com.example.SignupForm", "rooms")
    assert annotations["Min"] == {"value": 2}
    assert annotations["Max"] == {"value": 9}
    # The test .jar carries no double or float: a hand-made constant pool with the three
    pool_bytes = (struct.pack(">H", 6)                       # 5 positions (Long and Double take two)
                  + struct.pack(">Bf", 4, 1.5)               # 1: Float
                  + struct.pack(">Bq", 5, -9000000000)       # 2-3: Long
                  + struct.pack(">Bd", 6, 0.5))              # 4-5: Double
    pool = read_constant_pool(Reader(pool_bytes))
    assert pool[1] == 1.5 and pool[2] == -9000000000 and pool[4] == 0.5
    assert read_element_value(Reader(b"D" + struct.pack(">H", 4)), pool) == 0.5
    assert read_element_value(Reader(b"F" + struct.pack(">H", 1)), pool) == 1.5


def test_parse_jar_bodies_do_not_carry_annotations():
    # The output of parse_jar does not change: the fields of a body are still name -> type
    bodies = [e["body"] for e in parse_jar(JAR) if e["body"]]
    assert bodies
    for body in bodies:
        assert all(isinstance(k, str) and isinstance(v, str) for k, v in body["fields"].items())


def test_dto_body_respects_the_validations(classes):
    # Positive control: each validation of the test DTO is respected
    fields, unique = dto_body(classes, "com.example.SignupForm", unique_names(classes))
    assert "id" not in fields and "KIND" not in fields and "tags" not in fields
    assert text_of(fields, "handle") == "storm-handle"
    assert len(text_of(fields, "motto")) >= 20
    assert len(text_of(fields, "slogan")) >= 40
    assert len(text_of(fields, "nick")) <= 8
    assert text_of(fields, "contact") == "storm.storm@example.com"
    ranges = {name: [fields[name]["min"], fields[name]["max"]]
              for name in ("fee", "seats", "floor500", "tiny", "rooms")}
    assert ranges == {"fee": [1, 9.99], "seats": [1, 100], "floor500": [500, 599],
                      "tiny": [0.01, 0.5], "rooms": [2, 9]}
    assert fields["groupId"]["values"] == [[1, 1.0]]
    assert set(unique) == {"contact", "slogan", "nick"}


def test_number_range_moves_when_the_default_does_not_fit():
    model = {"type": "number", "min": 1, "max": 100, "decimals": 2, "presence": 1.0}

    def bounds(*annotations):
        result = number_range(model, list(annotations))
        return [result["min"], result["max"]]

    assert bounds(made("DecimalMin", value="500")) == [500, 599]                         # (a)
    assert bounds(made("DecimalMax", value="0.5")) == [0.5, 0.5]                         # (b)
    assert bounds(made("Positive"), made("DecimalMax", value="0.5")) == [0.01, 0.5]      # (c)
    assert bounds(made("DecimalMin", value="10"), made("DecimalMax", value="5")) == [10, 10]  # (d)
    # (c) with the annotated minimum above the default range, and both limits of @Min/@Max
    assert bounds(made("Min", value=500), made("Max", value=1000)) == [500, 1000]
    assert bounds(made("DecimalMin", value="20"), made("Min", value=30)) == [30, 100]
    assert bounds(made("PositiveOrZero"), made("DecimalMax", value="-1")) == [0, 0]       # (d)
    assert bounds({"type": "javax.validation.constraints.DecimalMax", "values": {"value": "50"}}) == [1, 50]
    # The limits are rounded inwards: never a value the validation rejects
    assert bounds(made("DecimalMax", value="99.999")) == [1, 99.99]
    assert bounds(made("DecimalMin", value="500.001")) == [500.01, 599]
    whole = {**model, "decimals": 0}
    assert number_range(whole, [made("DecimalMax", value="9.5")])["max"] == 9
    assert number_range(whole, [made("DecimalMin", value="2.5")])["min"] == 3
    assert number_range(whole, [made("DecimalMax", value="10", inclusive=0)])["max"] == 9
    assert bounds(made("DecimalMax", value="0.57")) == [0.57, 0.57]                      # without binary noise
    assert bounds(made("DecimalMin", value="0.000000001"), made("DecimalMax", value="5")) == [1, 5]
    # No value with those decimals fits: with only a maximum, the maximum; with a minimum, the minimum
    assert number_range(whole, [made("DecimalMax", value="0.5")])["max"] == 0
    assert number_range(whole, [made("DecimalMax", value="0.5")])["min"] == 0
    assert bounds(made("DecimalMin", value="0.001"), made("DecimalMax", value="0.009")) == [0.01, 0.01]
    # A value that is not a number says nothing
    assert bounds(made("DecimalMin", value="NaN"), made("Min", value=5)) == [5, 100]
    assert bounds(made("DecimalMin", value="Infinity")) == [1, 100]
    assert bounds(made("DecimalMin", value="abc")) == [1, 100]
    assert bounds(made("DecimalMin", value=True)) == [1, 100]
    assert number_range(whole, [made("Min", value=9223372036854775807)])["min"] == 9223372036854775807


def test_email_respects_size():
    value, form = text_model("contact", [made("Email"), made("Size", max=16)])
    assert len(value) <= 16
    assert value.endswith("@example.com")
    assert form["max"] == 16
    # Not even the suffix fits: it is cut down to the maximum
    assert len(text_model("contact", [made("Email"), made("Size", max=5)])[0]) == 5
    # With a maximum, middle is kept and the prefix is shortened first (decided by the hub, night)
    assert fixed_value({"prefix": "storm.", "suffix": "@example.com", "max": 20}) == "stostorm@example.com"
    # With a minimum, it is padded with "x" right after the prefix
    assert fixed_value({"prefix": "storm.", "suffix": "@example.com", "min": 30}) == \
        "storm." + "x" * 7 + "storm@example.com"


def test_unique_comes_from_the_entity(classes):
    # Draft has @Column(unique = true) on "handle", but it is not an @Entity
    assert unique_names(classes) == {"contact", "slogan", "nick"}


def test_dto_never_makes_an_id_unique():
    column = {"type": "javax.persistence.Column", "values": {"unique": 1}}      # also javax.*
    entity = {"type": "javax.persistence.Entity", "values": {}}
    handmade = {
        "com.example.Item": {"name": "com.example.Item", "annotations": [entity],
                             "fields": [{"name": "sourceId", "type": "java.lang.String", "static": False,
                                         "annotations": [column]}]},
        "com.example.ItemForm": {"name": "com.example.ItemForm", "annotations": [],
                                 "fields": [{"name": "sourceId", "type": "java.lang.String", "static": False,
                                             "annotations": []}]},
    }
    unique = unique_names(handmade)
    assert unique == {"sourceId"}
    fields, forms = dto_body(handmade, "com.example.ItemForm", unique)
    assert "sourceId" in fields
    assert forms == {}


def test_empty_log_bodies_are_built_from_the_dto(classes):
    df = frame([row(201, {}, endpoint="/signup") for _ in range(3)])
    bodies = build_body_models(df, only_2xx=True)
    assert bodies[SIGNUP] == {}
    # The request appears twice (the first one rules) and there is another that carries no body (none is added)
    draft = {"method": "POST", "endpoint": "/signup", "body": {"type": "com.example.Draft", "fields": {}}}
    other = {"method": "POST", "endpoint": "/other", "body": {"type": "com.example.SignupForm", "fields": {}}}
    replaced, forms = add_dto_bodies(bodies, df, [SIGNUP_ENDPOINT, draft, other], classes)
    assert replaced == [SIGNUP]
    assert text_of(bodies[SIGNUP], "handle") == "storm-handle"
    assert "contact" in bodies[SIGNUP]
    assert "POST /other" not in bodies
    # The shapes are what T-3.3 and T-3.4 receive
    assert forms[SIGNUP] == {"contact": {"prefix": "storm.", "suffix": "@example.com"},
                             "slogan": {"prefix": "storm-slogan-", "suffix": "", "min": 40},
                             "nick": {"prefix": "storm-nick-", "suffix": "", "max": 8}}


def test_jar_only_requests_get_the_dto_model(classes):
    bodies = build_body_models(None, [SIGNUP_ENDPOINT], only_2xx=True)
    assert text_of(bodies[SIGNUP], "handle") == "test"        # the one from add_bodies_from_dto
    alpha = {"method": "POST", "endpoint": "/alpha", "body": {"type": "com.example.SignupForm",
                                                              "fields": {"handle": "String"}}}
    bodies = build_body_models(None, [SIGNUP_ENDPOINT, alpha], only_2xx=True)
    replaced, _ = add_dto_bodies(bodies, None, [SIGNUP_ENDPOINT, alpha], classes)
    assert replaced == ["POST /alpha", SIGNUP]                # ordenadas
    assert text_of(bodies[SIGNUP], "handle") == "storm-handle"


def test_the_dto_never_replaces_what_the_log_teaches(classes):
    # Negative control: if the log shows fields, the logs rule
    df = frame([row(201, {"handle": "abc"}, endpoint="/signup"), row(201, {}, endpoint="/signup")])
    bodies = build_body_models(df, only_2xx=True)
    before = copy.deepcopy(bodies)
    assert add_dto_bodies(bodies, df, [SIGNUP_ENDPOINT], classes) == ([], {})
    assert bodies == before


def test_failed_bodies_with_fields_also_block_the_dto(classes):
    df = frame([row(201, {}, endpoint="/signup"), row(400, {"handle": "x"}, endpoint="/signup")])
    bodies = build_body_models(df, only_2xx=True)
    before = copy.deepcopy(bodies)
    assert add_dto_bodies(bodies, df, [SIGNUP_ENDPOINT], classes) == ([], {})
    assert bodies == before


def test_without_endpoints_or_classes_nothing_changes(classes):
    df = frame([row(201, {}, endpoint="/signup")])
    for endpoints, jar_classes in (([], classes), (None, classes), ([SIGNUP_ENDPOINT], {})):
        bodies = build_body_models(df, only_2xx=True)
        before = copy.deepcopy(bodies)
        assert add_dto_bodies(bodies, df, endpoints, jar_classes) == ([], {})
        assert bodies == before
    # A DTO without any field that can be generated does not change anything either
    only_lists = {"com.example.Bag": {"name": "com.example.Bag", "annotations": [], "fields": [
        {"name": "tags", "type": "java.util.List", "static": False, "annotations": []},
        {"name": "id", "type": "java.lang.Long", "static": False,
         "annotations": [{"type": "com.fasterxml.jackson.annotation.JsonProperty",
                          "values": {"access": "READ_ONLY"}}]}]}}
    bag = {"method": "POST", "endpoint": "/signup", "body": {"type": "com.example.Bag", "fields": {"id": "Long"}}}
    bodies = build_body_models(None, [bag], only_2xx=True)
    before = copy.deepcopy(bodies)
    assert add_dto_bodies(bodies, None, [bag], only_lists) == ([], {})
    assert bodies == before


def test_dto_values_are_synthetic(classes):
    unique = unique_names(classes)
    for class_name in classes:
        built = dto_body(classes, class_name, unique)
        for model in built[0].values():
            for value, _ in model.get("values", []):
                if isinstance(value, str):
                    assert value.startswith("storm-") or re.fullmatch(r"storm\..*@example\.com", value), value


def test_new_modules_know_nothing_of_the_bankapp():
    # T-3.3 and T-3.4 add their files here
    paths = [ROOT / "traffic_model" / "dto_bodies.py", ROOT / "traffic_model" / "body_rules.py",
             ROOT / "jmx_generator" / "templates" / "body_fix.groovy"]
    assert app_terms(paths) == []


def test_the_search_finds_what_it_looks_for(tmp_path):
    # Negative control of the previous one: the search finds what it looks for and respects the exceptions
    upper = tmp_path / "upper.py"
    upper.write_text("ACCOUNT = 1\n", encoding="utf-8")
    lower = tmp_path / "lower.py"
    lower.write_text("email = 2\n", encoding="utf-8")
    allowed = tmp_path / "allowed.py"
    allowed.write_text('x = validation(a, "Email")\n', encoding="utf-8")
    assert [term for _, _, term in app_terms([upper, lower])] == ["account", "email"]
    assert app_terms([allowed]) == []


GROOVY_LITERAL = re.compile(r"'''((?:\\.|[^\\'])*)'''")


def plan_model(plan):
    """The model (JSON) that goes inside the plan's Markov script.

    jmx_generator/generator.py (_groovy) writes it as a '''...''' literal or, if it is big, as
    ['''...''', '''...'''].join(''), with \\ and ' escaped in each literal: here it is undone in both forms.
    """
    script = markov_script(plan)
    start = script.index("parseText(") + len("parseText(")
    if script.startswith("[", start):
        end = script.index("].join(''))", start)
        inner = script[start + 1:end]
        chunks = GROOVY_LITERAL.findall(inner)
        assert ", ".join(f"'''{chunk}'''" for chunk in chunks) == inner
    else:
        match = GROOVY_LITERAL.match(script, start)
        assert match and script.startswith(")", match.end())
        chunks = [match.group(1)]
    return json.loads("".join(re.sub(r"\\(.)", r"\1", chunk, flags=re.S) for chunk in chunks))


def test_main_with_the_flag_and_the_jar(tmp_path):
    on = plan_model(generate(["--jar", JAR, "--realistic-bodies"], tmp_path / "on.jmx"))
    off = plan_model(generate(["--jar", JAR], tmp_path / "off.jmx"))
    generate(["--logs", LOG, "--jar", JAR, "--realistic-bodies"], tmp_path / "logs.jmx")
    assert on["bodies"]["POST /api/users"]["name"]["values"] == [["storm-name", 1.0]]
    assert off["bodies"]["POST /api/users"]["name"]["values"] == [["test", 1.0]]
    # The DTO body goes in before the correlation: the reference log stores the creations with {}, and with
    # the flag the DTO's userId is linked to what the session creates
    reference = str(Path(__file__).parents[1] / "bench/data/bankapp_vall_pic_3h.jsonl")
    linked = plan_model(generate(["--logs", reference, "--session", "--jar", JAR, "--realistic-bodies"],
                                 tmp_path / "linked.jmx"))
    assert linked["correlation"]["body_resources"]["POST /api/accounts"]["userId"] == "/api/users"


# ---------------------------------------------------------------------------
# Section 3 · rules (T-3.3): quantiles, "different" and "unique", learned from the 2xx
# ---------------------------------------------------------------------------

ITEMS = "POST /items"
REFERENCE = Path(__file__).parents[1] / "bench/data/bankapp_vall_pic_3h.jsonl"   # read only


def items(bodies, status=201):
    """DataFrame with one POST /items per body."""
    return frame([row(status, body, endpoint="/items") for body in bodies])


def never_equal(count):
    """`count` bodies with sourceId and targetId in {1, 2, 3}, never equal (each value comes up equally often)."""
    pairs = [(1, 2), (2, 3), (3, 1), (2, 1), (3, 2), (1, 3)]
    return [{"sourceId": pairs[i % 6][0], "targetId": pairs[i % 6][1]} for i in range(count)]


def test_quantile_table_goes_from_min_to_max():
    values = [7, 1.5, 3, 9.25, 4, 4, 2]
    table = quantile_table(values)
    assert len(table) == 21
    assert table == sorted(table)
    assert table[0] == 1.5 and table[-1] == 9.25
    precise = [1 / 3, 2 / 7, 5 / 9, 0.123456789]
    assert quantile_table(precise) == [round(float(q), 6) for q in np.quantile(precise, np.linspace(0, 1, 21))]
    assert quantile_table(precise)[10] == 0.309524            # median by linear interpolation, 6 decimals


def test_quantiles_come_only_from_successful_requests():
    # Positive control of the filter: the withdrawals with 400 in access_sample.log carry the big amounts
    df = parse_logs(LOG)
    rules = learn_body_rules(df, build_body_models(df, only_2xx=True))
    table = rules[WITHDRAW]["numbers"]["amount"]["q"]
    assert table[-1] == 188.05
    assert 4917.51 not in table


def test_quantiles_only_for_number_fields():
    bodies = [{"sourceId": i % 3 + 1, "size": i * 1.5, "mixed": i if i % 2 else "x"} for i in range(10)]
    fields = build_body_models(items(bodies))[ITEMS]
    assert fields["sourceId"]["type"] == "choice" and fields["mixed"]["type"] == "choice"
    result = numeric_quantiles(bodies, fields)
    assert list(result) == ["size"]
    assert result["size"]["decimals"] == fields["size"]["decimals"]
    assert is_number(3) and is_number(2.5) and not is_number(True) and not is_number("3")
    mixed = frame([row(201, {"a": 1}, endpoint="/items"), row(201, [1, 2], endpoint="/items"),
                   row(201, None, endpoint="/items"), row(201, "texto", endpoint="/other")])
    assert bodies_by_request(mixed) == {ITEMS: [{"a": 1}]}


def test_different_is_learned_when_chance_would_make_them_equal():
    bodies = never_equal(30)
    assert expected_matches([b["sourceId"] for b in bodies], [b["targetId"] for b in bodies]) == pytest.approx(10)
    assert different_pairs(bodies) == [["sourceId", "targetId"]]
    # Only the bodies that carry both fields with a value count: two nulls are not a match
    padded = bodies + [{"sourceId": None, "targetId": None}, {"sourceId": 1}, {"targetId": 1}]
    assert different_pairs(padded) == [["sourceId", "targetId"]]
    # true is not 1: it is not a match
    assert different_pairs(bodies + [{"sourceId": True, "targetId": 1}]) == [["sourceId", "targetId"]]


def test_different_is_not_learned_when_they_sometimes_match():
    # Negative control: the same bodies, with 2 equal
    bodies = never_equal(30)
    bodies[0] = {"sourceId": 1, "targetId": 1}
    bodies[1] = {"sourceId": 2, "targetId": 2.0}     # 2 and 2.0 count as equal
    assert different_pairs(bodies) == []
    # A single match is enough, and 2 and 2.0 are equal
    once = never_equal(30)
    once[1] = {"sourceId": 2, "targetId": 2.0}
    assert different_pairs(once) == []


def test_different_needs_enough_evidence():
    bodies = never_equal(6)
    assert expected_matches([b["sourceId"] for b in bodies], [b["targetId"] for b in bodies]) < 5
    assert different_pairs(bodies) == []
    # The threshold is "at least 5": with 15 uniform pairs in {1, 2, 3} 5 are expected, with 12, 4 are expected
    assert MIN_EXPECTED_MATCHES == 5
    cycle = [(1, 2), (2, 3), (3, 1)]
    five = [{"sourceId": cycle[i % 3][0], "targetId": cycle[i % 3][1]} for i in range(15)]
    four = five[:12]
    assert expected_matches([b["sourceId"] for b in five], [b["targetId"] for b in five]) == pytest.approx(5)
    assert different_pairs(five) == [["sourceId", "targetId"]]
    assert different_pairs(four) == []


def test_different_ignores_fields_that_never_share_values():
    bodies = [{"sourceId": 1 + i % 2, "targetId": 7 + i % 2} for i in range(30)]
    assert different_pairs(bodies) == []


def test_different_only_looks_at_id_fields():
    bodies = [{"size": b["sourceId"], "weight": b["targetId"]} for b in never_equal(30)]
    assert different_pairs(bodies) == []


def test_different_works_with_other_names():
    bodies = [{"srcId": b["sourceId"], "note": "x", "dstId": b["targetId"]} for b in never_equal(30)]
    assert different_pairs(bodies) == [["srcId", "dstId"]]


def test_unique_learns_the_form_without_copying_values():
    codes = [f"ref-{i:03d}k{i * 7 % 10}" for i in range(25)]
    df = items([{"code": code, "size": i} for i, code in enumerate(codes)])
    bodies = build_body_models(df)
    before = copy.deepcopy(bodies)
    rules = learn_body_rules(df, bodies)
    assert bodies == before                                  # learn_body_rules does not change the model
    assert rules[ITEMS]["unique"] == {"code": {"prefix": "ref-0", "suffix": ""}}
    text = json.dumps(rules)
    assert not [code for code in codes if code in text]


def test_unique_needs_enough_values_and_no_repeats():
    assert MIN_UNIQUE_VALUES == 20

    def bodies(count):
        return [{"code": f"c{i}"} for i in range(count)]

    assert unique_fields(bodies(19)) == {}
    assert unique_fields(bodies(20)) == {"code": {"prefix": "c", "suffix": ""}}
    repeated = bodies(20)
    repeated[19] = {"code": "c0"}
    assert unique_fields(repeated) == {}
    empty = bodies(20)
    empty[5] = {"code": ""}
    assert unique_fields(empty) == {}
    # The values of the field are counted, not the bodies
    assert unique_fields(bodies(19) + [{"other": 1}] * 6) == {}


def test_unique_leaves_id_fields_alone():
    bodies = [{"sourceId": f"s-{i}", "code": f"c-{i}"} for i in range(25)]
    assert list(unique_fields(bodies)) == ["code"]


def test_text_form():
    assert text_form(["ana1@x.test", "pere7@x.test"]) == {"prefix": "storm-", "suffix": "@x.test"}
    assert text_form(["ref-001", "ref-002"]) == {"prefix": "ref-00", "suffix": ""}
    assert text_form(["${a}1", "${a}2"]) == {"prefix": "storm-", "suffix": ""}
    assert text_form(["a1${b}", "c2${b}"])["suffix"] == ""
    # With @ in the texts but not in the common suffix, the suffix is left empty
    assert text_form(["a@x.test9", "b@y.test9"]) == {"prefix": "storm-", "suffix": ""}
    # The common start is everybody's, even if they are not sorted
    assert text_form(["ref-002", "abc", "ref-001"])["prefix"] == "storm-"
    # The suffix does not overlap with the prefix
    assert text_form(["ab", "abab"]) == {"prefix": "ab", "suffix": ""}
    assert text_form(["x${a}1", "x${a}2"])["prefix"] == "storm-"


def test_dto_unique_forms_join_the_rules():
    form = {"prefix": "storm.", "suffix": "@example.com", "max": 40}
    bodies = {"POST /signup": {"contact": {"type": "choice", "values": [["storm.storm@example.com", 1.0]],
                                           "presence": 1.0}}}
    dto_unique = {"POST /signup": {"contact": form}, "POST /missing": {"contact": form}}
    rules = learn_body_rules(None, bodies, dto_unique)
    assert rules == {"POST /signup": {"numbers": {}, "different": [], "unique": {"contact": form}}}
    # Without a log, and with a log without any body of that request, the same
    assert learn_body_rules(items(never_equal(2)), bodies, dto_unique)["POST /signup"] == rules["POST /signup"]
    rules["POST /signup"]["unique"]["contact"]["max"] = 5
    assert form["max"] == 40                                 # the rules carry a copy of the shape
    # If the log already shows that a field is unique, the log's shape rules
    codes = frame([row(201, {"code": f"ref-{i:02d}"}, endpoint="/signup") for i in range(20)])
    joined = learn_body_rules(codes, build_body_models(codes), {"POST /signup": {"code": form}})
    assert joined["POST /signup"]["unique"] == {"code": {"prefix": "ref-", "suffix": ""}}


def test_rules_with_jmeter_expressions_are_dropped():
    bodies = [{"a${x}Id": b["sourceId"], "targetId": b["targetId"]} for b in never_equal(30)]
    clean = [{"sourceId": b["sourceId"], "targetId": b["targetId"]} for b in never_equal(30)]
    df = frame([row(201, body, endpoint="/items") for body in bodies]
               + [row(201, body, endpoint="/other") for body in clean])
    assert different_pairs(bodies) == [["a${x}Id", "targetId"]]
    rules = learn_body_rules(df, build_body_models(df))
    assert ITEMS not in rules
    assert rules["POST /other"]["different"] == [["sourceId", "targetId"]]
    # Also with the ${ in a numeric field or in a unique field, and in the DTO shapes (the filter goes at the end)
    tricky = frame([row(201, {"s${x}": i * 1.5}, endpoint="/numbers") for i in range(5)]
                   + [row(201, {"n${x}": f"t{i}"}, endpoint="/texts") for i in range(25)])
    assert learn_body_rules(tricky, build_body_models(tricky)) == {}
    form = {"prefix": "ref-", "suffix": ""}
    assert learn_body_rules(None, {"POST /x": {"c": {}}}, {"POST /x": {"c${x}": form}}) == {}


def test_hide_unique_values():
    form = {"prefix": "ref-", "suffix": ""}
    size = {"type": "number", "min": 1, "max": 9, "decimals": 0, "presence": 1.0}
    bodies = {ITEMS: {"code": {"type": "choice", "values": [["ref-1", 0.5], ["ref-2", 0.5]], "presence": 0.8},
                      "size": dict(size)}}
    rules = {ITEMS: {"numbers": {}, "different": [], "unique": {"code": form, "absent": form}},
             "POST /missing": {"numbers": {}, "different": [], "unique": {"code": form}}}
    hide_unique_values(bodies, rules)
    assert bodies == {ITEMS: {"code": {"type": "choice", "values": [[fixed_value(form), 1.0]], "presence": 0.8},
                              "size": size}}


def test_rules_on_the_reference_log():
    df = parse_logs(str(REFERENCE))
    bodies = build_body_models(df, only_2xx=True)
    before = copy.deepcopy(bodies)
    rules = learn_body_rules(df, bodies)
    assert bodies == before                                  # learn_body_rules does not change the model

    transfers = rules["POST /api/transfers"]
    assert {tuple(sorted(pair)) for pair in transfers["different"]} == {("fromAccountId", "toAccountId")}
    rows = [b for b in df[df["endpoint"] == "/api/transfers"]["body"] if isinstance(b, dict)]
    assert expected_matches([b["fromAccountId"] for b in rows], [b["toAccountId"] for b in rows]) > 100

    ranges = {request: (rule["numbers"]["amount"]["q"][0], rule["numbers"]["amount"]["q"][-1])
              for request, rule in rules.items()}
    assert ranges == {"POST /api/accounts/{id}/deposit": (5.70, 493.08),
                      "POST /api/accounts/{id}/withdraw": (5.06, 39.99),
                      "POST /api/transfers": (5.33, 49.90)}
    assert not any(rule["unique"] for rule in rules.values())
    for request in ("POST /api/users", "POST /api/accounts", "POST /api/sessions"):
        assert bodies[request] == {} and request not in rules


def write_log(path, bodies, endpoint="/items"):
    """A JSON Lines log with one POST 201 per body, in 5 sessions."""
    lines = []
    for i, body in enumerate(bodies):
        lines.append(json.dumps({"timestamp": f"2026-10-01T09:{i // 60:02d}:{i % 60:02d}.000Z",
                                 "requestId": f"r{i}", "sessionId": f"s{i % 5}", "userId": 1, "method": "POST",
                                 "endpoint": endpoint, "path": endpoint, "status": 201, "durationMs": 5,
                                 "body": body}))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_unique_log_values_do_not_reach_the_plan(tmp_path):
    codes = [f"lot-{i:03d}z{i * 3 % 7}" for i in range(25)]
    log = write_log(tmp_path / "items.jsonl", [{"code": code} for code in codes])
    off = markov_script(generate(["--logs", str(log), "--sin-ia"], tmp_path / "off.jmx"))
    on = markov_script(generate(["--logs", str(log), "--sin-ia", "--realistic-bodies"], tmp_path / "on.jmx"))
    assert all(code in off for code in codes)
    assert not [code for code in codes if code in on]
    assert fixed_value({"prefix": "lot-0", "suffix": ""}) in on


def run_main(args, output):
    """The standard output of `python main.py <args> --output <output>` (PYTHONHASHSEED=0)."""
    env = {**os.environ, "PYTHONHASHSEED": "0"}
    command = [sys.executable, "main.py", *args, "--output", str(output)]
    result = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_main_prints_the_rules_only_with_the_flag(tmp_path):
    on = run_main(["--logs", LOG, "--realistic-bodies"], tmp_path / "on.jmx")
    off = run_main(["--logs", LOG, "--sin-ia"], tmp_path / "off.jmx")
    assert "Realistic bodies: rules in" in on
    assert "Realistic bodies: rules in" not in off
    # Two requests: /items with quantiles and a unique field; /pairs with quantiles and two different fields
    unique = write_log(tmp_path / "unique.jsonl", [{"code": f"c{i}", "size": i} for i in range(25)])
    pairs = write_log(tmp_path / "pairs.jsonl", [{"sourceId": 1 + i % 2, "targetId": 2 - i % 2, "size": i}
                                                 for i in range(25)], endpoint="/pairs")
    log = tmp_path / "both.jsonl"
    log.write_text(unique.read_text(encoding="utf-8") + pairs.read_text(encoding="utf-8"), encoding="utf-8")
    counts = run_main(["--logs", str(log), "--realistic-bodies"], tmp_path / "both.jmx")
    assert ("Realistic bodies: rules in 2 requests (2 with quantiles, 1 with different fields, "
            "1 with unique fields).") in counts


# ---------------------------------------------------------------------------
# Section 4 · JMeter (T-3.4): the PreProcessor that fixes the body right before sending it
# ---------------------------------------------------------------------------

from bench import jmeter as bench_jmeter               # noqa: E402  (each section brings its own)
from bench import jmx as bench_jmx                     # noqa: E402
from bench.bankapp import free_port                    # noqa: E402
from bench.run import _wait_for_port                   # noqa: E402
from jmx_generator.generator import TEMPLATES_DIR, _body_fix_script, generate_jmx   # noqa: E402

FIX_NAME = "STORM-AI: fix the body"
FIX_TEMPLATE = TEMPLATES_DIR / "body_fix.groovy"
JMETER_HOME = bench_jmeter.jmeter_binary().resolve().parents[1]
GROOVY = sorted((JMETER_HOME / "lib").glob("groovy-3*.jar"))
needs_groovy = pytest.mark.skipif(not GROOVY or shutil.which("java") is None,
                                  reason="JMeter's Groovy is not there or there is no java")
needs_jmeter = pytest.mark.skipif(not bench_jmeter.jmeter_binary().exists(), reason="JMeter is not there")

FIX_RULES = {ITEMS: {"numbers": {"size": {"q": quantile_table(list(range(1, 101))), "decimals": 2}},
                     "different": [["sourceId", "targetId"]],
                     "unique": {"contact": {"prefix": "storm.", "suffix": "@example.com"}}}}
WEIGHTS = [[1, 0.4], [2, 0.3], [3, 0.3]]


def fix_model(correlated=None):
    """The stormModel the script reads: the sourceId/targetId values and, if needed, their correlation."""
    model = {"bodies": {ITEMS: {"sourceId": {"type": "choice", "values": WEIGHTS},
                                "targetId": {"type": "choice", "values": WEIGHTS}}},
             "correlation": {}}
    if correlated:
        model["correlation"]["body_resources"] = {ITEMS: correlated}
    return model


def render_plan(path, **extra):
    """generate_jmx with a minimal model of one request with a body; returns the bytes of the plan."""
    generate_jmx({"states": [ITEMS], "start": {ITEMS: 1.0}, "transitions": {ITEMS: {"END": 1.0}}},
                 {}, {"vusers": 1, "ramp_up_seconds": 1, "duration_seconds": 10}, str(path),
                 bodies={ITEMS: {"size": {"type": "number", "min": 1, "max": 9, "decimals": 0, "presence": 1.0}}},
                 **extra)
    return Path(path).read_bytes()


def fix_nodes(plan):
    return [node for node in ET.parse(plan).iter("JSR223PreProcessor") if node.get("testname") == FIX_NAME]


def fix_script(plan):
    """The script of the plan's «STORM-AI: fix the body» PreProcessor, already without XML escapes."""
    for prop in fix_nodes(plan)[0].iter("stringProp"):
        if prop.get("name") == "script":
            return prop.text
    raise AssertionError("the PreProcessor has no script")


def embedded_rules(script):
    """The rules as they go between ''' and ''' in the script (without undoing the Groovy escape)."""
    start = script.index("'''") + 3
    return script[start:script.index("'''", start)]


def test_without_rules_there_is_no_preprocessor(tmp_path):
    without = render_plan(tmp_path / "sin.jmx")
    none = render_plan(tmp_path / "none.jmx", body_rules=None)
    empty = render_plan(tmp_path / "empty.jmx", body_rules={})
    assert without == none == empty
    assert FIX_NAME.encode() not in without
    assert b"__BODY_RULES_JSON__" not in without


def test_the_preprocessor_is_the_first_child_of_the_while(tmp_path):
    # Positive control of the previous one: with rules, the block is there, and in its place
    plan = tmp_path / "con.jmx"
    render_plan(plan, body_rules=FIX_RULES)
    root = ET.parse(plan).getroot()
    assert len(fix_nodes(plan)) == 1
    children = list(bench_jmx.child_tree(root, root.find(".//WhileController")))
    first, tree, headers = children[:3]
    assert first.tag == "JSR223PreProcessor" and first.get("testname") == FIX_NAME
    assert tree.tag == "hashTree" and len(tree) == 0
    assert headers.tag == "JSR223PreProcessor" and headers.get("testname") == "Prepare HTTP headers"
    # Outside the While (the login, the session start) there is no other one
    assert sum(1 for node in root.iter() if node.get("testname") == FIX_NAME) == 1


def test_the_rules_travel_inside_the_script(tmp_path):
    rules = {**FIX_RULES, "PUT /items/{id}": {"numbers": {}, "different": [],
                                              "unique": {"note": {"prefix": "año <&> ", "suffix": "\"z"}}}}
    plan = tmp_path / "con.jmx"
    render_plan(plan, body_rules=rules)
    script = fix_script(plan)
    text = embedded_rules(script)
    # Without \ or ''' in the rules, the escape changes nothing except the \ of the JSON (it doubles them)
    assert json.loads(text.replace("\\\\", "\\")) == rules
    assert json.loads(embedded_rules(_body_fix_script(FIX_RULES))) == FIX_RULES
    assert script == _body_fix_script(rules)
    assert "__BODY_RULES_JSON__" not in script


def test_the_script_has_no_jmeter_expressions(tmp_path):
    assert "${" not in FIX_TEMPLATE.read_text(encoding="utf-8")
    assert "${" not in _body_fix_script(FIX_RULES)
    plan = tmp_path / "ref.jmx"
    generate(["--logs", str(REFERENCE), "--session", "--session-users", "1,2,3", "--realistic-bodies"], plan)
    assert "${" not in fix_script(plan)


def test_main_with_the_flag_on_the_reference_log(tmp_path):
    args = ["--logs", str(REFERENCE), "--session", "--session-users", "1,2,3"]
    on = generate([*args, "--sin-ia", "--realistic-bodies"], tmp_path / "on.jmx")
    off = generate([*args, "--sin-ia"], tmp_path / "off.jmx")
    assert len(fix_nodes(on)) == 1
    rules = json.loads(embedded_rules(fix_script(on)).replace("\\\\", "\\"))
    assert rules["POST /api/transfers"]["different"] == [["fromAccountId", "toAccountId"]]
    assert len(rules) == 3
    # Negative control: without the flag there is no PreProcessor
    assert fix_nodes(off) == []
    assert FIX_NAME not in off.read_text(encoding="utf-8")


def test_jar_only_with_the_flag_has_no_preprocessor(tmp_path):
    plan = generate(["--jar", JAR, "--realistic-bodies"], tmp_path / "jar.jmx")
    assert fix_nodes(plan) == []
    assert FIX_NAME not in plan.read_text(encoding="utf-8")


def test_plan_with_the_flag_is_reproducible(tmp_path):
    args = ["--logs", str(REFERENCE), "--session", "--session-users", "1,2,3", "--realistic-bodies"]
    first = hashlib.sha256(generate(args, tmp_path / "a.jmx").read_bytes()).hexdigest()
    second = hashlib.sha256(generate(args, tmp_path / "b.jmx").read_bytes()).hexdigest()
    assert first == second


def test_markov_common_still_fixes_body_ids_the_same_way():
    # If the condition with which markov_common.groovy puts the ids in the body changes, this test warns:
    # body_fix.groovy repeats that same condition to know which fields it must not touch
    common = (TEMPLATES_DIR / "markov_common.groovy").read_text(encoding="utf-8")
    assert "correlation.body_resources?.get(state)" in common
    assert "deletedIds[link.value]" in common
    assert "body.containsKey(link.key)" in common
    # And that of the nested references ("pet": {"id": …}), T-B7b: it always sets them (the session's id or an
    # available one); if there is none, pickNested returns null and the request is skipped before reaching body_fix
    assert "correlation.nested_body_resources?.get(state)" in common
    assert "def pickNested = { String state ->" in common
    assert "if (!available) {\n                return null" in common
    assert "return pickNested(state) == null ? null : pickPathParams(state)" in common
    assert "def chosen = nestedIds == null ? null : pickPathParams(state)" in common
    assert "for (link in nestedIds) {" in common
    fix = FIX_TEMPLATE.read_text(encoding="utf-8")
    assert "body_resources" in fix and "stormDeletedIds" in fix
    assert "correlation?.nested_body_resources?.get(state)" in fix
    assert "nestedLinks.each { field, link ->\n            fixed << field" in fix


# The Groovy bench: it plays JMeter (vars, props and log) with JMeter's Groovy 3
HARNESS = r"""
import groovy.json.JsonOutput
import groovy.json.JsonSlurper

class Vars {
    Map m = [:]
    String get(String k) { m[k] == null ? null : m[k] as String }
    void put(String k, String v) { m[k] = v }
    Object getObject(String k) { m[k] }
    void putObject(String k, Object v) { m[k] = v }
}
def vars = new Vars()
def props = new Properties()
def log = new Expando()
log.error = { String message, Throwable t = null -> System.err.println("ERROR " + message) }
def input = new JsonSlurper().parse(new File(args[1]))
def script = new GroovyShell(new Binding([vars: vars, props: props, log: log])).parse(new File(args[0]).text)
def out = []
input.cases.each { c ->
    vars.putObject("stormModel", input.model)
    vars.putObject("stormIds", c.ids)
    if (c.deleted != null) {
        props.put("stormDeletedIds", c.deleted)
    } else {
        props.remove("stormDeletedIds")
    }
    vars.put("stormState", c.state)
    vars.put("stormBody", c.raw != null ? c.raw : JsonOutput.toJson(c.body))
    script.run()
    out << vars.get("stormBody")
}
println JsonOutput.toJson([bodies: out, rules: vars.getObject("stormBodyRules")])
"""

THREADS_HARNESS = r"""
import groovy.json.JsonOutput
import groovy.json.JsonSlurper
import java.util.concurrent.Callable
import java.util.concurrent.Executors

class Vars {
    Map m = [:]
    String get(String k) { m[k] == null ? null : m[k] as String }
    void put(String k, String v) { m[k] = v }
    Object getObject(String k) { m[k] }
    void putObject(String k, Object v) { m[k] = v }
}
def props = new Properties()            // as in JMeter: one props for all the threads
def log = new Expando()
log.error = { String message, Throwable t = null -> System.err.println("ERROR " + message) }
def input = new JsonSlurper().parse(new File(args[1]))
def text = new File(args[0]).text
def modelJson = JsonOutput.toJson(input.model)
def bodyJson = JsonOutput.toJson(input.body)
int threads = input.threads as int
int calls = input.calls as int
def results = Collections.synchronizedList([])
// Each thread with its vars and its script, compiled before starting the threads
def workers = (1..threads).collect {
    def vars = new Vars()
    [vars, new GroovyShell(new Binding([vars: vars, props: props, log: log])).parse(text)]
}
def pool = Executors.newFixedThreadPool(threads)
def futures = workers.collect { worker ->
    pool.submit({
        def vars = worker[0]
        def script = worker[1]
        def model = new JsonSlurper().parseText(modelJson)
        calls.times {
            vars.putObject("stormModel", model)
            vars.put("stormState", input.state as String)
            vars.put("stormBody", bodyJson)
            script.run()
            results.add(vars.get("stormBody"))
        }
    } as Callable)
}
futures*.get()
pool.shutdown()
println JsonOutput.toJson(results)
"""


def groovy(tmp_path, harness, script, data):
    """Runs `harness` with JMeter's Groovy; returns (stdout as JSON, stderr)."""
    (tmp_path / "harness.groovy").write_text(harness, encoding="utf-8")
    (tmp_path / "fix.groovy").write_text(script, encoding="utf-8")
    (tmp_path / "input.json").write_text(json.dumps(data), encoding="utf-8")
    result = subprocess.run(["java", "-cp", str(JMETER_HOME / "lib" / "*"), "groovy.ui.GroovyMain",
                             str(tmp_path / "harness.groovy"), str(tmp_path / "fix.groovy"),
                             str(tmp_path / "input.json")], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout), result.stderr


def run_fix(tmp_path, cases, rules=FIX_RULES, model=None, raw=False):
    """[output body] of each case (dict if it is an object JSON, text otherwise), the rules read and the stderr.

    With raw=True, the text of stormBody as is, byte for byte.
    """
    out, err = groovy(tmp_path, HARNESS, _body_fix_script(rules),
                      {"model": model if model is not None else fix_model(), "cases": cases})
    if raw:
        return out["bodies"], out["rules"], err
    bodies = []
    for text in out["bodies"]:
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError):
            parsed = text
        bodies.append(parsed if isinstance(parsed, dict) else text)
    return bodies, out["rules"], err


def case(body, **extra):
    return {"state": ITEMS, "body": body, **extra}


@needs_groovy
def test_groovy_numbers_follow_the_quantiles(tmp_path):
    bodies, _, err = run_fix(tmp_path, [case({"size": 0})] * 400)
    sizes = [body["size"] for body in bodies]
    assert len(sizes) == 400 and "ERROR" not in err
    assert min(sizes) >= 1 and max(sizes) <= 100
    assert all(round(size, 2) == size for size in sizes)
    assert len(set(sizes)) > 300                    # it is drawn again, the input 0 is not copied
    assert 35 < sorted(sizes)[200] < 65             # the median of 1..100 is 50.5
    assert sum(1 for size in sizes if size >= 99.99) <= 3   # without piling values up at the maximum
    assert sum(1 for size in sizes if size > 95.1) >= 5      # the last stretch (p95-p100) also comes up
    # Rounding: decimals 0 with Math.round (2.6 -> 3) and decimals 1 with HALF_UP (2.25 -> 2.3)
    rounding = {ITEMS: {"numbers": {"size": {"q": [2.6] * 21, "decimals": 0},
                                    "rate": {"q": [2.25] * 21, "decimals": 1}},
                        "different": [], "unique": {}}}
    rounded, _, _ = run_fix(tmp_path, [case({"size": 0, "rate": 0})] * 10, rules=rounding)
    assert all(body == {"size": 3, "rate": 2.3} for body in rounded)
    # A number the correlation has fixed is not touched
    fixed_rules = {ITEMS: {"numbers": {"sourceId": {"q": quantile_table([5, 6, 7]), "decimals": 0}},
                           "different": [], "unique": {}}}
    kept, _, _ = run_fix(tmp_path, [case({"sourceId": 1}, ids={"/sources": 1})] * 20, rules=fixed_rules,
                         model=fix_model({"sourceId": "/sources"}))
    assert all(body["sourceId"] == 1 for body in kept)
    integers = {ITEMS: {"numbers": {"size": {"q": quantile_table(list(range(1, 101))), "decimals": 0}},
                        "different": [], "unique": {}}}
    whole, _, _ = run_fix(tmp_path, [case({"size": 0})] * 50, rules=integers)
    assert all(isinstance(body["size"], int) for body in whole)


@needs_groovy
def test_groovy_numbers_follow_a_skewed_shape(tmp_path):
    values = [1 + i * 0.09 for i in range(95)] + [200, 400, 600, 800, 1000]   # 95 % below 10
    rules = {ITEMS: {"numbers": {"size": {"q": quantile_table(values), "decimals": 2}},
                     "different": [], "unique": {}}}
    bodies, _, _ = run_fix(tmp_path, [case({"size": 0})] * 400, rules=rules)
    sizes = [body["size"] for body in bodies]
    assert sum(1 for size in sizes if size < 10) >= 0.8 * len(sizes)
    assert min(sizes) >= 1 and max(sizes) <= 1000
    # With a flat interval between the minimum and the maximum it would be around 1 %


@needs_groovy
def test_groovy_different_redraws_the_free_field(tmp_path):
    cases = [case({"sourceId": v, "targetId": v}) for v in (1, 2, 3)] * 50
    bodies, _, err = run_fix(tmp_path, cases)
    assert "ERROR" not in err
    assert all(body["sourceId"] != body["targetId"] for body in bodies)
    # Without correlation the second one is drawn again; the first one stays
    assert [body["sourceId"] for body in bodies] == [c["body"]["sourceId"] for c in cases]
    assert {body["targetId"] for body in bodies} == {1, 2, 3}
    # Those that were already different are not touched
    # They are compared as text: "1" and 1 match
    mixed, _, _ = run_fix(tmp_path, [case({"sourceId": "1", "targetId": 1})] * 30)
    assert all(body["sourceId"] == "1" and body["targetId"] in (2, 3) for body in mixed)
    kept, _, _ = run_fix(tmp_path, [case({"sourceId": 1, "targetId": 2})] * 20)
    assert all(body == {"sourceId": 1, "targetId": 2} for body in kept)
    # With the model weights: if 2 weighs 0.8 and 3 0.1, without 1 about 8 out of 9 come out as 2
    weighted = fix_model()
    weighted["bodies"][ITEMS]["targetId"]["values"] = [[1, 0.1], [2, 0.8], [3, 0.1]]
    drawn, _, _ = run_fix(tmp_path, [case({"sourceId": 1, "targetId": 1})] * 300, model=weighted)
    assert all(body["targetId"] in (2, 3) for body in drawn)
    assert sum(1 for body in drawn if body["targetId"] == 2) >= 0.75 * 300


@needs_groovy
def test_groovy_different_keeps_the_correlated_field(tmp_path):
    model = fix_model({"sourceId": "/sources"})
    cases = [case({"sourceId": 1, "targetId": 1}, ids={"/sources": 1}, deleted={"/sources": ["7"]})] * 100
    bodies, _, _ = run_fix(tmp_path, cases, model=model)
    assert all(body["sourceId"] == 1 and body["targetId"] in (2, 3) for body in bodies)


@needs_groovy
def test_groovy_different_keeps_the_correlated_field_when_it_is_second(tmp_path):
    model = fix_model({"targetId": "/targets"})
    cases = [case({"sourceId": 1, "targetId": 1}, ids={"/targets": 1})] * 100
    bodies, _, _ = run_fix(tmp_path, cases, model=model)
    assert all(body["targetId"] == 1 and body["sourceId"] in (2, 3) for body in bodies)
    # Without an id of that resource in the session (even if there are others), the field is not fixed
    other = [case({"sourceId": 1, "targetId": 1}, ids={"/sources": 1})] * 100
    free, _, _ = run_fix(tmp_path, other, model=model)
    assert all(body["sourceId"] == 1 and body["targetId"] in (2, 3) for body in free)


@needs_groovy
def test_groovy_different_leaves_two_correlated_fields_alone(tmp_path):
    model = fix_model({"sourceId": "/sources", "targetId": "/targets"})
    cases = [case({"sourceId": 2, "targetId": 2}, ids={"/sources": 2, "/targets": 2})] * 50
    bodies, _, err = run_fix(tmp_path, cases, model=model)
    assert "ERROR" not in err
    assert all(body == {"sourceId": 2, "targetId": 2} for body in bodies)


@needs_groovy
def test_groovy_a_deleted_correlated_id_is_not_fixed(tmp_path):
    # Like the «keeps the correlated field» test, with the session's id among the deleted ones. So that
    # it shows, the correlated field is the second one: if it counted as fixed the first one would be drawn
    model = fix_model({"targetId": "/targets"})
    fixed = [case({"sourceId": 1, "targetId": 1}, ids={"/targets": 1}, deleted={"/targets": ["9"]})] * 100
    free = [case({"sourceId": 1, "targetId": 1}, ids={"/targets": 1}, deleted={"/targets": ["1"]})] * 100
    bodies, _, _ = run_fix(tmp_path, fixed + free, model=model)
    assert all(body["targetId"] == 1 and body["sourceId"] in (2, 3) for body in bodies[:100])
    assert all(body["sourceId"] == 1 and body["targetId"] in (2, 3) for body in bodies[100:])


@needs_groovy
def test_groovy_unique_values_never_repeat(tmp_path):
    bodies, _, err = run_fix(tmp_path, [case({"contact": "x"})] * 200)
    contacts = [body["contact"] for body in bodies]
    assert "ERROR" not in err
    assert len(set(contacts)) == 200
    assert all(c.startswith("storm.") and c.endswith("@example.com") and c != "storm.@example.com"
               for c in contacts)
    # The token carries the run: another JVM (other props, the counter goes back to 1) gives other values
    again, _, _ = run_fix(tmp_path, [case({"contact": "x"})] * 200)
    assert not set(contacts) & {body["contact"] for body in again}


@needs_groovy
def test_groovy_unique_values_never_repeat_across_threads(tmp_path):
    out, err = groovy(tmp_path, THREADS_HARNESS, _body_fix_script(FIX_RULES),
                      {"model": fix_model(), "state": ITEMS, "threads": 8, "calls": 100, "body": {"contact": "x"}})
    contacts = [json.loads(body)["contact"] for body in out]
    assert "ERROR" not in err
    assert len(contacts) == 800 and len(set(contacts)) == 800


@needs_groovy
def test_groovy_unique_respects_the_length(tmp_path):
    rules = {ITEMS: {"numbers": {}, "different": [],
                     "unique": {"code": {"prefix": "storm-code-", "suffix": "", "max": 16},
                                "contact": {"prefix": "storm.", "suffix": "@example.com", "max": 16},
                                "note": {"prefix": "n-", "suffix": "-z", "min": 40}}}}
    bodies, _, err = run_fix(tmp_path, [case({"code": "a", "contact": "b", "note": "c"})] * 200, rules=rules)
    assert "ERROR" not in err
    for name in ("code", "contact"):
        values = [body[name] for body in bodies]
        assert all(len(v) <= 16 for v in values), name
        assert len(set(values)) == 200, name
    assert all(body["contact"].endswith("@example.com") for body in bodies)
    notes = [body["note"] for body in bodies]
    assert all(len(v) == 40 and v.startswith("n-x") and v.endswith("-z") for v in notes)
    # In normal mode the padding is only "x" (the final "-" is only for the "counter only" mode)
    assert all(not v[len("n-"):].lstrip("x").startswith("-") for v in notes)
    assert len(set(notes)) == 200
    # When only the counter fits, without pieces of the prefix: 1,000 calls, 1,000 values (before, "sto" + "1"
    # and "st" + "o1" gave the same at call 865)
    tiny = {ITEMS: {"numbers": {}, "different": [],
                    "unique": {"contact": {"prefix": "storm.", "suffix": "@example.com", "max": 16}}}}
    many, _, _ = run_fix(tmp_path, [case({"contact": "b"})] * 1000, rules=tiny)
    contacts = [body["contact"] for body in many]
    assert len(set(contacts)) == 1000 and all(len(c) <= 16 and c.endswith("@example.com") for c in contacts)
    # With min and max in "counter only" mode, the padding ends in "-": 1,500 calls, 1,500 values (with
    # only "x", "xxx" + "1" and "xx" + "x1" gave the same at call 1,189)
    sized = {ITEMS: {"numbers": {}, "different": [],
                     "unique": {"code": {"prefix": "storm-username-", "suffix": "", "min": 4, "max": 8}}}}
    padded, _, _ = run_fix(tmp_path, [case({"code": "a"})] * 1500, rules=sized)
    codes = [body["code"] for body in padded]
    assert len(set(codes)) == 1500 and all(4 <= len(c) <= 8 for c in codes)
    assert codes[0] == "xx-1"
    # If not even the counter and the suffix fit, it is cut at the end: the length is respected all the same
    tight = {ITEMS: {"numbers": {}, "different": [],
                     "unique": {"code": {"prefix": "p-", "suffix": "@example.com", "max": 8}}}}
    short, _, _ = run_fix(tmp_path, [case({"code": "a"})] * 50, rules=tight)
    assert all(len(body["code"]) <= 8 for body in short)


@needs_groovy
def test_groovy_unique_leaves_a_correlated_field_alone(tmp_path):
    model = fix_model({"contact": "/contacts"})
    cases = [case({"contact": 5}, ids={"/contacts": 5})] * 20 + [case({"contact": 5})] * 20
    bodies, _, _ = run_fix(tmp_path, cases, model=model)
    assert all(body["contact"] == 5 for body in bodies[:20])
    assert all(str(body["contact"]).startswith("storm.") for body in bodies[20:])


@needs_groovy
def test_groovy_unique_leaves_a_nested_correlated_field_alone(tmp_path):
    """#7 (T-B7, T-B7b): a nested field that has a creating resource ("contact": {"id": 5}) is never touched:
    markov_common.groovy always sets an id (the session's or an available one) or skips the request.
    It does not matter which ids the session has (none, the deleted one or another resource's)."""
    model = fix_model()
    model["correlation"]["nested_body_resources"] = {ITEMS: {"contact": {"key": "id", "resources": ["/contacts"]}}}
    nested = {"contact": {"id": 5}}
    cases = ([case(nested, ids={"/contacts": 5})] * 20 + [case(nested)] * 20
             + [case(nested, ids={"/contacts": 5}, deleted={"/contacts": ["5"]})] * 20)
    bodies, _, _ = run_fix(tmp_path, cases, model=model)
    assert all(body["contact"] == {"id": 5} for body in bodies)
    model["correlation"]["nested_body_resources"][ITEMS]["contact"]["resources"] = ["/agents", "/contacts"]
    cases = [case(nested, ids={"/contacts": 5})] * 20 + [case(nested, ids={"/agents": 3})] * 20 + [case(nested)] * 20
    bodies, _, _ = run_fix(tmp_path, cases, model=model)
    assert all(body["contact"] == {"id": 5} for body in bodies)
    # Negative test: the same field without a nested reference (without a creator) is rewritten by the rules
    model["correlation"]["nested_body_resources"] = {}
    bodies, _, _ = run_fix(tmp_path, [case(nested)] * 20, model=model)
    assert all(str(body["contact"]).startswith("storm.") for body in bodies)


@needs_groovy
def test_groovy_leaves_the_body_intact_when_something_fails(tmp_path):
    broken = {ITEMS: {"numbers": {"size": {"q": "x", "decimals": 2}}, "different": [],
                      "unique": {"contact": {"prefix": "storm.", "suffix": "@example.com"}}}}
    raw = '{"size": 3,   "contact": "a"}'          # with spaces: if it were written again, it would change
    bodies, _, err = run_fix(tmp_path, [{"state": ITEMS, "raw": raw}], rules=broken, raw=True)
    assert bodies == [raw]
    assert "ERROR STORM-IA bodies: POST /items" in err
    # Also if it fails later, when the numbers have already changed the body: in "unique" or in "different"
    late_unique = {ITEMS: {"numbers": FIX_RULES[ITEMS]["numbers"], "different": [],
                           "unique": {"contact": {"prefix": "storm.", "suffix": "", "max": "zz"}}}}
    late_pair = {ITEMS: {"numbers": FIX_RULES[ITEMS]["numbers"], "different": [5], "unique": {}}}
    for rules in (late_unique, late_pair):
        out, _, late_err = run_fix(tmp_path, [{"state": ITEMS, "raw": raw}], rules=rules, raw=True)
        assert out == [raw]
        assert "ERROR STORM-IA bodies: POST /items" in late_err


@needs_groovy
def test_groovy_leaves_non_json_and_unknown_requests_alone(tmp_path):
    cases = [{"state": ITEMS, "raw": "esto no es json"},
             {"state": ITEMS, "raw": "[1, 2]"},
             {"state": ITEMS, "raw": ""},
             {"state": "GET /other", "raw": '{"size":  3}'},
             {"state": "END", "raw": '{"size":  3}'}]
    bodies, _, err = run_fix(tmp_path, cases, raw=True)
    assert bodies == [c["raw"] for c in cases]
    assert "ERROR" not in err


@needs_groovy
def test_groovy_does_not_add_missing_fields(tmp_path):
    bodies, _, err = run_fix(tmp_path, [case({"other": 1}), case({"sourceId": 1}), case({"targetId": 1})])
    assert "ERROR" not in err
    assert bodies == [{"other": 1}, {"sourceId": 1}, {"targetId": 1}]


@needs_groovy
def test_groovy_reads_rules_with_quotes_and_backslashes(tmp_path):
    form = {"prefix": "a'''b\\c\"d'", "suffix": "''"}
    rules = {ITEMS: {"numbers": {}, "different": [], "unique": {"code": form}}}
    bodies, read, err = run_fix(tmp_path, [case({"code": "x"})] * 3, rules=rules)
    assert "ERROR" not in err
    assert read == rules
    assert all(body["code"].startswith(form["prefix"]) and body["code"].endswith("''") for body in bodies)


def items_log(path, sessions=12):
    """Generic synthetic log: sessions of 5 POST /items 201 200 ms apart, with sourceId and targetId in
    {1, 2, 3} and never equal, a different code on each line and a skewed size."""
    pairs = never_equal(sessions * 5)
    lines = []
    for i, pair in enumerate(pairs):
        session, step = divmod(i, 5)
        ms = session * 60000 + step * 200
        size = round(1 + (i * 37 % 100) * 0.05, 2) if i % 10 else 200.0 + i
        lines.append(json.dumps({"timestamp": f"2026-10-01T09:{ms // 60000:02d}:{ms % 60000 // 1000:02d}."
                                              f"{ms % 1000:03d}Z",
                                 "requestId": f"r{i}", "sessionId": f"s{session}", "userId": 1, "method": "POST",
                                 "endpoint": "/items", "path": "/items", "status": 201, "durationMs": 5,
                                 "body": {**pair, "code": f"lote-{i:03d}k{i * 7 % 11}", "size": size}}))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def jmeter_against_echo(tmp_path, log, flag):
    """main.py plan (with or without the flag) and real JMeter against the echo server: (received bodies, jmeter.log)."""
    port = free_port()
    name = "on" if flag else "off"
    plan = generate(["--logs", str(log), "--sin-ia", *(["--realistic-bodies"] if flag else []),
                     "--host", "127.0.0.1", "--port", str(port)], tmp_path / f"{name}.jmx")
    received = tmp_path / f"rebut_{name}.jsonl"
    server = subprocess.Popen([sys.executable, "-m", "bench.echo_server", "--out", str(received),
                               "--port", str(port), "--logs", str(log)],
                              cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        _wait_for_port(port, server)
        code, output = bench_jmeter.run(plan, tmp_path / f"{name}.jtl", tmp_path / f"jmeter_{name}.log",
                                        {"duration": 10, "vusers": 3, "rampup": 1})
        assert code == 0, output
    finally:
        server.terminate()
        server.wait(timeout=10)
    lines = [json.loads(line) for line in received.read_text(encoding="utf-8").splitlines()]
    bodies = [line["body"] for line in lines if line["method"] == "POST" and line["endpoint"] == "/items"]
    return bodies, (tmp_path / f"jmeter_{name}.log").read_text(encoding="utf-8")


@needs_jmeter
def test_real_jmeter_runs_the_preprocessor(tmp_path):
    log = items_log(tmp_path / "items.jsonl")
    sent = [json.loads(line)["body"] for line in log.read_text(encoding="utf-8").splitlines()]
    bodies, jmeter_log = jmeter_against_echo(tmp_path, log, flag=True)
    assert [line for line in jmeter_log.splitlines() if " ERROR " in line] == []
    assert len(bodies) >= 30
    assert all(body["sourceId"] != body["targetId"] for body in bodies)
    codes = [body["code"] for body in bodies]
    assert len(set(codes)) == len(codes)
    assert not set(codes) & {body["code"] for body in sent}
    sizes = [body["size"] for body in sent]
    assert all(min(sizes) <= body["size"] <= max(sizes) for body in bodies)
    # The shape of the log (90 % below 6), not a flat interval up to 254
    assert sum(1 for body in bodies if body["size"] < 10) >= 0.6 * len(bodies)
    # Control: the same log without the flag does send sources equal to targets (otherwise, the test would see nothing)
    plain, _ = jmeter_against_echo(tmp_path, log, flag=False)
    assert len(plain) >= 30
    assert any(body["sourceId"] == body["targetId"] for body in plain)
    assert sum(1 for body in plain if body["size"] < 10) < 0.3 * len(plain)
