// After each request: picks the next one according to model.transitions and the pause until it
def current = vars.get("stormState")

rememberCreatedId(current, prev)
rememberDeletedId(current, prev)
rememberNotFoundIds(current, prev)

int steps = Integer.parseInt(vars.get("stormSteps")) + 1
vars.put("stormSteps", String.valueOf(steps))

// HTTP code of the previous request
def status = prev.getResponseCode()

// Look for transitions conditioned on the HTTP code
def conditioned = model.status_transitions
    ?.get(current)
    ?.get(status)

// If there is no specific information, use the original model
def distribution = conditioned ?: model.transitions[current] ?: [END: 1]

if (steps >= model.max_steps) {
    vars.put("stormState", "END")
    return
}

// If the picked request is missing an id, only that one is skipped and another is picked from the same state
// (at most MAX_SKIPPED in a row; after that the visit ends)
int skipped = 0
while (true) {
    def next = pick(distribution)

    if (next == "END") {
        vars.put("stormState", "END")
        return
    }

    if (pickParams(next) == null) {
        log.warn("STORM: Request skipped, it has no id (the visit goes on): " + next)
        skipped++
        if (tooManySkipped(skipped)) {
            return
        }
        continue
    }

    // Compute and apply the pause before preparing the request
    def pauses = model.think_time_ms[current]?.get(next)

    long pauseMs = pauses ?
        (pauses[ThreadLocalRandom.current().nextInt(pauses.size())] as long) : 0L

    // Scale the pause with the lab properties (default 1 = observed pause):
    // the first usuarios_rapidos threads use factor_rapido and the rest factor_pausa (0 = no pauses)
    double pauseFactor = Double.parseDouble(
        Integer.parseInt(props.getProperty("usuarios_rapidos", "0")) > ctx.getThreadNum()
            ? props.getProperty("factor_rapido", "1")
            : props.getProperty("factor_pausa", "1"))
    pauseMs = Math.round(pauseMs * pauseFactor)

    if (pauseMs > 0) {
        try {
            Thread.sleep(pauseMs)
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt()
            vars.put("stormState", "END")
            return
        }
    }

    // Select the ids after the pause (another thread may have deleted the id)
    if (goTo(next)) {
        return
    }
    skipped++
    if (tooManySkipped(skipped)) {
        return
    }
}
