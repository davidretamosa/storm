"""Discovers the application's API by reading its .jar, without running it (static analysis).

From each Spring controller (@RestController) it takes its endpoints from the annotations:

    @RequestMapping("/api/accounts")             <- class prefix
    public class AccountController {
        @PostMapping("/{id}/deposit")           <- HTTP method + rest of the path
        ... deposit(@PathVariable Long id, @RequestBody DepositRequest request)
                                                 <- the body is a DepositRequest
    }

    -> POST /api/accounts/{id}/deposit, body DepositRequest {amount: BigDecimal}

It works with the Spring Boot .jar (classes in BOOT-INF/classes/) and with a plain .jar.
"""
import re
import zipfile

from jar_parser.class_file import read_class

SPRING = "org.springframework.web.bind.annotation."
CONTROLLERS = [SPRING + "RestController", "org.springframework.stereotype.Controller"]

# Annotation -> HTTP method. @RequestMapping carries the method inside: method = RequestMethod.GET
MAPPINGS = {
    SPRING + "GetMapping": "GET",
    SPRING + "PostMapping": "POST",
    SPRING + "PutMapping": "PUT",
    SPRING + "DeleteMapping": "DELETE",
    SPRING + "PatchMapping": "PATCH",
    SPRING + "RequestMapping": None,
}

# ${property:default value} -> default value (generated interfaces use it)
PLACEHOLDER = re.compile(r"\$\{[^}:]*(?::([^}]*))?\}")

def read_jar_classes(jar_path):
    """Reads all the application classes inside the .jar.

    Returns {class name: class read}. The libraries the Spring Boot .jar carries
    inside (BOOT-INF/lib/) are skipped, because they are not application code.
    """
    classes = {}
    with zipfile.ZipFile(jar_path) as jar:
        for name in jar.namelist():
            if not name.endswith(".class") or name.startswith("BOOT-INF/lib/"):
                continue
            info = read_class(jar.read(name))
            classes[info["name"]] = info
    return classes

def resolve_placeholders(path):
    """'${openapi.api.base-path:/api}/owners' -> '/api/owners' (uses the default value)."""
    return PLACEHOLDER.sub(lambda match: match.group(1) or "", path)

def paths_of(annotation):
    """Paths of an annotation: @GetMapping("/{id}") -> ["/{id}"] ; @GetMapping -> [""]."""
    values = annotation["values"]
    paths = values.get("value") or values.get("path") or [""]
    if isinstance(paths, str):
        paths = [paths]
    return [resolve_placeholders(path) for path in paths]

def http_methods_of(annotation):
    """HTTP methods of an annotation: @PostMapping -> ["POST"] ; @RequestMapping(method=GET) -> ["GET"]."""
    method = MAPPINGS[annotation["type"]]
    if method is not None:
        return [method]
    methods = annotation["values"].get("method") or ["GET"]
    return methods if isinstance(methods, list) else [methods]


def class_prefixes(info):
    """Prefixes of the @RequestMapping of a class or interface; [] if it has none."""
    for annotation in info["annotations"]:
        if annotation["type"] == SPRING + "RequestMapping":
            return paths_of(annotation)
    return []


def all_interfaces(classes, info, seen=None):
    """Interfaces of a class (and those they extend) that are inside the .jar."""
    seen = seen if seen is not None else []
    for name in info.get("interfaces", []):
        if name in classes and name not in seen:
            seen.append(name)
            all_interfaces(classes, classes[name], seen)
    return seen


def join_paths(prefix, path):
    """'/api/accounts' + '/{id}/deposit' -> '/api/accounts/{id}/deposit'."""
    full = "/" + prefix.strip("/") + "/" + path.strip("/")
    full = full.replace("//", "/")
    if len(full) > 1:
        full = full.rstrip("/")
    return full


def dto_fields(classes, class_name):
    """Fields of a DTO: {"amount": "BigDecimal", ...}. None if the class is not in the .jar."""
    if class_name not in classes:
        return None
    fields = {}
    for field in classes[class_name]["fields"]:
        if not field["static"]:
            fields[field["name"]] = field["type"].split(".")[-1]  # java.math.BigDecimal -> BigDecimal
    return fields


# ---------------------------------------------------------------------------
# Schema of a DTO: type of each field and its validation rules (@Pattern, @Size, @Min...)
# ---------------------------------------------------------------------------

VALIDATION = ("jakarta.validation.constraints.", "javax.validation.constraints.")
COLLECTIONS = {
    "java.util.List", "java.util.Set", "java.util.Collection", "java.util.ArrayList",
    "java.util.HashSet", "java.util.LinkedList", "java.util.SortedSet", "java.util.LinkedHashSet",
}
MAX_DEPTH = 3   # levels of objects inside objects


def field_rules(annotations):
    """Validation rules declared by the annotations of a field (or of its getter):

    [@Pattern(regexp="^[0-9]*$"), @Size(max=20)] -> {"pattern": "^[0-9]*$", "max_len": 20}

    min/max apply to numbers; min_len/max_len, to texts and lists.
    """
    rules = {}

    def lower(key, value):
        rules[key] = value if key not in rules else max(rules[key], value)

    def upper(key, value):
        rules[key] = value if key not in rules else min(rules[key], value)

    for annotation in annotations:
        full = annotation["type"]
        name = full.split(".")[-1]
        values = annotation["values"]
        if full.startswith(VALIDATION):
            if name == "Pattern" and values.get("regexp"):
                rules["pattern"] = values["regexp"]
            elif name == "Size":
                if values.get("min", 0) > 0:
                    lower("min_len", values["min"])
                if "max" in values:
                    upper("max_len", values["max"])
            elif name == "Min":
                lower("min", values.get("value", 0))
            elif name == "Max":
                upper("max", values.get("value", 0))
            elif name in ("DecimalMin", "DecimalMax"):
                try:
                    number = float(values.get("value"))
                except (TypeError, ValueError):
                    continue
                (lower if name == "DecimalMin" else upper)("min" if name == "DecimalMin" else "max", number)
            elif name == "Positive":
                lower("min", 1)
            elif name == "PositiveOrZero":
                lower("min", 0)
            elif name == "Negative":
                upper("max", -1)
            elif name == "NegativeOrZero":
                upper("max", 0)
            elif name == "Digits":
                rules["decimals"] = values.get("fraction", 0)
                rules["digits"] = values.get("integer", 0)
            elif name == "Email":
                rules["email"] = True
            elif name == "NotBlank" or name == "NotEmpty":
                lower("min_len", 1)
                rules["required"] = True
            elif name == "NotNull":
                rules["required"] = True
            elif name == "Future" or name == "FutureOrPresent":
                rules["future"] = True
            elif name == "Past" or name == "PastOrPresent":
                rules["past"] = True
        elif name == "JsonFormat" and values.get("pattern"):
            rules["format"] = values["pattern"]
        elif name == "DateTimeFormat" and (values.get("pattern") or values.get("value")):
            rules.setdefault("format", values.get("pattern") or values.get("value"))
    return rules


DTO_SUFFIXES = ("Dto", "DTO", "Request", "Response", "Input", "Form", "Resource", "Payload")


def merge_rules(own, other):
    """Merges two sets of rules of the same field: a value that meets both is valid."""
    merged = dict(own)
    for key, value in other.items():
        if key not in merged:
            merged[key] = value
        elif key in ("min", "min_len"):
            merged[key] = max(merged[key], value)
        elif key == "required":
            merged[key] = True
        elif key in ("max", "max_len", "digits"):
            merged[key] = min(merged[key], value)
        elif key == "pattern" and merged[key] != value:
            merged["patterns"] = merged.get("patterns", []) + [value]
    return merged


def entity_of(classes, class_name):
    """The entity a DTO corresponds to ('OwnerDto' -> 'Owner'), if there is only one with that name.

    Many apps validate in the entity and not in the DTO (Hibernate fails when saving, and the API answers 500).
    'OwnerFieldsDto' -> 'OwnerFields' -> 'Owner' also works: words are removed from the end.
    """
    simple = class_name.split(".")[-1]
    for suffix in DTO_SUFFIXES:
        if simple.endswith(suffix) and len(simple) > len(suffix):
            simple = simple[:-len(suffix)]
            break
    else:
        return None
    words = re.findall(r"[A-Z][a-z0-9]*|[a-z0-9]+", simple)
    while words:
        wanted = "".join(words)
        found = [name for name in classes
                 if name.split(".")[-1] == wanted and name != class_name and not name.split(".")[-1].endswith(DTO_SUFFIXES)]
        if found:
            return found[0] if len(found) == 1 else None
        words = words[:-1]
    return None


def json_name(annotations, default):
    """Name of the field in the JSON: the one in @JsonProperty("x") if it has it."""
    for annotation in annotations:
        if annotation["type"].endswith(".JsonProperty") and annotation["values"].get("value"):
            return annotation["values"]["value"]
    return default


def element_type(type_name, signature):
    """What the elements of a list are: List<Role> -> 'com.x.Role' ; Role[] -> 'com.x.Role'."""
    if type_name.endswith("[]"):
        return type_name[:-2]
    match = re.search(r"<[+*-]?L([^<;]+)", signature or "")
    return match.group(1).replace("/", ".") if match else None


def type_info(classes, type_name, signature, depth, stack):
    """What a type is: text, number, list (of what), enum (which values) or object (which fields)."""
    info = {"type": type_name.split(".")[-1]}
    if type_name in COLLECTIONS or type_name.endswith("[]"):
        info["collection"] = True
        element = element_type(type_name, signature)
        info["element"] = type_info(classes, element, None, depth + 1, stack) if element else None
        return info
    cls = classes.get(type_name)
    if cls is not None and depth <= MAX_DEPTH and type_name not in stack:
        constants = [f["name"] for f in cls["fields"] if f["enum"]]
        if constants:
            info["enum"] = constants
        else:
            info["fields"] = dto_schema(classes, type_name, depth + 1, stack + (type_name,))
    return info


def dto_schema(classes, class_name, depth=0, stack=()):
    """Fields of a DTO with their type and their validation rules. None if the class is not in the .jar.

    {"telephone": {"type": "String", "rules": {"pattern": "^[0-9]*$", "max_len": 20}},
     "specialties": {"type": "List", "collection": True, "element": {...}, "rules": {}}, ...}

    It includes the inherited fields. The rules are read from the field and from its getter (the DTOs generated
    by OpenAPI carry the annotations on the getter).
    """
    if class_name not in classes:
        return None
    chain = []
    current = class_name
    while current in classes and current not in chain:
        chain.insert(0, current)         # first the class at the top (the one that is inherited)
        current = classes[current].get("super")

    schema = {}
    for owner in chain:
        for field, annotations in annotated_fields(classes, owner):
            entry = type_info(classes, field["type"], field["signature"], depth, stack + (class_name,))
            entry["rules"] = field_rules(annotations)
            schema[json_name(annotations, field["name"])] = entry

    # Rules of the entity with the same name (OwnerDto -> Owner), field by field
    entity = entity_of(classes, class_name)
    if entity:
        entity_chain = []
        current = entity
        while current in classes and current not in entity_chain:
            entity_chain.insert(0, current)
            current = classes[current].get("super")
        for owner in entity_chain:
            for field, annotations in annotated_fields(classes, owner):
                entry = schema.get(json_name(annotations, field["name"]))
                if entry is not None:
                    entry["rules"] = merge_rules(entry["rules"], field_rules(annotations))
    return schema


def annotated_fields(classes, class_name):
    """The fields of ONE class with their annotations and those of its getter."""
    info = classes[class_name]
    getters = {m["name"]: m["annotations"] for m in info["methods"]}
    for field in info["fields"]:
        if field["static"] or field["enum"]:
            continue
        cap = field["name"][:1].upper() + field["name"][1:]
        yield field, field["annotations"] + getters.get("get" + cap, []) + getters.get("is" + cap, [])


def request_body(classes, method):
    """If the method has a parameter with @RequestBody, its type and its fields."""
    for position, annotations in enumerate(method["param_annotations"]):
        for annotation in annotations:
            if annotation["type"] == SPRING + "RequestBody":
                body_type = method["params"][position]
                return {
                    "type": body_type,
                    "fields": dto_fields(classes, body_type),
                    "schema": dto_schema(classes, body_type),
                }
    return None


def parse_jar(jar_path):
    """List of the application's endpoints, e.g.:

    [{"method": "POST", "endpoint": "/api/accounts/{id}/deposit",
      "controller": "com.pae.bankapp.controller.AccountController", "handler": "deposit",
      "body": {"type": "com.pae.bankapp.dto.DepositRequest", "fields": {"amount": "BigDecimal"}}},
     ...]
    """
    classes = read_jar_classes(jar_path)
    endpoints = []

    for class_name, info in classes.items():
        # 1. Only the controllers
        class_types = [a["type"] for a in info["annotations"]]
        if not any(controller in class_types for controller in CONTROLLERS):
            continue

        # 2. Class prefix: @RequestMapping("/api/accounts"); if it has none, the interface's
        own_prefixes = class_prefixes(info)
        sources = [(info, own_prefixes)]
        for interface_name in all_interfaces(classes, info):
            interface = classes[interface_name]
            sources.append((interface, own_prefixes or class_prefixes(interface)))

        # 3. Each method with @GetMapping, @PostMapping... is an endpoint
        found = set()
        for source, prefixes in sources:
            for method in source["methods"]:
                for annotation in method["annotations"]:
                    if annotation["type"] not in MAPPINGS:
                        continue
                    for prefix in prefixes or [""]:
                        for path in paths_of(annotation):
                            for http_method in http_methods_of(annotation):
                                endpoint = join_paths(prefix, path)
                                if (http_method, endpoint) in found:  # already seen (e.g. repeated method)
                                    continue
                                found.add((http_method, endpoint))
                                endpoints.append({
                                    "method": http_method,
                                    "endpoint": endpoint,
                                    "controller": class_name,
                                    "handler": method["name"],
                                    "body": request_body(classes, method),
                                })

    endpoints.sort(key=lambda e: (e["endpoint"], e["method"]))
    return endpoints


def compare_with_logs(endpoints, df):
    """Matches the .jar's API against what appears in the logs:

    - never_used: endpoints that exist in the .jar but nobody has used in the logs
      (the .jmx will not test them, because the Markov chain only knows what was observed).
    - unknown: log requests that are not in the .jar (old .jar? error in the log?).
    """
    in_jar = set()
    for e in endpoints:
        in_jar.add(e["method"] + " " + e["endpoint"])

    in_logs = set(df["method"] + " " + df["endpoint"])
    return {
        "never_used": sorted(in_jar - in_logs),
        "unknown": sorted(in_logs - in_jar),
    }
