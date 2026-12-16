// STORM-AI (AI layer, realistic bodies; by default with --logs, turned off with --no-realistic-bodies or --sin-ia): fixes the body of the current request right before sending it.
// It goes as a JSR223 PreProcessor, first child of the While: it runs before each request, when the PostProcessor
// «Pick next request (Markov)» (or «Pick first request») has already set stormState and stormBody.
// Rules learned from the log and the .jar (traffic_model/body_rules.py), per request:
//   numbers    re-draws each number with the quantiles of the requests that went well (2xx)
//   different  if two fields match, re-draws the one the correlation has not fixed
//   unique     puts a unique token (run-counter) inside the learned shape
// If something fails, stormBody stays untouched (it is only written at the end) and an error line goes to jmeter.log.
import groovy.json.JsonOutput
import groovy.json.JsonSlurper
import java.math.RoundingMode
import java.util.concurrent.ThreadLocalRandom
import java.util.concurrent.atomic.AtomicLong

def state = null
try {
    // The rules are read once per thread
    def rules = vars.getObject("stormBodyRules")
    if (rules == null) {
        rules = new JsonSlurper().parseText('''__BODY_RULES_JSON__''')
        vars.putObject("stormBodyRules", rules)
    }

    state = vars.get("stormState")
    def text = vars.get("stormBody")
    def rule = rules[state]
    if (!rule || !text) {
        return
    }

    // A body that is not a JSON object is not touched (and it is not an error)
    def body
    try {
        body = new JsonSlurper().parseText(text)
    } catch (Exception ignored) {
        return
    }
    if (!(body instanceof Map)) {
        return
    }

    def random = ThreadLocalRandom.current()
    def model = vars.getObject("stormModel")

    // Fields the correlation has fixed: the same condition with which markov_common.groovy sets them
    // (the field is in the body, the session has an id of that resource and that id is not among the deleted ones)
    def ids = vars.getObject("stormIds")
    def deleted = props.get("stormDeletedIds")
    def fixed = [] as Set
    def links = model?.correlation?.body_resources?.get(state)
    if (links && ids != null) {
        links.each { field, resource ->
            def id = ids[resource]
            def removed = deleted?.get(resource) ?: []
            if (body.containsKey(field) && id != null && !removed.contains(String.valueOf(id))) {
                fixed << field
            }
        }
    }
    // And the nested references ("pet": {"id": …}): markov_common.groovy always sets them (the session's id or
    // an available one); if it has none, the request is skipped and does not get here. So all of them are fixed.
    def nestedLinks = model?.correlation?.nested_body_resources?.get(state)
    if (nestedLinks) {
        nestedLinks.each { field, link ->
            fixed << field
        }
    }

    // 1. Numbers: inverse CDF with the quantiles (linear interpolation between two consecutive quantiles)
    (rule.numbers ?: [:]).each { name, spec ->
        if (!body.containsKey(name) || fixed.contains(name)) {
            return
        }
        List q = spec.q
        double u = random.nextDouble() * (q.size() - 1)
        int i = (int) Math.floor(u)
        double low = q[i] as double
        double high = q[Math.min(i + 1, q.size() - 1)] as double
        double x = low + (u - i) * (high - low)
        int decimals = spec.decimals as int
        body[name] = decimals == 0 ? Math.round(x) : new BigDecimal(x).setScale(decimals, RoundingMode.HALF_UP)
    }

    // 2. "Different": if they match, the field the correlation has not fixed is re-drawn,
    //    among the model values that are not the other field's (with their weights normalised)
    (rule.different ?: []).each { pair ->
        def a = pair[0]
        def b = pair[1]
        if (!body.containsKey(a) || !body.containsKey(b) || String.valueOf(body[a]) != String.valueOf(body[b])) {
            return
        }
        if (fixed.contains(a) && fixed.contains(b)) {
            return
        }
        def target = fixed.contains(b) ? a : b
        def other = String.valueOf(body[target == a ? b : a])
        def options = (model?.bodies?.get(state)?.get(target)?.values ?: []).findAll { String.valueOf(it[0]) != other }
        if (!options) {
            return
        }
        double total = options.sum { it[1] as double }
        double r = random.nextDouble() * total
        double acc = 0
        def chosen = options[-1][0]
        for (option in options) {
            acc += option[1] as double
            if (r < acc) {
                chosen = option[0]
                break
            }
        }
        body[target] = chosen
    }

    // 3. "Unique": prefix + token + suffix. The counter is JVM-wide (all threads) and the token
    //    carries the start time in base 36, so it is not repeated between runs either (except in the
    //    "counter only" mode, where the time does not fit: there each run starts again at 1).
    //    With a maximum length: if token + suffix do not fit, the value is just the base-36 counter + suffix,
    //    without a prefix (a prefix trimmed according to the counter length would repeat values: "sto" + "1"
    //    and "st" + "o1"); if they fit, the prefix is shortened as far as needed. With a minimum length: it is padded
    //    with "x" after the prefix; in "counter only" mode the padding ends in "-", because "x" is also
    //    a base-36 digit ("xxx" + "1" and "xx" + "x1" would give the same).
    (rule.unique ?: [:]).each { name, form ->
        if (!body.containsKey(name) || fixed.contains(name)) {
            return
        }
        props.putIfAbsent("stormBodyCounter", new AtomicLong())
        props.putIfAbsent("stormBodyRun", Long.toString(System.currentTimeMillis(), 36))
        long count = props.get("stormBodyCounter").incrementAndGet()
        String token = props.get("stormBodyRun") + "-" + count
        String prefix = form.prefix ?: ""
        String suffix = form.suffix ?: ""
        boolean onlyCounter = false
        if (form.max != null) {
            int max = form.max as int
            if (token.length() + suffix.length() > max) {
                token = Long.toString(count, 36)
                prefix = ""
                onlyCounter = true
            }
            int room = max - token.length() - suffix.length()
            prefix = prefix.substring(0, Math.max(0, Math.min(prefix.length(), room)))
        }
        if (form.min != null) {
            int missing = (form.min as int) - (prefix + token + suffix).length()
            if (missing > 0) {
                prefix = prefix + (onlyCounter ? "x" * (missing - 1) + "-" : "x" * missing)
            }
        }
        String value = prefix + token + suffix
        if (form.max != null && value.length() > (form.max as int)) {
            // Not even the counter alone and the suffix fit: it is cut at the end (the token, at the start, stays)
            value = value.substring(0, form.max as int)
        }
        body[name] = value
    }

    vars.put("stormBody", JsonOutput.toJson(body))
} catch (Exception e) {
    log.error("STORM-IA bodies: " + state + ": " + e, e)
}
