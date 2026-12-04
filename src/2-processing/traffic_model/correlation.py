
"""Correlación: que cada usuario virtual reutilice los ids que le devuelve la app.

La correlación admite dos estilos de API:

1. REST clásico:
   POST /api/accounts -> GET /api/accounts/{id}

2. APIs con verbos en las rutas:
   POST /api/events/addevent -> GET /api/events/getevent/{event_id}

También admite parámetros genéricos como {id}, comparando los recursos
presentes en las rutas de creación y consulta.
"""

import re

from traffic_model.payloads import ID_FIELD, PATH_PARAM


# Verbos habituales que aparecen dentro de las rutas de las APIs.
OPERATION_PREFIXES = (
    "create",
    "add",
    "get",
    "find",
    "fetch",
    "read",
    "delete",
    "remove",
    "update",
    "edit",
    "register",
    "list",
)


def created_resource(state):
    """Identifica los POST que crean recursos.

    Ejemplos:
        POST /api/accounts
            -> /api/accounts

        POST /api/attendees/addattendee/{eventId}
            -> /api/attendees/addattendee

        POST /api/accounts/{id}/deposit
            -> None

        POST /api/owners/{ownerId}/pets
            -> /api/owners/{ownerId}/pets   (colección bajo un padre: crea una mascota)
    """
    method, endpoint = state.split(" ", 1)

    if method != "POST":
        return None

    # Los POST sin parámetros mantienen el comportamiento anterior.
    if not PATH_PARAM.search(endpoint):
        return endpoint

    # Eliminamos los parámetros para analizar los segmentos de la ruta.
    route = PATH_PARAM.sub("", endpoint).rstrip("/")
    segments = route.strip("/").split("/")

    if len(segments) < 2:
        return None

    action = segments[-1].lower()
    parent = segments[-2].lower()

    # Solo aceptamos verbos que indiquen creación.
    creation_prefixes = ("create", "add", "register")

    for prefix in creation_prefixes:
        if action.startswith(prefix) and len(action) > len(prefix):
            action_resource = singularize(action[len(prefix):])
            parent_resource = singularize(parent)

            # El nombre del recurso debe coincidir con el segmento anterior.
            if action_resource == parent_resource:
                return route

    return nested_collection(endpoint)


def nested_collection(endpoint):
    """POST a una colección bajo un padre: /x/{xId}/hijos crea un hijo.

    El último trozo de la ruta tiene que ser un nombre en plural, no un {parámetro}
    ni una acción en singular (/accounts/{id}/deposit, /employees/{id}/delete).
    El recurso es la ruta tal cual, con sus parámetros: /api/owners/{ownerId}/pets.
    """
    last = endpoint.rstrip("/").split("/")[-1]

    if PATH_PARAM.fullmatch(last) or not _is_plural_noun(last):
        return None

    return endpoint.rstrip("/")


def _is_plural_noun(segment):
    """pets, visits, addresses: sí. deposit, delete, status, analysis: no."""
    word = segment.lower()

    if not word.isalpha() or word.endswith(("ss", "us", "is")):
        return False

    return singularize(word) != word


def singularize(word):
    """Convierte plurales ingleses comunes a singular."""
    word = word.lower()

    if word.endswith("ies"):
        return word[:-3] + "y"

    if word.endswith(("sses", "shes", "ches", "xes", "zes")):
        return word[:-2]

    if word.endswith("s") and not word.endswith("ss"):
        return word[:-1]

    return word


def _split_words(value):
    """Separa palabras en snake_case, camelCase y rutas."""
    value = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", value)
    return [
        word.lower()
        for word in re.findall(r"[a-zA-Z0-9]+", value)
        if word
    ]


def _param_resource_name(param):
    """Extrae el nombre del recurso de event_id, eventId, venue_id, etc."""
    name = param.lower()

    name = re.sub(r"(_id|id)$", "", name)

    return singularize(name) if name else None


def _resource_tokens(resource):
    """Obtiene los nombres posibles de un recurso creador.

    Ejemplo:
        /api/events/addevent -> {'event', 'events'}
        /api/venue/createvenue -> {'venue'}
    """
    tokens = set()

    for segment in resource.strip("/").split("/"):
        words = _split_words(segment)

        if not words:
            continue

        tokens.update(words)
        tokens.update(singularize(word) for word in words)

        # addevent -> event
        # createvenue -> venue
        # getaccount -> account
        for word in words:
            for prefix in OPERATION_PREFIXES:
                if word.startswith(prefix) and len(word) > len(prefix):
                    remainder = word[len(prefix):]
                    tokens.add(remainder)
                    tokens.add(singularize(remainder))
                    break

    return {
        token
        for token in tokens
        if token not in {"api", "v1", "v2", "v3"}
    }


def _creator_tokens(resource):
    """Los nombres de lo que crea un POST.

    Un creador niado (/api/owners/{ownerId}/pets) solo crea su último trozo:
    pets, no owners. Los demás mantienen todos sus trozos.
    """
    if PATH_PARAM.search(resource):
        return _resource_tokens(resource.rstrip("/").split("/")[-1])

    return _resource_tokens(resource)


def _shared_prefix(endpoint, resource):
    """Cuántos trozos iniciales (sin los {parámetros}) comparten la petición y el creador."""
    def parts(route):
        return [part for part in route.strip("/").split("/") if part and not PATH_PARAM.fullmatch(part)]

    count = 0
    for mine, theirs in zip(parts(endpoint), parts(resource)):
        if mine != theirs:
            break
        count += 1

    return count


def _is_parent_param(endpoint, param, resource):
    """¿El {param} de la petición es el padre que lleva en su ruta el creador niado `resource`?

    Lo es si la ruta del creador empieza igual que la petición hasta {param} incluido
    (los mismos trozos, y un {parámetro} donde la petición tiene {param}) y sigue después.
    """
    mine = [part for part in endpoint.strip("/").split("/") if part]
    theirs = [part for part in resource.strip("/").split("/") if part]
    target = "{" + param + "}"

    if target not in mine:
        return False

    end = mine.index(target) + 1

    if len(theirs) <= end:
        return False

    for a, b in zip(mine[:end], theirs[:end]):
        if PATH_PARAM.fullmatch(a) and PATH_PARAM.fullmatch(b):
            continue
        if a.lower() != b.lower():
            return False

    return True


def _closest_by_prefix(endpoint, resources):
    """De varios creadores empatados, los que comparten más trozos iniciales con la petición."""
    if len(resources) < 2:
        return resources

    longest = max(_shared_prefix(endpoint, resource) for resource in resources)

    return [resource for resource in resources if _shared_prefix(endpoint, resource) == longest]


def _route_tokens(endpoint):
    """Extrae los posibles nombres de recurso de una ruta."""
    endpoint = PATH_PARAM.sub("", endpoint)

    tokens = set()

    for segment in endpoint.strip("/").split("/"):
        tokens.update(_resource_tokens(segment))

    return tokens


def resource_of_param(endpoint, param, resources=None):
    """Identifica el recurso al que pertenece un parámetro de ruta.

    Primero intenta identificarlo por el nombre del parámetro.
    Si no es posible (por ejemplo, {id}), compara los nombres presentes
    en la ruta con los recursos que crean los POST.

    Sin resources mantiene el comportamiento REST anterior.
    """

    if not resources:
        before = endpoint.split("{" + param + "}")[0]
        return before.rstrip("/")

    # Un creador niado no es nunca el origen del {id} de su propio padre:
    # en /api/owners/{id}/pets/..., el {id} es del dueño, no de la mascota.
    resources = [
        resource for resource in resources
        if not _is_parent_param(endpoint, param, resource)
    ]

    # Si no queda ningún creador, lo mismo que sin creadores: la ruta REST
    if not resources:
        return endpoint.split("{" + param + "}")[0].rstrip("/")

    # 1. Intentar identificar el recurso mediante el nombre del parámetro.
    param_name = _param_resource_name(param)

    if param_name:
        matches = [
            resource
            for resource in resources
            if param_name in _creator_tokens(resource)
        ]

        # Si varios encajan, gana el que lleva el nombre en su último trozo
        if len(matches) > 1:
            matches = [
                resource for resource in matches
                if param_name in _resource_tokens(resource.rstrip("/").split("/")[-1])
            ]

        # Y si aún empatan, el que comparte más trozos iniciales con la petición
        matches = _closest_by_prefix(endpoint, matches)

        if len(matches) == 1:
            return matches[0]

        # {ownerId}, {petId}...: el nombre dice de qué recurso es. Si nadie crea ese recurso, no se
        # adivina por el resto de la ruta (en /owners/{ownerId}/pets/{petId}/visits se acababa
        # usando el id de una visita para el dueño y para la mascota). Se saltará la petición.
        if re.search(r"(_id|id)$", param.lower()):
            return None

    # 2. Si el parámetro es genérico, comparar los nombres de las rutas.
    route_tokens = _route_tokens(endpoint)

    # Damos más importancia al último segmento de la ruta.
    route_without_param = PATH_PARAM.sub("", endpoint).rstrip("/")
    last_segment = route_without_param.split("/")[-1]
    last_tokens = _resource_tokens(last_segment)

    candidates = []

    for resource in resources:
        resource_tokens = _creator_tokens(resource)
        common = route_tokens & resource_tokens

        if not common:
            continue

        terminal_matches = last_tokens & resource_tokens

        # Primero gana el mayor número de coincidencias.
        # Después, la coincidencia con el último segmento.
        score = (len(common), len(terminal_matches))

        candidates.append((score, resource))

    if not candidates:
        return None

    best_score = max(score for score, _ in candidates)
    best_matches = [
        resource
        for score, resource in candidates
        if score == best_score
    ]

    # Desempate: gana el creador que comparte más trozos iniciales con la petición
    # (/api/employees/{id} es de POST /api/employees; /employees/{id}, de POST /employees).
    best_matches = _closest_by_prefix(endpoint, best_matches)

    # No adivinamos si siguen empatados.
    if len(best_matches) != 1:
        return None

    return best_matches[0]


def deleted_resource(state, resources=None):
    """Identifica el recurso y el parámetro de una operación DELETE."""
    method, endpoint = state.split(" ", 1)

    if method != "DELETE":
        return None

    match = re.search(r"/\{([^{}]+)\}$", endpoint)

    if not match:
        return None

    param = match.group(1)

    resource = resource_of_param(endpoint, param, resources)

    if resource is None:
        return None

    return {
        "resource": resource,
        "param": param,
    }


def resource_of_field(field, resources):
    """Identifica el recurso asociado a un campo id del body."""
    base = re.sub(r"(_id|Id|ID)$", "", field).lower()

    if not base:
        return None

    for resource in sorted(resources):
        segment = resource.rstrip("/").split("/")[-1].lower()
        singular = singularize(segment)

        if base.endswith(singular):
            return resource

    return None


def _object_values(spec):
    """Los valores de un campo del body si todos son objetos JSON; si no, una lista vacía."""
    if not isinstance(spec, dict) or spec.get("type") != "choice":
        return []

    values = [pair[0] for pair in spec.get("values") or []]

    if not values or not all(isinstance(value, dict) for value in values):
        return []

    return values


def _nested_id_key(objects):
    """La clave del id dentro del objeto: "id" si está, si no la única «…Id»; None si no hay ninguna o hay varias."""
    keys = {key for value in objects for key in value}

    if "id" in keys:
        return "id"

    id_keys = sorted(key for key in keys if ID_FIELD.search(key))

    return id_keys[0] if len(id_keys) == 1 else None


def _nested_resources(field, resources):
    """Los recursos cuyo nombre es exactamente el del campo ("pet" → .../pets), ordenados.

    Más estricto que resource_of_field (que acepta el final del nombre): "carpet" no es una mascota.
    """
    name = singularize(re.sub(r"[^a-z0-9]", "", field.lower()))

    matches = [
        resource for resource in sorted(resources)
        if singularize(re.sub(r"[^a-z0-9]", "", resource.rstrip("/").split("/")[-1].lower())) == name
    ]

    return matches


def parent_child_map(creates, path_resources, body_resources, nested_body_resources):
    """#5 (T-B5): qué recursos son padres de cuáles, según lo que lleva el POST que crea al hijo.

    Un recurso es padre del que crea un POST si ese POST lleva su id: en un {parámetro} de la ruta
    (POST /api/attendees/addattendee/{eventId} → el attendee es hijo del event), en un campo «…Id» del
    body (body_resources) o en una referencia niada ("owner": {"id": 7}, nested_body_resources).

    Devuelve {padre: {POST que crea al hijo: de dónde sale el id del padre}}, con
        {"param": p}             el {p} de la ruta del POST,
        {"field": f}             el campo f del body,
        {"field": f, "key": k}   el campo k dentro del objeto f del body.
    El hijo es creates[POST]. Un recurso no es padre de sí mismo. Si el POST lleva el id del mismo padre
    por varios sitios, vale el primero: ruta, después campo, después referencia niada.
    """
    children = {}

    for state, child in creates.items():
        links = [(parent, {"param": param}) for param, parent in path_resources.get(state, {}).items()]
        links += [(parent, {"field": field}) for field, parent in body_resources.get(state, {}).items()]
        links += [
            (parent, {"field": field, "key": ref["key"]})
            for field, ref in nested_body_resources.get(state, {}).items()
            for parent in ref["resources"]
        ]

        for parent, link in links:
            if parent != child:
                children.setdefault(parent, {}).setdefault(state, link)

    return children


def build_correlation(model, bodies):
    """Calcula las relaciones entre recursos creados y sus identificadores.

    Returns:
        creates:
            POST que crean recursos.

        path_resources:
            Parámetros de ruta que pueden reutilizar IDs creados.

        body_resources:
            Campos ID de los cuerpos que pueden reutilizar IDs creados.

        nested_body_resources:
            Campos objeto del body que son una referencia a un recurso creado
            ("pet": {"id": 1}): {estado: {campo: {"key": "id", "resources": [recursos]}}}.
            Varios recursos si varios POST crean lo mismo (/api/pets y /api/owners/{ownerId}/pets):
            el id es el del primero que tenga la sesión.

        deletes:
            Operaciones DELETE y sus recursos asociados.

        children:
            El mapa padre→hijo (parent_child_map): un DELETE no borra un padre mientras
            la sesión tenga hijos suyos sin borrar.
    """

    # 1. Identificar las peticiones que crean recursos.
    creates = {}

    for state in model["states"]:
        resource = created_resource(state)

        if resource:
            creates[state] = resource

    resources = set(creates.values())

    # 2. Identificar los parámetros de ruta correlacionables.
    path_resources = {}

    for state in model["states"]:
        endpoint = state.split(" ", 1)[1]

        for param in PATH_PARAM.findall(endpoint):
            resource = resource_of_param(endpoint, param, resources)

            if resource:
                path_resources.setdefault(state, {})[param] = resource

    # 3. Correlacionar campos ID de los cuerpos.
    body_resources = {}

    for state, fields in bodies.items():
        used = set()

        for name in fields:
            if not ID_FIELD.search(name):
                continue

            resource = resource_of_field(name, resources)

            if resource and resource not in used:
                used.add(resource)
                body_resources.setdefault(state, {})[name] = resource

    # 3b. Referencias niadas: un campo objeto cuyo nombre es un recurso creado ("pet": {"id": 1}).
    #     Los campos «…Id» del primer nivel siguen arriba, como antes.
    nested_body_resources = {}

    for state, fields in bodies.items():
        own = creates.get(state)

        for name, spec in fields.items():
            if ID_FIELD.search(name):
                continue

            objects = _object_values(spec)
            key = _nested_id_key(objects)

            # Solo un objeto que lleva su id es una referencia ("address": {"street": …} no lo es)
            if not key:
                continue

            # Un POST no se referencia a sí mismo: el recurso que crea aún no tiene id
            linked = [resource for resource in _nested_resources(name, resources) if resource != own]

            if linked:
                nested_body_resources.setdefault(state, {})[name] = {
                    "key": key,
                    "resources": linked,
                }

    # 4. Identificar operaciones DELETE.
    deletes = {}

    for state in model["states"]:
        resource = deleted_resource(state, resources)

        if resource:
            deletes[state] = resource

    return {
        "creates": creates,
        "path_resources": path_resources,
        "body_resources": body_resources,
        "nested_body_resources": nested_body_resources,
        "deletes": deletes,
        "children": parent_child_map(creates, path_resources, body_resources, nested_body_resources),
    }


CREATE_VERBS = ("create", "add", "new", "register", "save", "insert")


def strip_own_ids(bodies, correlation):
    """Quita de los POST que crean algo el campo con su propio id ('id', 'event_id'...): lo pone la app.

    Si se manda, la app cree que se actualiza algo que no existe (ObjectOptimisticLockingFailure).
    Los ids de OTROS recursos (petId en POST /api/visits) se quedan.
    """
    cleaned = {}
    for state, fields in bodies.items():
        resource = correlation["creates"].get(state)
        if not resource:
            cleaned[state] = fields
            continue
        segment = [part for part in resource.split("/") if part and not PATH_PARAM.fullmatch(part)][-1]
        own = singularize(re.sub(r"[^a-z0-9]", "", segment.lower()))
        starts_with_verb = any(own.startswith(verb) and len(own) > len(verb) for verb in CREATE_VERBS)
        cleaned[state] = {
            name: spec for name, spec in fields.items()
            if not (ID_FIELD.search(name) and _is_own_id(name, own, starts_with_verb))
        }
    return cleaned


def _is_own_id(name, own, starts_with_verb):
    if name.lower() == "id":
        return True
    base = singularize(re.sub(r"[^a-z0-9]", "", re.sub(r"(_id|Id|ID)$", "", name).lower()))
    return base == own or (starts_with_verb and own.endswith(base))


def unlinked_params(model, correlation, path_params):
    """Las peticiones con algún {parámetro} que no sale de un POST que lo cree ni de los logs.

    Durante la prueba se salta solo esa petición (no hay id que poner) y la visita sigue
    con otra: estas peticiones no se estarían probando.
    """
    missing = []
    for state in model["states"]:
        endpoint = state.split(" ", 1)[1]
        linked = correlation["path_resources"].get(state, {})
        learned = path_params.get(state, {})
        if any(param not in linked and not learned.get(param) for param in PATH_PARAM.findall(endpoint)):
            missing.append(state)
    return missing
