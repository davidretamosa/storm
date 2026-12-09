// Modelo generado por STORM (2-processing). Variables del hilo:
//   stormState   petición actual ("GET /api/accounts/{id}") o "END"
//   stormIndex   posición de stormState en model.states
//   stormSteps   peticiones hechas en la sesión
//   stormThinkMs pausa antes de la siguiente petición
//   stormBody    cuerpo JSON de la petición actual
//   <param>      valor de cada parámetro de la ruta
//   stormIds     ids que la app ha devuelto en esta sesión

import groovy.json.JsonOutput
import groovy.json.JsonSlurper
import java.math.RoundingMode
import java.util.concurrent.ThreadLocalRandom

def model = vars.getObject("stormModel")
if (model == null) {
    model = new JsonSlurper().parseText('''__MODEL_JSON__''')
    vars.putObject("stormModel", model)
}

// Elige una clave según su probabilidad
def pick = { Map distribution ->
    double r = ThreadLocalRandom.current().nextDouble()
    double acc = 0
    def chosen = null
    for (entry in distribution) {
        chosen = entry.key
        acc += entry.value
        if (r < acc) {
            break
        }
    }
    return chosen
}

// Elige un valor de [[valor, probabilidad], ...]
def pickValue = { List weighted ->
    double r = ThreadLocalRandom.current().nextDouble()
    double acc = 0
    def chosen = null
    for (pair in weighted) {
        chosen = pair[0]
        acc += pair[1]
        if (r < acc) {
            break
        }
    }
    return chosen
}

// Cuerpo JSON a partir del modelo de cada campo
def buildBody = { Map fields ->
    def body = [:]
    for (field in fields) {
        def spec = field.value
        if (ThreadLocalRandom.current().nextDouble() >= (spec.presence as double)) {
            continue
        }
        if (spec.type == "number") {
            double min = spec.min as double
            double max = spec.max as double
            double x = min + ThreadLocalRandom.current().nextDouble() * (max - min)
            int decimals = spec.decimals as int
            body[field.key] = decimals == 0 ? Math.round(x) : new BigDecimal(x).setScale(decimals, RoundingMode.HALF_UP)
        } else {
            body[field.key] = pickValue(spec.values)
        }
    }
    return body
}

// Correlación entre peticiones y recursos
def correlation = model.correlation ?: [:]

// Registro compartido de recursos eliminados durante la prueba
def deletedIds = props.get("stormDeletedIds")

if (deletedIds == null) {
    synchronized (props) {
        deletedIds = props.get("stormDeletedIds")

        if (deletedIds == null) {
            deletedIds = new java.util.concurrent.ConcurrentHashMap()
            props.put("stormDeletedIds", deletedIds)
        }
    }
}
// Registro compartido de recursos disponibles durante la prueba
def availableIds = props.get("stormAvailableIds")

if (availableIds == null) {
    synchronized (props) {
        availableIds = props.get("stormAvailableIds")

        if (availableIds == null) {
            availableIds = new java.util.concurrent.ConcurrentHashMap()
            props.put("stormAvailableIds", availableIds)
        }
    }
}

// #5: ids que ha creado ESTA sesión, por recurso y en orden (stormCreatedIds, se vacía en session_start):
// [recurso: [[id: "7", parents: [recursoPadre: "3"]], ...]]. stormIds sigue siendo el último de cada recurso.
// ¿La sesión tiene algún hijo sin borrar del padre `parent` con id `parentId`? (mapa correlation.children)
def hasLiveChildren = { String parent, String parentId ->
    def created = vars.getObject("stormCreatedIds") ?: [:]
    def children = (correlation.children?.get(parent) ?: [:]).keySet().collect { correlation.creates?.get(it) }.unique()
    for (child in children) {
        def removed = deletedIds[child] ?: []
        if ((created[child] ?: []).any { it.parents?.get(parent) == parentId && !removed.contains(it.id) }) {
            return true
        }
    }
    return false
}

// #5: id que borra un DELETE: solo uno que haya creado la sesión, no borrado y sin hijos de la sesión
// sin borrar (los hijos antes que los padres). El más reciente. null si no hay ninguno: se salta la petición.
// Devuelve la entrada de la lista ([id: …, parents: …]).
def pickDeletable = { Map deletion ->
    def created = vars.getObject("stormCreatedIds") ?: [:]
    def removed = deletedIds[deletion.resource] ?: []
    def own = (created[deletion.resource] ?: []).findAll {
        !removed.contains(it.id) && !hasLiveChildren(deletion.resource, it.id)
    }
    return own ? own[-1] : null
}

// #5 (T-B7b, addendas 1 y 2): de dónde sale el id de cada padre en un POST que crea un hijo
// (correlation.children): [[resource: padre, link: [param: p] | [field: f] | [field: f, key: k]], ...]. Vacía si
// el estado no crea un hijo. El id de un padre nunca sale de otro hilo: así los hijos de un padre de la sesión
// son siempre de la sesión, y el DELETE del padre (#5, los hijos antes que los padres) no se encuentra hijos de
// otro hilo. Un {param} padre puede salir de los logs (pickPathParams); una referencia niada padre, solo de la
// sesión (pickNested: su valor del body no distingue un id de los logs del id fijo de payloads.py).
def parentLinks = { String state ->
    (correlation.children ?: [:]).findAll { it.value[state] != null }.collect { [resource: it.key, link: it.value[state]] }
}

// Referencias niadas del body ("pet": {"id": 1}): el id que va dentro de cada objeto, por campo
// ([campo: [key: "id", id: …]]), o null si alguna no tiene id (entonces la petición no se puede hacer).
// Mismo orden que los {param} de la ruta, sin los ids aprendidos de los logs (el id fijo de payloads.py
// no existe en la app):
//   1. el id de la sesión, del primero de sus recursos que la sesión tenga y no esté eliminado;
//   2. si no hay, un id disponible global (stormAvailableIds: creado por otro hilo y no eliminado),
//      al azar entre todos sus recursos;
//   3. si tampoco hay, null: se salta la petición (no la sesión), como un {param} sin id.
// Si la referencia es el padre del hijo que crea la petición (parentLinks), solo vale el paso 1.
// No cambia ninguna variable del hilo.
def pickNested = { String state ->
    def chosen = [:]
    if (!model.bodies?.get(state)) {
        return chosen
    }
    def ids = vars.getObject("stormIds") ?: [:]
    def parentFields = parentLinks(state).findAll { it.link.key != null }.collect { it.link.field } as Set
    for (link in (correlation.nested_body_resources?.get(state) ?: [:])) {
        def resources = link.value.resources
        def own = resources.find { candidate ->
            def candidateId = ids[candidate]
            def removed = deletedIds[candidate] ?: []
            candidateId != null && !removed.contains(String.valueOf(candidateId))
        }
        def value = own != null ? ids[own] : null
        if (value == null && parentFields.contains(link.key)) {
            return null
        }
        if (value == null) {
            def available = []
            for (candidate in resources) {
                def removed = deletedIds[candidate] ?: []
                available.addAll((availableIds[candidate] ?: []).findAll { !removed.contains(String.valueOf(it)) })
            }
            available = available.unique()
            if (!available) {
                return null
            }
            value = available[ThreadLocalRandom.current().nextInt(available.size())]
            // stormAvailableIds guarda los ids como texto: un número vuelve a ir como número en el JSON
            if (value instanceof String && value ==~ /-?\d{1,18}/) {
                value = Long.parseLong(value)
            }
        }
        chosen[link.key] = [key: link.value.key, id: value]
    }
    return chosen
}

// #5 (T-B8): registro compartido del padre de cada hijo creado durante la prueba, en todos los hilos:
// [recursoHijo: [idHijo: [recursoPadre: idPadre]]] (ids como texto). Lo llena rememberCreatedId.
def parentOf = props.get("stormParentOf")

if (parentOf == null) {
    synchronized (props) {
        parentOf = props.get("stormParentOf")

        if (parentOf == null) {
            parentOf = new java.util.concurrent.ConcurrentHashMap()
            props.put("stormParentOf", parentOf)
        }
    }
}

// #5 (T-B8): ¿el recurso `child` es hijo de `parent`? (correlation.children: algún POST que crea `child` lleva
// el id de `parent`)
def isChildOf = { String child, String parent ->
    (correlation.children?.get(parent) ?: [:]).keySet().any { correlation.creates?.get(it) == child }
}

// Valor de cada parámetro de la ruta de una petición, o null si alguno no tiene identificador
// (entonces la petición no se puede hacer). No cambia ninguna variable del hilo.
def pickPathParams = { String state ->
    def ids = vars.getObject("stormIds") ?: [:]
    def chosen = [:]

    // #5: un DELETE solo borra lo que ha creado la sesión. Si no se sabe qué recurso borra (no está en
    // correlation.deletes) y lleva algún {parámetro}, no se puede saber si es de la sesión: se salta.
    def deletion = state.startsWith("DELETE ") ? correlation.deletes?.get(state) : null
    if (state.startsWith("DELETE ") && deletion == null && (state =~ /\{\w+\}/).find()) {
        return null
    }
    def deletable = null
    if (deletion != null) {
        deletable = pickDeletable(deletion)
        if (deletable == null) {
            return null
        }
    }

    // #5 (T-B7b): los {param} de un padre en el POST que crea al hijo, que solo toman el id de la sesión
    def parentParams = parentLinks(state).findAll { it.link.param != null }.collect { it.link.param } as Set

    // Selección de identificadores de recursos no eliminados
    def params = new LinkedHashMap(model.path_params[state] ?: [:])
    def links = correlation.path_resources?.get(state) ?: [:]

    // Inicializar todos los parámetros de la ruta,
    // incluso si la petición no aparece en los logs
    def matcher = state =~ /\{(\w+)\}/

    while (matcher.find()) {
        def name = matcher.group(1)

        if (!params.containsKey(name)) {
            params[name] = []
        }
    }

    // #5 (T-B8): rutas con padre e hijo (/owners/{ownerId}/pets/{petId}). routeParents[hijo] = [param del padre:
    // recurso del padre]. Primero se elige el hijo y después el padre es el que el hijo tiene apuntado
    // (stormParentOf): si no, el owner era el último de la sesión y el pet de otro, la app daba 404, el #4 daba
    // el pet por borrado y el DELETE del owner daba 500 (FK). Los hijos van antes que sus padres en el bucle.
    def routeParents = [:]
    for (c in links) {
        for (p in links) {
            if (c.key != p.key && params.containsKey(c.key) && params.containsKey(p.key) && isChildOf(c.value, p.value)) {
                if (routeParents[c.key] == null) {
                    routeParents[c.key] = [:]
                }
                routeParents[c.key][p.key] = p.value
            }
        }
    }
    def order = []
    def pending = new ArrayList(params.keySet())
    while (pending) {
        // listo: ningún hijo pendiente lo tiene como padre
        def ready = pending.find { name -> !pending.any { other -> routeParents[other]?.containsKey(name) } }
        if (ready == null) {
            ready = pending[0]   // un ciclo (no debería haberlo): el orden de la ruta
        }
        order << ready
        pending.remove(ready)
    }
    def ordered = new LinkedHashMap()
    for (name in order) {
        ordered[name] = params[name]
    }
    params = ordered

    // ¿Se puede usar `id` para el hijo `name`? No si un padre que tiene apuntado está eliminado, o no coincide con
    // el que ya se ha elegido para su {param} (por un hijo más profundo de la ruta).
    def acceptChild = { String name, def id ->
        def mine = routeParents[name]
        if (!mine) {
            return true
        }
        def recorded = parentOf[links[name]]?.get(String.valueOf(id))
        for (pp in mine) {
            def parentId = recorded?.get(pp.value)
            if (parentId == null) {
                continue
            }
            if ((deletedIds[pp.value] ?: []).contains(parentId)) {
                return false
            }
            if (chosen.containsKey(pp.key) && String.valueOf(chosen[pp.key]) != parentId) {
                return false
            }
        }
        return true
    }
    // Tras elegir el hijo, sus padres de la ruta que aún no tienen valor son los que tiene apuntados
    // y así hacia arriba: el pet que pone la visita pone después su owner (rutas de tres niveles)
    def fillParents
    fillParents = { String name ->
        if (!routeParents[name]) {
            return
        }
        def recorded = parentOf[links[name]]?.get(String.valueOf(chosen[name]))
        for (pp in routeParents[name]) {
            def parentId = recorded?.get(pp.value)
            if (parentId != null && !chosen.containsKey(pp.key)) {
                chosen[pp.key] = parentId
                fillParents(pp.key)
            }
        }
    }

    def logChildren = [] as Set   // los {param} hijos que han salido de los logs en un POST de nieto (C9)

    for (param in params) {
        // #5 (T-B8): ya elegido como padre de un hijo de la ruta
        if (chosen.containsKey(param.key)) {
            continue
        }

        // #5: el id que borra el DELETE sale solo de la lista de la sesión (nunca de los logs ni de otro hilo)
        if (deletion != null && param.key == deletion.param) {
            chosen[param.key] = deletable.id
            fillParents(param.key)
            continue
        }

        def resource = links[param.key]

        // #5 (addenda 1): en un DELETE, un {param} de un padre del hijo que se borra es el padre que el hijo
        // tiene apuntado (DELETE /owners/{ownerId}/pets/{petId} con el pet 12 del owner 7 → ownerId = 7)
        if (deletable != null && resource && deletable.parents?.get(resource) != null) {
            chosen[param.key] = deletable.parents[resource]
            continue
        }
        def removed = resource ? (deletedIds[resource] ?: []) : []

        // Identificadores aprendidos que no han sido eliminados
        def candidates = (param.value ?: []).findAll {
            !removed.contains(String.valueOf(it[0])) && acceptChild(param.key, it[0])
        }

        // #5 (T-B7b, addendas 1 y 2): el padre del hijo que crea este POST sale de la sesión o, si no tiene
        // ninguno sin eliminar, de los logs (datos que ya estaban en la app: ningún DELETE los borra, porque
        // un DELETE solo borra lo que ha creado la sesión). Nunca de otro hilo (stormAvailableIds): el DELETE
        // de ese padre se encontraría hijos que su sesión no conoce. Si no hay ninguno, la petición se salta.
        if (resource && parentParams.contains(param.key)) {
            // T-B8 (addenda 1, C9): si un hijo de la ruta ha salido de los logs, este padre también sale de los
            // logs (el owner de la sesión nunca tiene pets de los logs: 404 seguro); si no hay, se salta
            def ofLogChild = logChildren.any { routeParents[it]?.containsKey(param.key) }
            // Un id de los logs que coincide con un hijo creado durante la prueba (stormParentOf) no se usa: sería
            // el hijo vivo de otro hilo, su padre no es el de esta petición, y el 404 del #4 lo daría por borrado
            def fromLogs = candidates.findAll { !parentOf[resource]?.containsKey(String.valueOf(it[0])) }
            def own = ids[resource]
            if (!ofLogChild && own != null && !removed.contains(String.valueOf(own)) && acceptChild(param.key, own)) {
                chosen[param.key] = own
                fillParents(param.key)
            } else if (fromLogs) {
                // Un id de los logs: sus padres no se toman de stormParentOf (T-B7b), y también saldrán de los logs
                def total = fromLogs.sum { it[1] }
                chosen[param.key] = pickValue(fromLogs.collect { [it[0], it[1] / total] })
                logChildren << param.key
            } else {
                return null
            }
            continue
        }

        // Identificadores disponibles creados durante la prueba
        def available = resource ? (availableIds[resource] ?: []) : []

        def dynamicCandidates = available.findAll {
            !removed.contains(String.valueOf(it)) && acceptChild(param.key, it)
        }.toList()

        def createdId = resource ? ids[resource] : null
        def value = null

        // 1. Priorizar el identificador de la sesión
        if (createdId != null &&
            !removed.contains(String.valueOf(createdId)) &&
            acceptChild(param.key, createdId)) {

            value = createdId

        // 2. Utilizar identificadores aprendidos
        } else if (candidates) {

            def total = candidates.sum { it[1] }

            def normalized = candidates.collect {
                [it[0], it[1] / total]
            }

            value = pickValue(normalized)

        // 3. Utilizar recursos disponibles creados durante la prueba
        } else if (dynamicCandidates) {

            def index = ThreadLocalRandom.current()
                .nextInt(dynamicCandidates.size())

            value = dynamicCandidates[index]
        }

        // 4. No hay identificadores disponibles: la petición no se puede hacer
        if (value == null) {
            return null
        }
        chosen[param.key] = value
        fillParents(param.key)
    }
    return chosen
}

// ¿Se puede hacer la petición? Los parámetros de la ruta (pickPathParams), o null si a la ruta o a una
// referencia niada del body (pickNested) le falta un id. No cambia ninguna variable del hilo.
def pickParams = { String state ->
    return pickNested(state) == null ? null : pickPathParams(state)
}

// Cuántas peticiones seguidas se pueden saltar por falta de identificador antes de acabar la visita
def MAX_SKIPPED = 20

// Prepara la petición: índice, parámetros de ruta y cuerpo.
// Devuelve false, sin tocar el estado, si falta un identificador: solo se salta esta petición.
def goTo = { String state ->
    // Una sola llamada a pickNested: los ids que se comprueban son los que van al body
    def nestedIds = pickNested(state)
    def chosen = nestedIds == null ? null : pickPathParams(state)
    if (chosen == null) {
        log.warn("STORM: Petición omitida sin identificador (la visita sigue): " + state)
        return false
    }
    vars.put("stormSkipRequest", "false")
    vars.put("stormState", state)
    vars.put("stormIndex", String.valueOf(model.states.indexOf(state)))
    def ids = vars.getObject("stormIds") ?: [:]
    for (param in chosen) {
        vars.put(param.key, String.valueOf(param.value))
    }
    // Seleccionar los parámetros de consulta según su distribución
    def queries = model.query_params?.get(state) ?: []
    def query = queries ? pickValue(queries) : ""

    vars.put("stormQuery", query ? "?" + query : "")
    // Seleccionar las cabeceras HTTP según su distribución
    def headerDistribution = model.header_models?.get(state) ?: []

    def selectedHeaders = headerDistribution ?
        pickValue(headerDistribution) : [:]

    vars.putObject("stormHeaders", selectedHeaders ?: [:])
    def bodyModel = model.bodies[state]
    if (bodyModel) {
        def body = buildBody(bodyModel)

        // Reutilizar identificadores en el cuerpo JSON
        for (link in (correlation.body_resources?.get(state) ?: [:])) {
    def id = ids[link.value]
    def removed = deletedIds[link.value] ?: []

    // Reutilizar el identificador solo si no ha sido eliminado
    if (body.containsKey(link.key) &&
        id != null &&
        !removed.contains(String.valueOf(id))) {

        body[link.key] = id
    }
}

        // Referencias niadas ("pet": {"id": 1}): el id que ha elegido pickNested va dentro del objeto (el de la
        // sesión o uno disponible). Nunca se envía el id fijo de payloads.py: sin id, la petición se ha saltado.
        for (link in nestedIds) {
            // Copia: el objeto sale del modelo (pickValue) y no se puede cambiar el modelo compartido
            def current = body[link.key]
            def nested = current instanceof Map ? new LinkedHashMap(current) : [:]
            nested[link.value.key] = link.value.id
            body[link.key] = nested
        }

        vars.put("stormBody", JsonOutput.toJson(body))
    } else {
        vars.put("stormBody", "")
    }
    return true
}

// Acaba la visita si ya se han saltado MAX_SKIPPED peticiones seguidas (nunca un bucle infinito).
// stormSkipRequest = "true" dice que la visita ha acabado así.
def tooManySkipped = { int skipped ->
    if (skipped < MAX_SKIPPED) {
        return false
    }
    log.warn("STORM: " + MAX_SKIPPED + " peticiones seguidas sin identificador; se acaba la visita")
    vars.put("stormSkipRequest", "true")
    vars.put("stormState", "END")
    return true
}

// Registra el identificador de un recurso creado
def rememberCreatedId = { String state, def result ->
    def resource = correlation.creates?.get(state)

    if (!resource || !result.isSuccessful()) {
        return
    }

    try {
        def response = new JsonSlurper().parseText(
            result.getResponseDataAsString()
        )

        if (!(response instanceof Map)) {
            return
        }

        // Obtener el ID: primero probar "id" y después campos como
        // "event_id", "venue_id" o "category_id".
        def createdId = response.id

        if (createdId == null) {
            def idEntry = response.find { key, value ->
                key.toString().endsWith("_id") && value != null
            }

            createdId = idEntry?.value
        }

        if (createdId != null) {
            def ids = vars.getObject("stormIds") ?: [:]
            ids[resource] = createdId
            vars.putObject("stormIds", ids)

            // Registrar el recurso como disponible (más abajo, después de apuntar su padre)
            def id = String.valueOf(createdId)

            deletedIds[resource]?.remove(id)

            // #5: a la lista de la sesión, con el id de cada padre que lleva esta petición (correlation.children)
            def parents = [:]
            def sentBody = null
            for (entry in (correlation.children ?: [:])) {
                def link = entry.value[state]
                if (link == null) {
                    continue
                }
                def value = null
                if (link.param) {
                    value = vars.get(link.param)
                } else {
                    if (sentBody == null) {
                        def text = vars.get("stormBody")
                        try {
                            sentBody = text ? new JsonSlurper().parseText(text) : [:]
                        } catch (Exception ignored) {
                            sentBody = [:]   // body que no es JSON: sin padres del body
                        }
                    }
                    def field = sentBody instanceof Map ? sentBody[link.field] : null
                    if (link.key) {
                        value = field instanceof Map ? field[link.key] : null
                        // Una referencia niada puede ser de varios recursos: solo cuenta el de la sesión
                        if (value != null && String.valueOf(ids[entry.key]) != String.valueOf(value)) {
                            value = null
                        }
                    } else {
                        value = field
                    }
                }
                if (value != null) {
                    parents[entry.key] = String.valueOf(value)
                }
            }
            def created = vars.getObject("stormCreatedIds") ?: [:]
            if (created[resource] == null) {
                created[resource] = []
            }
            created[resource] << [id: id, parents: parents]
            vars.putObject("stormCreatedIds", created)
            // #5 (T-B8): y en el registro compartido, para los hijos de otros hilos
            if (parents) {
                parentOf.computeIfAbsent(resource) {
                    new java.util.concurrent.ConcurrentHashMap()
                }.put(id, parents)
            }
            // Disponible para los demás hilos solo después de apuntar su padre (T-B8: si no, otro hilo lo podía
            // coger sin padre apuntado y volver a la elección de antes)
            availableIds.computeIfAbsent(resource) {
                java.util.concurrent.ConcurrentHashMap.newKeySet()
            }.add(id)

            log.info("STORM: ID registrado para " + resource + ": " + id)
        }

    } catch (Exception e) {
        log.warn("STORM: No se pudo registrar el ID de " + state + ": " + e)
    }
}

// Registra el identificador de un recurso eliminado correctamente
def rememberDeletedId = { String state, def result ->
    def deletion = correlation.deletes?.get(state)

    if (!deletion || !result.isSuccessful()) {
        return
    }

    if (!(result.getResponseCode() in ["200", "204"])) {
        return
    }

    def resource = deletion.resource
    def id = vars.get(deletion.param)

    if (id != null) {
        // Retirar el recurso del registro de disponibles
        availableIds[resource]?.remove(id)
        // T-B8 (addenda 1): y su padre del registro de padres (si no, crece sin fin)
        parentOf[resource]?.remove(id)

        // Registrar el recurso como eliminado
        deletedIds.computeIfAbsent(resource) {
            java.util.concurrent.ConcurrentHashMap.newKeySet()
        }.add(id)
    }
}

// #4: un 404 en una petición con {param} dice que el recurso ya no existe (lo ha borrado otro hilo o la app).
// Solo cuenta el ÚLTIMO {param} de la ruta, el del recurso al que va la petición: en
// /owners/{ownerId}/pets/{petId} el 404 es de la mascota, no del dueño. Si ese parámetro está enlazado con
// un recurso (path_resources), su id pasa a eliminado y deja de estar disponible, igual que con un DELETE;
// si era el id de la sesión, también sale de stormIds.
def rememberNotFoundIds = { String state, def result ->
    if (result.getResponseCode() != "404") {
        return
    }

    def links = correlation.path_resources?.get(state) ?: [:]
    def matcher = state =~ /\{(\w+)\}/
    def param = null

    while (matcher.find()) {
        param = matcher.group(1)
    }
    if (param != null) {
        def resource = links[param]
        def id = vars.get(param)

        if (!resource || id == null) {
            return
        }

        availableIds[resource]?.remove(id)
        parentOf[resource]?.remove(id)

        deletedIds.computeIfAbsent(resource) {
            java.util.concurrent.ConcurrentHashMap.newKeySet()
        }.add(id)

        def ids = vars.getObject("stormIds")
        if (ids != null && ids[resource] != null && String.valueOf(ids[resource]) == id) {
            ids.remove(resource)
        }

        log.info("STORM: 404 en " + state + ": " + resource + " " + id + " se da por eliminado")
    }
}
