// STORM-AI (usual traffic, T-1.4): hourly curve of the log. Off unless launched with
// -Jcurva_horaria=1 (any other value, or none: off, and the plan makes the usual constant peak).
// On: the whole log is compressed into the test duration (duration) and, in each slot, only
// as many threads work as sessions the log had open, in proportion to the busiest slot (which
// has all the threads: the peak is still vusers). A thread whose turn it is not waits until the first
// slot where it has a turn, or ends if it has none left. A started session is not cut.
// Returns the wait in ms.
import java.util.concurrent.ThreadLocalRandom
import org.apache.jmeter.threads.JMeterContextService

if (props.getProperty("curva_horaria", "0").trim() != "1") {
    return 0L
}
double[] curve = [__CURVE_VALUES__] as double[]
def group = ctx.getThreadGroup()
long durationMs = group.getDuration() * 1000L
if (durationMs <= 0) {
    return 0L   // without a duration there is nothing to compress the log into
}
int threads = group.getNumThreads()
int me = ctx.getThreadNum()
double sliceMs = durationMs / (double) curve.length
long elapsed = System.currentTimeMillis() - JMeterContextService.getTestStartTime()

for (int j = Math.max(0, (int) (elapsed / sliceMs)); j < curve.length; j++) {
    double target = curve[j] * threads
    int whole = (int) Math.floor(target)
    boolean works = me < whole || (me == whole && ThreadLocalRandom.current().nextDouble() < target - whole)
    if (works) {
        return Math.max(0L, (long) (j * sliceMs) - elapsed)
    }
}
// It has no turn left: the thread ends here. Waiting until the end is no use: JMeter trims the wait at the end of the
// test and the thread would still start one last session (all of them at once).
ctx.getThread().stop()
return 0L
