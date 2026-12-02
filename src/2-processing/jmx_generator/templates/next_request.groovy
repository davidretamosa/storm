// Tras cada petición: elige la siguiente según model.transitions y la pausa hasta ella
def current = vars.get("stormState")

rememberCreatedId(current, prev)
rememberDeletedId(current, prev)

int steps = Integer.parseInt(vars.get("stormSteps")) + 1
vars.put("stormSteps", String.valueOf(steps))

// Código HTTP de la petición anterior
def status = prev.getResponseCode()

// Buscar transiciones condicionadas al código HTTP
def conditioned = model.status_transitions
    ?.get(current)
    ?.get(status)

// Si no hay información específica, utilizar el modelo original
def distribution = conditioned ?: model.transitions[current] ?: [END: 1]

def next = pick(distribution)

if (steps >= model.max_steps) {
    next = "END"
}

if (next == "END") {
    vars.put("stormState", "END")
    return
}

// Calcular y aplicar la pausa antes de preparar la petición
def pauses = model.think_time_ms[current]?.get(next)

long pauseMs = pauses ?
    (pauses[ThreadLocalRandom.current().nextInt(pauses.size())] as long) : 0L

// Escalar la pausa con las propiedades del laboratorio (por defecto 1 = pausa observada):
// los primeros usuarios_rapidos hilos usan factor_rapido y el resto factor_pausa (0 = sin pausas)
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

// Seleccionar los identificadores después de la pausa
goTo(next)