
"""Correlation: each virtual user reuses the ids the app returns to it.

The correlation supports two API styles:

1. Classic REST:
   POST /api/accounts -> GET /api/accounts/{id}

2. APIs with verbs in the paths:
   POST /api/events/addevent -> GET /api/events/getevent/{event_id}

It also supports generic parameters such as {id}, comparing the resources
present in the create and read paths.
"""

import re

from traffic_model.payloads import ID_FIELD, PATH_PARAM


# Common verbs that appear inside API paths.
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
    """Identifies the POSTs that create resources.

    Examples:
        POST /api/accounts
            -> /api/accounts

        POST /api/attendees/addattendee/{eventId}
            -> /api/attendees/addattendee

        POST /api/accounts/{id}/deposit
            -> None

        POST /api/owners/{ownerId}/pets
            -> /api/owners/{ownerId}/pets   (collection under a parent: creates a pet)
    """
    method, endpoint = state.split(" ", 1)

    if method != "POST":
        return None

    # POSTs without parameters keep the previous behaviour.
    if not PATH_PARAM.search(endpoint):
        return endpoint

    # We remove the parameters to analyse the path segments.
    route = PATH_PARAM.sub("", endpoint).rstrip("/")
    segments = route.strip("/").split("/")

    if len(segments) < 2:
        return None

    action = segments[-1].lower()
    parent = segments[-2].lower()

    # We only accept verbs that indicate creation.
    creation_prefixes = ("create", "add", "register")

    for prefix in creation_prefixes:
        if action.startswith(prefix) and len(action) > len(prefix):
            action_resource = singularize(action[len(prefix):])
            parent_resource = singularize(parent)

            # The resource name must match the previous segment.
            if action_resource == parent_resource:
                return route

    return nested_collection(endpoint)


def nested_collection(endpoint):
    """POST to a collection under a parent: /x/{xId}/children creates a child.

    The last piece of the path has to be a plural name, not a {parameter}
    nor a singular action (/accounts/{id}/deposit, /employees/{id}/delete).
    The resource is the path as is, with its parameters: /api/owners/{ownerId}/pets.
    """
    last = endpoint.rstrip("/").split("/")[-1]

    if PATH_PARAM.fullmatch(last) or not _is_plural_noun(last):
        return None

    return endpoint.rstrip("/")


def _is_plural_noun(segment):
    """pets, visits, addresses: yes. deposit, delete, status, analysis: no."""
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
    """Splits words in snake_case, camelCase and paths."""
    value = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", value)
    return [
        word.lower()
        for word in re.findall(r"[a-zA-Z0-9]+", value)
        if word
    ]


def _param_resource_name(param):
    """Extracts the resource name from event_id, eventId, venue_id, etc."""
    name = param.lower()

    name = re.sub(r"(_id|id)$", "", name)

    return singularize(name) if name else None


def _resource_tokens(resource):
    """Gets the possible names of a creating resource.

    Example:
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
    """The names of what a POST creates.

    A nested creator (/api/owners/{ownerId}/pets) only creates its last piece:
    pets, not owners. The others keep all their pieces.
    """
    if PATH_PARAM.search(resource):
        return _resource_tokens(resource.rstrip("/").split("/")[-1])

    return _resource_tokens(resource)


def _shared_prefix(endpoint, resource):
    """How many leading pieces (without the {parameters}) the request and the creator share."""
    def parts(route):
        return [part for part in route.strip("/").split("/") if part and not PATH_PARAM.fullmatch(part)]

    count = 0
    for mine, theirs in zip(parts(endpoint), parts(resource)):
        if mine != theirs:
            break
        count += 1

    return count


def _is_parent_param(endpoint, param, resource):
    """Is the request's {param} the parent that the nested creator `resource` carries in its path?

    It is if the creator's path starts like the request up to {param} included
    (the same pieces, and a {parameter} where the request has {param}) and goes on after it.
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
    """Out of several tied creators, those that share the most leading pieces with the request."""
    if len(resources) < 2:
        return resources

    longest = max(_shared_prefix(endpoint, resource) for resource in resources)

    return [resource for resource in resources if _shared_prefix(endpoint, resource) == longest]


def _route_tokens(endpoint):
    """Extracts the possible resource names from a path."""
    endpoint = PATH_PARAM.sub("", endpoint)

    tokens = set()

    for segment in endpoint.strip("/").split("/"):
        tokens.update(_resource_tokens(segment))

    return tokens


def resource_of_param(endpoint, param, resources=None):
    """Identifies the resource a path parameter belongs to.

    First it tries to identify it by the parameter name.
    If that is not possible (for example, {id}), it compares the names present
    in the path with the resources the POSTs create.

    Without resources it keeps the previous REST behaviour.
    """

    if not resources:
        before = endpoint.split("{" + param + "}")[0]
        return before.rstrip("/")

    # A nested creator is never the source of the {id} of its own parent:
    # in /api/owners/{id}/pets/..., the {id} is the owner's, not the pet's.
    resources = [
        resource for resource in resources
        if not _is_parent_param(endpoint, param, resource)
    ]

    # If no creator is left, the same as without creators: the REST path
    if not resources:
        return endpoint.split("{" + param + "}")[0].rstrip("/")

    # 1. Try to identify the resource by the parameter name.
    param_name = _param_resource_name(param)

    if param_name:
        matches = [
            resource
            for resource in resources
            if param_name in _creator_tokens(resource)
        ]

        # If several fit, the one with the name in its last piece wins
        if len(matches) > 1:
            matches = [
                resource for resource in matches
                if param_name in _resource_tokens(resource.rstrip("/").split("/")[-1])
            ]

        # And if they are still tied, the one that shares the most leading pieces with the request
        matches = _closest_by_prefix(endpoint, matches)

        if len(matches) == 1:
            return matches[0]

        # {ownerId}, {petId}...: the name says which resource it is. If nobody creates that resource, it is not
        # guessed from the rest of the path (in /owners/{ownerId}/pets/{petId}/visits it ended up
        # using a visit's id for the owner and for the pet). The request will be skipped.
        if re.search(r"(_id|id)$", param.lower()):
            return None

    # 2. If the parameter is generic, compare the names of the paths.
    route_tokens = _route_tokens(endpoint)

    # We give more weight to the last segment of the path.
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

        # First the highest number of matches wins.
        # Then, the match with the last segment.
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

    # Tie-break: the creator that shares the most leading pieces with the request wins
    # (/api/employees/{id} belongs to POST /api/employees; /employees/{id}, to POST /employees).
    best_matches = _closest_by_prefix(endpoint, best_matches)

    # We do not guess if they are still tied.
    if len(best_matches) != 1:
        return None

    return best_matches[0]


def deleted_resource(state, resources=None):
    """Identifies the resource and the parameter of a DELETE operation."""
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
    """Identifies the resource associated with an id field of the body."""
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
    """The values of a body field if they are all JSON objects; otherwise, an empty list."""
    if not isinstance(spec, dict) or spec.get("type") != "choice":
        return []

    values = [pair[0] for pair in spec.get("values") or []]

    if not values or not all(isinstance(value, dict) for value in values):
        return []

    return values


def _nested_id_key(objects):
    """The key of the id inside the object: "id" if present, otherwise the only "…Id"; None if there is none or there are several."""
    keys = {key for value in objects for key in value}

    if "id" in keys:
        return "id"

    id_keys = sorted(key for key in keys if ID_FIELD.search(key))

    return id_keys[0] if len(id_keys) == 1 else None


def _nested_resources(field, resources):
    """The resources whose name is exactly the field's ("pet" → .../pets), sorted.

    Stricter than resource_of_field (which accepts the end of the name): "carpet" is not a pet.
    """
    name = singularize(re.sub(r"[^a-z0-9]", "", field.lower()))

    matches = [
        resource for resource in sorted(resources)
        if singularize(re.sub(r"[^a-z0-9]", "", resource.rstrip("/").split("/")[-1].lower())) == name
    ]

    return matches


def parent_child_map(creates, path_resources, body_resources, nested_body_resources):
    """#5 (T-B5): which resources are parents of which, according to what the POST that creates the child carries.

    A resource is the parent of the one a POST creates if that POST carries its id: in a path {parameter}
    (POST /api/attendees/addattendee/{eventId} → the attendee is a child of the event), in a "…Id" field of the
    body (body_resources) or in a nested reference ("owner": {"id": 7}, nested_body_resources).

    Returns {parent: {POST that creates the child: where the parent's id comes from}}, with
        {"param": p}             the {p} of the POST's path,
        {"field": f}             the field f of the body,
        {"field": f, "key": k}   the field k inside the object f of the body.
    The child is creates[POST]. A resource is not its own parent. If the POST carries the id of the same parent
    in several places, the first one counts: path, then field, then nested reference.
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
    """Computes the relationships between created resources and their ids.

    Returns:
        creates:
            POSTs that create resources.

        path_resources:
            Path parameters that can reuse created IDs.

        body_resources:
            ID fields of the bodies that can reuse created IDs.

        nested_body_resources:
            Object fields of the body that are a reference to a created resource
            ("pet": {"id": 1}): {state: {field: {"key": "id", "resources": [resources]}}}.
            Several resources if several POSTs create the same thing (/api/pets and /api/owners/{ownerId}/pets):
            the id is that of the first one the session has.

        deletes:
            DELETE operations and their associated resources.

        children:
            The parent→child map (parent_child_map): a DELETE does not delete a parent while
            the session has undeleted children of it.
    """

    # 1. Identify the requests that create resources.
    creates = {}

    for state in model["states"]:
        resource = created_resource(state)

        if resource:
            creates[state] = resource

    resources = set(creates.values())

    # 2. Identify the path parameters that can be correlated.
    path_resources = {}

    for state in model["states"]:
        endpoint = state.split(" ", 1)[1]

        for param in PATH_PARAM.findall(endpoint):
            resource = resource_of_param(endpoint, param, resources)

            if resource:
                path_resources.setdefault(state, {})[param] = resource

    # 3. Correlate ID fields of the bodies.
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

    # 3b. Nested references: an object field whose name is a created resource ("pet": {"id": 1}).
    #     The first-level "…Id" fields are still handled above, as before.
    nested_body_resources = {}

    for state, fields in bodies.items():
        own = creates.get(state)

        for name, spec in fields.items():
            if ID_FIELD.search(name):
                continue

            objects = _object_values(spec)
            key = _nested_id_key(objects)

            # Only an object that carries its id is a reference ("address": {"street": …} is not)
            if not key:
                continue

            # A POST does not reference itself: the resource it creates has no id yet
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
    """Removes from the POSTs that create something the field with their own id ('id', 'event_id'...): the app sets it.

    If it is sent, the app thinks something that does not exist is being updated (ObjectOptimisticLockingFailure).
    The ids of OTHER resources (petId in POST /api/visits) stay.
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
    """The requests with some {parameter} that comes neither from a POST that creates it nor from the logs.

    During the test only that request is skipped (there is no id to put) and the visit goes on
    with another one: these requests would not be tested.
    """
    missing = []
    for state in model["states"]:
        endpoint = state.split(" ", 1)[1]
        linked = correlation["path_resources"].get(state, {})
        learned = path_params.get(state, {})
        if any(param not in linked and not learned.get(param) for param in PATH_PARAM.findall(endpoint)):
            missing.append(state)
    return missing
