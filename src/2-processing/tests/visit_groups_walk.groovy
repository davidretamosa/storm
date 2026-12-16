// Visit groups bench (T-2.4): runs the JSR223 scripts of a plan as JMeter does, without JMeter.
//   groovy visit_groups_walk.groovy <folder> <sessions> <code> [<seed>]
// The folder holds pick.groovy (Pick visit group), start.groovy (Pick first request) and
// next.groovy (Pick next request), taken from the plan. It compiles them with Groovy's javax.script engine
// (the JSR223 one: a literal that is too long fails just as in JMeter) and makes N sessions in a single thread that
// never clears the variables (same_user_on_next_iteration): group picker -> first request ->
// next request while the session goes on. All the answers have the same code and the body
// {"id": 7}. Randomness is deterministic (T-R, risk 5.2 of T-2.4): each ThreadLocalRandom.current() of the
// scripts is replaced by a java.util.Random with the seed (0 if none is given), the same one for all three; that way the
// same seed always gives the same visits. It writes one JSON line per session in <folder>/walks.jsonl:
//   {"group": group number, "steps": [[state, pause_ms, index], ...], "skipped": true if a request was skipped}
import groovy.json.JsonOutput
import javax.script.Compilable
import javax.script.ScriptEngineManager
import org.apache.jmeter.samplers.SampleResult
import org.apache.jmeter.threads.JMeterContextService
import org.apache.jmeter.threads.JMeterVariables

def dir = new File(args[0])
int sessions = args[1] as int
String code = args[2]
long seed = args.length > 3 ? (args[3] as long) : 0L
def random = new Random(seed)

def engine = new ScriptEngineManager().getEngineByName("groovy")
def compiled = [:]
["pick", "start", "next"].each { name ->
    def text = new File(dir, name + ".groovy").getText("UTF-8")
    // Each script picks at random (the group, the request, the pause): without ThreadLocalRandom it would not be the plan's
    if (!text.contains("ThreadLocalRandom.current()")) {
        throw new IllegalStateException(name + ".groovy does not use ThreadLocalRandom.current(): the bench no longer fixes randomness")
    }
    text = text.replace("ThreadLocalRandom.current()", "stormTestRandom")
    if (name == "next") {
        // Without sleeping: the pause is recorded in stormPauseMs
        text = text.replace("Thread.sleep(pauseMs)", 'vars.put("stormPauseMs", String.valueOf(pauseMs))')
    }
    compiled[name] = ((Compilable) engine).compile(text)
}

def vars = new JMeterVariables()
def props = new Properties()
def prev = new SampleResult()
prev.setSuccessful(true)
prev.setResponseCode(code)
prev.setResponseData('{"id": 7}', "UTF-8")
def log = org.slf4j.LoggerFactory.getLogger("visit-groups-walk")

def run = { name ->
    def bindings = engine.createBindings()
    bindings.put("vars", vars)
    bindings.put("props", props)
    bindings.put("ctx", JMeterContextService.getContext())   // as in JMeter (thread 0): next_request.groovy reads it
    bindings.put("prev", prev)
    bindings.put("log", log)
    bindings.put("stormTestRandom", random)
    compiled[name].eval(bindings)
}

new File(dir, "walks.jsonl").withWriter("UTF-8") { out ->
    sessions.times {
        run("pick")
        run("start")
        def steps = []
        long pause = 0
        while (vars.get("stormState") != "END" && vars.get("stormSkipRequest") != "true") {
            steps << [vars.get("stormState"), pause, vars.get("stormIndex") as int]
            // next_request.groovy only sleeps if the pause is > 0: without this, a step without a pause
            // would inherit the one of the previous step
            vars.put("stormPauseMs", "0")
            run("next")
            pause = vars.get("stormPauseMs") as long
        }
        out << JsonOutput.toJson([
            group: vars.get("stormGroup") as Integer,
            steps: steps,
            skipped: vars.get("stormSkipRequest") == "true",
        ]) << "\n"
    }
}
