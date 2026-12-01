
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Deque;
import java.util.List;

import org.apache.jmeter.samplers.SampleEvent;
import org.apache.jmeter.samplers.SampleListener;
import org.apache.jmeter.samplers.SampleResult;
import org.apache.jmeter.testelement.AbstractTestElement;
import org.apache.jmeter.engine.util.NoThreadClone;

/**
 * Sliding-window safety monitor.
 * Registered on the JMeter test plan.
 */
public class StormSafetyMonitor
        extends AbstractTestElement
        implements SampleListener, NoThreadClone {

    private static final long serialVersionUID = 1L;

    private static final long WINDOW_MS = 30_000L;
    private static final int MIN_SAMPLES = 30;

    private final Deque<Observation> observations =
        new ArrayDeque<>();

    private static class Observation {
        final long time;
        final long elapsed;
        final boolean serverError;

        Observation(
                long time,
                long elapsed,
                boolean serverError) {

            this.time = time;
            this.elapsed = elapsed;
            this.serverError = serverError;
        }
    }

    @Override
    public synchronized void sampleOccurred(
            SampleEvent event) {

        SampleResult result = event.getResult();
        String code = result.getResponseCode();

        boolean rejected4xx =
            code != null && code.matches("4[0-9][0-9]");

        boolean error =
            !result.isSuccessful() && !rejected4xx;

        long now = System.currentTimeMillis();

        observations.addLast(
            new Observation(
                now,
                result.getTime(),
                error
            )
        );

        trim(now);
    }

    private void trim(long now) {
        while (!observations.isEmpty()
                && now - observations.peekFirst().time
                > WINDOW_MS) {

            observations.removeFirst();
        }
    }

    @Override
    public void sampleStarted(SampleEvent event) {
    }

    @Override
    public void sampleStopped(SampleEvent event) {
    }

    public synchronized String check(
            double maxErrorsPct,
            int maxP95Ms) {

        trim(System.currentTimeMillis());

        if (observations.size() < MIN_SAMPLES) {
            return null;
        }

        int errors = 0;
        List<Long> elapsed = new ArrayList<>();

        for (Observation obs : observations) {
            if (obs.serverError) {
                errors++;
            }

            elapsed.add(obs.elapsed);
        }

        Collections.sort(elapsed);

        double pct =
            100.0 * errors / elapsed.size();

        int rank =
            (int) Math.ceil(elapsed.size() * 0.95) - 1;

        long p95 = elapsed.get(
            Math.max(0, rank)
        );

        if (pct > maxErrorsPct) {
            return String.format(
                java.util.Locale.ROOT,
                "ERROR_RATE: %.2f%% > %.2f%% (%d samples / 30s)",
                pct,
                maxErrorsPct,
                elapsed.size()
            );
        }

        if (p95 > maxP95Ms) {
            return "P95_LATENCY: "
                + p95
                + "ms > "
                + maxP95Ms
                + "ms ("
                + elapsed.size()
                + " samples / 30s)";
        }

        return null;
    }
}
