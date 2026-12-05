"""Datos de cada petición: los valores de los {id} de la ruta y los bodies JSON.

Todo se guarda como "distribuciones": listas [valor, probabilidad]. JMeter elige un valor
al azar con esas probabilidades, así las peticiones se parecen a las reales sin repetirse.

Funciones que usa main.py:
- build_path_params(tabla)            -> valores de los {id}        (sección 2)
- build_body_models(tabla, endpoints) -> cómo es cada body          (secciones 3 y 4)
"""
import datetime
import json
import re
from collections import Counter
from decimal import Decimal
from urllib.parse import parse_qsl, quote

from traffic_model.status_filter import successful_rows
from traffic_model.regex_sample import sample as regex_sample

# Un {parámetro} dentro de una ruta: en "/api/accounts/{id}" encuentra "id"
PATH_PARAM = re.compile(r"\{(\w+)\}")

# Campos que son identificadores: "id", "userId", "fromAccountId", "account_id"...
# Se toman de los valores vistos (no de un rango) para no inventar ids que no existen.
ID_FIELD = re.compile(r"(^id$|Id$|_id$)")

# Como mucho se guardan los 50 valores más frecuentes de cada campo
MAX_VALUES = 50


# ---------------------------------------------------------------------------
# 1. Herramienta común: de una lista de valores a [valor, probabilidad]
# ---------------------------------------------------------------------------

def distribution(values):
    """["3", "4", "3"] -> [["3", 0.67], ["4", 0.33]] (los MAX_VALUES más frecuentes)."""
    counts = Counter()
    for value in values:
        # Se cuenta su versión en texto JSON, para poder contar también objetos y listas
        key = json.dumps(value, sort_keys=True, ensure_ascii=False)
        if "${" in key:
            continue  # JMeter interpreta ${...}: estos valores no se pueden meter en el plan
        counts[key] += 1

    top = counts.most_common(MAX_VALUES)
    total = sum(count for _, count in top)

    result = []
    for key, count in top:
        result.append([json.loads(key), count / total])
    return result


# ---------------------------------------------------------------------------
# 2. {id} de las rutas: /api/accounts/{id} -> qué números se usan
# ---------------------------------------------------------------------------

def path_regex(endpoint):
    """'/api/accounts/{id}/deposit' -> patrón que en '/api/accounts/3/deposit' captura id = 3."""
    pattern = ""
    for part in re.split(r"(\{\w+\})", endpoint):   # ["/api/accounts/", "{id}", "/deposit"]
        if PATH_PARAM.fullmatch(part):
            name = part[1:-1]                        # "{id}" -> "id"
            pattern += f"(?P<{name}>[^/]+)"          # cualquier texto sin "/", con nombre "id"
        else:
            pattern += re.escape(part)               # texto fijo, tal cual
    return re.compile("^" + pattern + "$")


def build_path_params(df, only_2xx=False):
    """Por cada petición con {parámetros}, los valores vistos en la columna 'path' y su frecuencia:

    {"GET /api/accounts/{id}": {"id": [["3", 0.4], ["1", 0.3], ...]}, ...}

    Con only_2xx=True (tráfico habitual, por defecto; se apaga con --no-habitual-traffic o --sin-ia), los valores salen solo de las respuestas 2xx
    (y de las líneas sin código), salvo en las peticiones que no tienen ninguna 2xx.

    Sin logs devuelve {}: JMeter usará 1.
    """
    result = {}
    if df is None or df.empty:
        return result

    for (method, endpoint), group in df.groupby(["method", "endpoint"]):
        params = PATH_PARAM.findall(endpoint)        # "/api/accounts/{id}" -> ["id"]
        if not params:
            continue                                 # ruta sin {parámetros}: nada que hacer

        if only_2xx:
            # Solo los {id} de las peticiones que la app aceptó; si una petición no tiene
            # ninguna 2xx, se queda entera (si no, desaparecería del plan)
            accepted = successful_rows(group)
            if not accepted.empty:
                group = accepted

        # Sacamos el valor de cada parámetro de cada ruta concreta del log
        regex = path_regex(endpoint)
        values = {}
        for name in params:
            values[name] = []
        for path in group["path"].dropna():          # "/api/accounts/3", "/api/accounts/4"...
            path = path.split("?")[0]                # "/api/accounts/1/transactions?page=0" -> sin "?page=0"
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
    """Aprende las combinaciones de parámetros de consulta por petición."""
    result = {}

    if df is None or df.empty or "query" not in df.columns:
        return result

    for (method, endpoint), group in df.groupby(["method", "endpoint"]):
        values = group["query"].fillna("").tolist()

        # Solo modelamos peticiones con parámetros de consulta
        if any(values):
            request = method + " " + endpoint
            result[request] = distribution(values)

    return result

# ---------------------------------------------------------------------------
# Cabeceras y parámetros de consulta que el .jar declara obligatorios
# ---------------------------------------------------------------------------

INPUT_NUMBER_TYPES = {"int", "long", "short", "byte", "float", "double", "java.lang.Integer", "java.lang.Long",
                "java.lang.Short", "java.lang.Byte", "java.lang.Float", "java.lang.Double",
                "java.math.BigDecimal", "java.math.BigInteger"}
INPUT_DATE_TYPES = {"java.time.LocalDate", "java.time.LocalDateTime", "java.time.LocalTime", "java.time.Instant",
              "java.time.OffsetDateTime", "java.time.ZonedDateTime", "java.util.Date"}
PAGE_NAMES = {"page": "0", "pageno": "0", "pagenumber": "0", "size": "10", "pagesize": "10", "limit": "10"}


def simple_value(name, java_type, enum=None):
    """Un valor que la app acepta para una cabecera o un parámetro de consulta, según su tipo (y su nombre)."""
    key = re.sub(r"[^a-z]", "", name.lower())
    if enum:
        return enum[0]
    if java_type in INPUT_NUMBER_TYPES:
        return PAGE_NAMES.get(key, "1")
    if java_type in ("boolean", "java.lang.Boolean"):
        return "true"
    if java_type in INPUT_DATE_TYPES:
        return date_value(java_type.split(".")[-1], {}, name)
    if java_type == "java.util.UUID":
        return "123e4567-e89b-12d3-a456-426614174000"
    if "email" in key:
        return "test@example.com"
    if key.endswith("id"):               # X-User-Id, ownerId...: un texto que la app busca como id
        return "1"
    return "test"


def jar_header_models(endpoints, existing):
    """Cabeceras obligatorias del .jar: {"GET /api/cart": [[{"X-User-Id": ["1"]}, 1.0]]}.

    Si los logs ya traen cabeceras de esa petición, se les añaden las obligatorias que falten.
    """
    result = {}
    for endpoint in endpoints or []:
        required = {h["name"]: [simple_value(h["name"], h["type"], h["enum"])] for h in endpoint.get("headers") or []}
        if not required:
            continue
        state = endpoint["method"] + " " + endpoint["endpoint"]
        if state in existing:
            combinations = []
            for headers, probability in existing[state]:
                present = {name.lower() for name in headers}
                missing = {name: value for name, value in required.items() if name.lower() not in present}
                combinations.append([{**headers, **missing}, probability])
            result[state] = combinations
        else:
            result[state] = [[required, 1.0]]
    return result


def jar_query_params(endpoints, existing):
    """Parámetros de consulta obligatorios del .jar: {"GET /api/products/search": [["keyword=test", 1.0]]}.

    Si los logs ya traen parámetros de esa petición, se les añaden los obligatorios que falten.
    """
    result = {}
    for endpoint in endpoints or []:
        required = [(q["name"], simple_value(q["name"], q["type"], q["enum"])) for q in endpoint.get("query") or []]
        if not required:
            continue
        state = endpoint["method"] + " " + endpoint["endpoint"]
        combinations = existing.get(state) or [["", 1.0]]
        result[state] = []
        for query, probability in combinations:
            present = {name for name, _ in parse_qsl(query, keep_blank_values=True)}
            missing = [f"{quote(name)}={quote(value)}" for name, value in required if name not in present]
            result[state].append(["&".join(part for part in [query, *missing] if part), probability])
    return result


def typed_path_values(name, entry):
    """Valores de un {parámetro} de ruta que NO es un id: booleano, enum o fecha. None si puede ser un id."""
    java_type = entry["type"]
    if entry.get("enum"):
        return [[value, round(1 / len(entry["enum"]), 4)] for value in entry["enum"]]
    if java_type in ("boolean", "java.lang.Boolean"):
        return [["true", 0.5], ["false", 0.5]]
    if java_type in INPUT_DATE_TYPES:
        return [[simple_value(name, java_type), 1.0]]
    return None


def jar_path_params(endpoints, existing):
    """{ "GET /api/tasks/completed/{status}": {"status": [["true", 0.5], ["false", 0.5]]} }

    Solo para los parámetros de ruta que el .jar declara booleanos, enums o fechas: ahí un id creado por la
    sesión nunca vale (completed/7 da 500). Lo aprendido de los logs tiene prioridad.
    """
    result = {}
    for endpoint in endpoints or []:
        state = endpoint["method"] + " " + endpoint["endpoint"]
        for name, entry in (endpoint.get("path_types") or {}).items():
            if existing.get(state, {}).get(name):
                continue
            values = typed_path_values(name, entry)
            if values:
                result.setdefault(state, {})[name] = values
    return result


def drop_typed_links(correlation, typed_params):
    """Quita de la correlación los parámetros que son booleanos/enums/fechas: no se rellenan con ids creados."""
    for state, params in typed_params.items():
        links = correlation.get("path_resources", {}).get(state)
        if not links:
            continue
        for name in params:
            links.pop(name, None)
        if not links:
            del correlation["path_resources"][state]


# ---------------------------------------------------------------------------
# 3. Bodies desde los logs: cómo es cada campo
# ---------------------------------------------------------------------------

def build_body_models(df, endpoints=None, only_2xx=False):
    """Cómo es el body de cada petición, campo a campo:

    {"POST /api/transfers": {"amount":  {"type": "number", "min": 5.2, "max": 250.0, "decimals": 2, "presence": 1.0},
                             "concept": {"type": "choice", "values": [["luz", 0.5], ...], "presence": 1.0}}}

    - number:   un valor al azar entre el mínimo y el máximo vistos (importes, cantidades).
    - choice:   uno de los valores vistos, según su frecuencia (textos, ids, objetos).
    - presence: en qué proporción de bodies aparece el campo (1.0 = en todos).

    Si se pasa el .jar (endpoints), las peticiones SIN ningún body en los logs lo generan
    desde su DTO (sección 4). Si hay bodies en los logs, mandan los logs.
    Con only_2xx=True (capa de IA), cada petición con bodies 2xx que llevan campos usa solo esos bodies.
    """
    result = models_from_logs(df)
    if only_2xx:
        # Las peticiones sin bodies 2xx con campos se quedan el modelo de todas las filas
        good = models_from_logs(successful_rows(df))
        for request, fields in good.items():
            if fields:
                result[request] = fields
    if endpoints:
        add_bodies_from_dto(result, endpoints)
    return result


def models_from_logs(df):
    """Modelo de cada campo a partir de los bodies vistos en los logs."""
    result = {}
    if df is None or df.empty or "body" not in df.columns:
        return result

    with_body = df.dropna(subset=["body"])           # solo las peticiones que llevan body
    for (method, endpoint), group in with_body.groupby(["method", "endpoint"]):
        bodies = []
        for body in group["body"]:
            if isinstance(body, dict):
                bodies.append(body)
        if not bodies:
            continue

        # Juntamos los valores de cada campo: {"amount": [55.6, 200.0, ...], "concept": ["luz", ...]}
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
    """Modelo de un campo: "number" si todos sus valores son números (y no es un id), si no "choice"."""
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
            "decimals": min(2, decimals),   # como mucho 2 decimales (céntimos)
            "presence": presence,
        }
    return {"type": "choice", "values": distribution(values), "presence": presence}


def decimals_of(value):
    """55.6 -> 1 ; 200.25 -> 2 ; 3 -> 0."""
    exponent = Decimal(str(value)).as_tuple().exponent
    if not isinstance(exponent, int):
        return 0                            # infinito o "no es un número"
    return max(0, -exponent)


# ---------------------------------------------------------------------------
# 4. Bodies desde el .jar: si no hay ninguno en los logs, desde los campos del DTO
# ---------------------------------------------------------------------------

NUMBER_TYPES = {"int", "long", "short", "byte", "Integer", "Long", "Short", "Byte", "BigInteger"}
DECIMAL_TYPES = {"double", "float", "Double", "Float", "BigDecimal"}


def add_bodies_from_dto(result, endpoints):
    """Añade a `result` el body de las peticiones que no tienen ninguno en los logs,
    a partir de los campos de su DTO."""
    for e in endpoints:
        if not e["body"] or not e["body"]["fields"]:
            continue                        # la petición no lleva body
        request = e["method"] + " " + e["endpoint"]
        if request in result:
            continue                        # ya tiene bodies de los logs: mandan los logs

        fields = {}
        schema = e["body"].get("schema")
        if schema:
            # Con el esquema del .jar: tipos, listas, objetos y reglas de validación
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
    """Modelo de un campo sin ejemplos, según su tipo Java. None si no sabemos generarlo.

    Son SUPOSICIONES (no datos de la app): ver GUIA.md / Suposiciones.
    """
    if ID_FIELD.search(name) and java_type in NUMBER_TYPES:
        return {"type": "choice", "values": [[1, 1.0]], "presence": 1.0}       # un id que suele existir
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
    return None                             # listas, objetos anidados...: no se generan


# ---------------------------------------------------------------------------
# 5. Bodies desde el .jar con sus reglas de validación (@Pattern, @Size, @Min, @Email...)
# ---------------------------------------------------------------------------

# Fecha de ejemplo: ni pasada ni futura si el DTO no dice nada; 2030 si pide @Future; 2020 si pide @Past
SAMPLE_DATES = {"neutral": (2026, 6, 15), "future": (2030, 6, 15), "past": (2020, 6, 15)}
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December"]
DATE_TYPES = {"LocalDate", "LocalDateTime", "LocalTime", "Instant", "OffsetDateTime", "ZonedDateTime", "Date"}
TEXT_TYPES = {"String", "CharSequence", "UUID"}


def format_java_date(pattern, year, month, day):
    """Escribe una fecha (a las 14:30:45) con un patrón de Java: 'dd/MM/yyyy' -> '15/06/2030'."""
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


DATE_VARIETY = 365   # cuántas fechas distintas se reparten (un año)


def date_values(java_type, rules, name=""):
    """Fechas distintas para un campo de fecha, una por día durante un año.

    Con una sola fecha fija, las apps con calendario (reservas, citas) responden 409 en cuanto se
    ocupa ese día. Las fechas van hacia delante (hacia atrás si el DTO pide @Past o es una fecha de nacimiento).
    """
    values = []
    for offset in range(DATE_VARIETY):
        value = date_value(java_type, rules, name, offset)
        if value not in values:
            values.append(value)
    return values


def date_value(java_type, rules, name="", offset=0):
    """Fecha o fecha-hora de ejemplo, con el formato que pida @JsonFormat y respetando @Future/@Past.

    offset: días que se separa de la fecha base (hacia delante, o hacia atrás si es una fecha pasada).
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
    """Un texto que cumple @Pattern, @Email y @Size."""
    min_len = rules.get("min_len", 0)
    max_len = rules.get("max_len")
    if java_type == "UUID":
        return "123e4567-e89b-12d3-a456-426614174000"
    patterns = ([rules["pattern"]] if rules.get("pattern") else []) + rules.get("patterns", [])
    if rules.get("digits") and not patterns:
        patterns = [r"\d{%d}" % rules["digits"]]       # @Digits en un texto: exactamente esas cifras
    if patterns:
        # Un texto que cumpla todas las expresiones a la vez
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
    """Número entre el mínimo y el máximo que declare el DTO (por defecto, de 1 a 100)."""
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
    """Un valor fijo a partir del modelo de un campo (para meter dentro de listas y objetos)."""
    if model["type"] == "number":
        value = model["min"]
        return float(value) if model["decimals"] else int(value)
    return model["values"][0][0]


def schema_field_model(name, entry):
    """Modelo de un campo a partir de su entrada del esquema del .jar. None si no sabemos generarlo."""
    java_type = entry["type"]
    rules = entry.get("rules", {})

    if entry.get("collection"):
        # Lista vacía, salvo que el DTO pida al menos un elemento (@NotEmpty, @Size(min=1))
        items = []
        element = entry.get("element")
        if rules.get("min_len", 0) >= 1 and element:
            # El elemento de una lista se manda siempre (la lista ya lo pide), aunque sea un objeto
            model = schema_field_model(name, dict(element, rules={**element.get("rules", {}), "required": True}))
            if model is not None:
                items = [static_value(model)]
        return {"type": "choice", "values": [[items, 1.0]], "presence": 1.0}

    if entry.get("enum"):
        constants = entry["enum"]
        return {"type": "choice", "values": [[value, 1 / len(constants)] for value in constants], "presence": 1.0}

    if entry.get("fields") is not None:
        # Un objeto anidado suele ser una referencia a otra entidad ("category": {"category_id": 1}).
        # Con un id inventado la app falla (clave foránea inexistente), así que solo se manda si el DTO
        # lo exige (@NotNull); si es opcional se omite.
        if not rules.get("required"):
            return None
        nested = {}
        for field_name, field_entry in entry["fields"].items():
            model = schema_field_model(field_name, field_entry)
            if model is not None:
                nested[field_name] = static_value(model)
        return {"type": "choice", "values": [[nested, 1.0]], "presence": 1.0}

    if ID_FIELD.search(name) and java_type in NUMBER_TYPES:
        return {"type": "choice", "values": [[1, 1.0]], "presence": 1.0}    # un id que suele existir
    if java_type in NUMBER_TYPES or java_type in DECIMAL_TYPES:
        return number_model(java_type, rules)
    if java_type in TEXT_TYPES:
        return {"type": "choice", "values": [[text_value(java_type, name, rules), 1.0]], "presence": 1.0}
    if java_type in DATE_TYPES:
        dates = date_values(java_type, rules, name)
        return {"type": "choice", "values": [[value, 1 / len(dates)] for value in dates], "presence": 1.0}
    return default_field_model(name, java_type)
