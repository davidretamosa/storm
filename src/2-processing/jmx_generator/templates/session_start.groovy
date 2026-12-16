
// New session: empty notebook of ids, first request according to model.start, no pause
vars.putObject("stormIds", [:])
// #5: and the list of everything the session creates (the only thing a DELETE may delete)
vars.putObject("stormCreatedIds", [:])

// If the app requires logging in: with which user (the plan does the POST right after)
if (model.session) {
    def login = [:]
    login[model.session.user_field] = pickValue(model.session.users)
    vars.put("stormLoginBody", JsonOutput.toJson(login))
}

// First request that can be made: if one is missing its id, another is picked (at most MAX_SKIPPED)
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
