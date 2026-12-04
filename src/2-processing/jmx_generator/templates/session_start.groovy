
// Nueva sesión: libreta de ids vacía, primera petición según model.start, sin pausa
vars.putObject("stormIds", [:])
// #5: y la lista de todo lo que crea la sesión (lo único que puede borrar un DELETE)
vars.putObject("stormCreatedIds", [:])

// Si la app pide iniciar sesión: con qué usuario (el POST lo hace el plan justo después)
if (model.session) {
    def login = [:]
    login[model.session.user_field] = pickValue(model.session.users)
    vars.put("stormLoginBody", JsonOutput.toJson(login))
}

// Primera petición que se pueda hacer: si a una le falta el id, se elige otra (como mucho MAX_SKIPPED)
vars.put("stormSkipRequest", "false")
int skipped = 0
while (!goTo(pick(model.start))) {
    skipped++
    if (tooManySkipped(skipped)) {
        break
    }
}
vars.put("stormSteps", "0")
vars.put("stormThinkMs", "0")
