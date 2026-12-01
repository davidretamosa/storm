
import java.io.File;
import java.io.FileInputStream;
import java.io.FileWriter;
import java.io.IOException;
import java.time.Duration;
import java.util.Properties;

import org.apache.jmeter.engine.StandardJMeterEngine;
import org.apache.jmeter.reporters.ResultCollector;
import org.apache.jmeter.save.SaveService;
import org.apache.jmeter.threads.JMeterContextService;
import org.apache.jmeter.threads.JMeterVariables;
import org.apache.jmeter.threads.ThreadGroup;
import org.apache.jmeter.timers.JSR223Timer;
import org.apache.jmeter.util.JMeterUtils;
import org.apache.jorphan.collections.HashTree;
import org.apache.jorphan.collections.SearchByClass;
import org.apache.jmeter.control.LoopController;

public class DynamicLoadController {

    private static int calculateUsers(
            int baselineUsers,
            double initialMultiplier,
            double incrementMultiplier,
            long stepNumber) {

        double multiplier = initialMultiplier
                + (stepNumber - 1) * incrementMultiplier;

        double users = Math.ceil(baselineUsers * multiplier);

        if (!Double.isFinite(users)
                || users <= 0
                || users > Integer.MAX_VALUE) {

            throw new IllegalArgumentException(
                "Calculated user count exceeds supported range"
            );
        }

        return (int) users;
    }

    public static void main(String[] args) throws Exception {

        if (args.length != 2) {
            throw new IllegalArgumentException(
                "Usage: DynamicLoadController <jmx-path> <config-path>"
            );
        }

        File jmxFile = new File(args[0]);
        File configFile = new File(args[1]);

        if (!jmxFile.isFile()) {
            throw new IllegalArgumentException(
                "JMX file not found: " + jmxFile
            );
        }

        if (!configFile.isFile()) {
            throw new IllegalArgumentException(
                "Config file not found: " + configFile
            );
        }

        Properties config = new Properties();

        try (FileInputStream input = new FileInputStream(configFile)) {
            config.load(input);
        }

        String[] requiredProperties = {
            "baseline_users",
            "initial_multiplier",
            "increment_multiplier",
            "step_duration",
            "max_test_duration",
            "max_virtual_users"
        };

        for (String key : requiredProperties) {
            String value = config.getProperty(key);

            if (value == null || value.isBlank()) {
                throw new IllegalArgumentException(
                    "Missing required configuration property: " + key
                );
            }
        }

        int baselineUsers = Integer.parseInt(
            config.getProperty("baseline_users")
        );

        double initialMultiplier = Double.parseDouble(
            config.getProperty("initial_multiplier")
        );

        double incrementMultiplier = Double.parseDouble(
            config.getProperty("increment_multiplier")
        );

        int stepDuration = Integer.parseInt(
            config.getProperty("step_duration")
        );

        int maxTestDuration = Integer.parseInt(
            config.getProperty("max_test_duration")
        );

        int maxVirtualUsers = Integer.parseInt(
            config.getProperty("max_virtual_users")
        );

        double pauseFactor = Double.parseDouble(
            config.getProperty("pause_factor", "1.0")
        );

        boolean autoStopEnabled = Boolean.parseBoolean(
            config.getProperty("auto_stop_enabled", "false")
        );

        double maxErrorPercent = Double.parseDouble(
            config.getProperty("max_error_percent", "5.0")
        );

        int maxP95Ms = Integer.parseInt(
            config.getProperty("max_p95_ms", "1000")
        );

        if (!Double.isFinite(maxErrorPercent)
                || maxErrorPercent < 0
                || maxErrorPercent > 100
                || maxP95Ms <= 0) {

            throw new IllegalArgumentException(
                "Invalid automatic stop thresholds"
            );
        }

        if (baselineUsers <= 0
                || !Double.isFinite(initialMultiplier)
                || initialMultiplier <= 0
                || !Double.isFinite(incrementMultiplier)
                || incrementMultiplier <= 0
                || stepDuration <= 0
                || maxTestDuration <= 0
                || maxVirtualUsers <= 0
                || !Double.isFinite(pauseFactor)
                || pauseFactor < 0) {

            throw new IllegalArgumentException(
                "Invalid step configuration"
            );
        }

        int initialUsers = calculateUsers(
            baselineUsers,
            initialMultiplier,
            incrementMultiplier,
            1
        );

        if (initialUsers > maxVirtualUsers) {
            throw new IllegalArgumentException(
                "Initial load exceeds maximum virtual users"
            );
        }

        System.out.println("Configuration loaded");
        System.out.println("Baseline users: " + baselineUsers);
        System.out.println("Initial users: " + initialUsers);
        System.out.println("Step duration: " + stepDuration + "s");
        System.out.println("Pause factor: " + pauseFactor);
        System.out.println("Maximum duration: " + maxTestDuration + "s");
        System.out.println("Maximum users: " + maxVirtualUsers);

        String home = System.getProperty(
            "jmeter.home",
            "/opt/jmeter"
        );

        JMeterUtils.setJMeterHome(home);
        JMeterUtils.loadJMeterProperties(
            home + "/bin/jmeter.properties"
        );
        JMeterUtils.initLocale();
        SaveService.loadProperties();

        JMeterUtils.setProperty(
            "jmeter.save.saveservice.default_delimiter",
            "\\t"
        );

        String targetHost = System.getProperty("target.host");
        String targetPort = System.getProperty("target.port");

        if (targetHost != null && !targetHost.isBlank()) {
            JMeterUtils.setProperty("host", targetHost);
        }

        if (targetPort != null && !targetPort.isBlank()) {
            JMeterUtils.setProperty("port", targetPort);
        }

        JMeterUtils.setProperty(
            "factor_pausa",
            Double.toString(pauseFactor)
        );

        HashTree plan = SaveService.loadTree(jmxFile);

        String resultsPath = System.getProperty(
            "results.path",
            "steps-results.jtl"
        );

        File resultsFile = new File(resultsPath);

        File resultsDirectory =
            resultsFile.getAbsoluteFile().getParentFile();

        if (resultsDirectory != null
                && !resultsDirectory.exists()
                && !resultsDirectory.mkdirs()) {

            throw new IllegalStateException(
                "Cannot create results directory: "
                + resultsDirectory
            );
        }

        ResultCollector resultCollector = new ResultCollector();
        resultCollector.setName("Steps Results");
        resultCollector.setFilename(
            resultsFile.getAbsolutePath()
        );

        Object testPlanRoot = plan.getArray()[0];
        plan.add(testPlanRoot, resultCollector);

        StormSafetyMonitor safetyMonitor =
            new StormSafetyMonitor();

        safetyMonitor.setName("STORM Safety Monitor");
        plan.add(testPlanRoot, safetyMonitor);

        System.out.println(
            "Results file: " + resultsFile.getAbsolutePath()
        );

        SearchByClass<JSR223Timer> timerSearch =
            new SearchByClass<>(JSR223Timer.class);

        plan.traverse(timerSearch);

        String originalTimer =
            "Long.parseLong(vars.get(\"stormThinkMs\") ?: \"0\")";

        String scaledTimer =
            "Math.round("
            + originalTimer
            + " * Double.parseDouble("
            + "props.getProperty(\"factor_pausa\", \"1\")"
            + "))";

        for (JSR223Timer timer : timerSearch.getSearchResults()) {

            if (!"Pausa observada (think time)".equals(
                    timer.getName())) {
                continue;
            }

            String script = timer.getScript();

            if (script != null
                    && script.trim().equals(originalTimer)) {

                timer.setScript(scaledTimer);
            }
        }

        SearchByClass<ThreadGroup> search =
            new SearchByClass<>(ThreadGroup.class);

        plan.traverse(search);

        if (search.getSearchResults().size() != 1) {
            throw new IllegalStateException(
                "Expected exactly one ThreadGroup"
            );
        }

        ThreadGroup group =
            search.getSearchResults().iterator().next();

        if (!(group.getSamplerController() instanceof LoopController)) {
            throw new IllegalStateException(
                "Step Load requires a LoopController"
            );
        }

        LoopController loopController =
            (LoopController) group.getSamplerController();

        loopController.setLoops(-1);
        loopController.setContinueForever(true);

        group.setNumThreads(initialUsers);
        group.setRampUp(0);
        group.setScheduler(false);

        if (JMeterContextService.getContext().getVariables() == null) {
            JMeterContextService.getContext()
                .setVariables(new JMeterVariables());
        }

        StandardJMeterEngine engine =
            new StandardJMeterEngine();

        ShutdownListener shutdownListener =
            new ShutdownListener();

        shutdownListener.start();

        String stopReason = "UNKNOWN";
        String safetyStopReason = null;

        try {
            engine.configure(plan);

            long startTime = System.nanoTime();

            long deadline = startTime
                + maxTestDuration * 1_000_000_000L;

            engine.runTest();

            Thread.sleep(1000);

            if (!engine.isActive()
                    && !shutdownListener.isStopRequested()) {

                throw new IllegalStateException(
                    "JMeter stopped unexpectedly"
                );
            }

            System.out.println(
                "Step 1 | Target users: " + initialUsers
                + " | Active threads: "
                + group.numberOfActiveThreads()
            );

            int previousUsers = initialUsers;
            long step = 2;

            while (true) {

                long nextStepTime = startTime
                    + (step - 1L) * stepDuration
                    * 1_000_000_000L;

                long wakeTime = Math.min(
                    nextStepTime,
                    deadline
                );

                long remainingNanos =
                    wakeTime - System.nanoTime();

                while (remainingNanos > 0
                        && !shutdownListener.isStopRequested()
                        && engine.isActive()) {

                    long sleepMillis = Math.min(
                        200L,
                        Math.max(
                            1L,
                            remainingNanos / 1_000_000L
                        )
                    );

                    Thread.sleep(sleepMillis);

                    if (autoStopEnabled
                            && System.nanoTime() - startTime
                            >= 10_000_000_000L) {

                        safetyStopReason = safetyMonitor.check(
                            maxErrorPercent,
                            maxP95Ms
                        );

                        if (safetyStopReason != null) {
                            stopReason = "AUTOMATIC_STOP";
                            break;
                        }
                    }

                    remainingNanos =
                        wakeTime - System.nanoTime();
                }

                if (safetyStopReason != null) {
                    System.out.println(
                        "Safety threshold exceeded: "
                        + safetyStopReason
                    );
                    break;
                }

                if (shutdownListener.isStopRequested()) {

                    stopReason =
                        shutdownListener.isForceStopRequested()
                        ? "EXTERNAL_FORCE_STOP"
                        : "EXTERNAL_SHUTDOWN";

                    break;
                }

                if (System.nanoTime() >= deadline) {
                    stopReason = "MAX_DURATION_REACHED";
                    break;
                }

                if (!engine.isActive()) {
                    stopReason = "ENGINE_STOPPED";
                    break;
                }

                int totalUsers = calculateUsers(
                    baselineUsers,
                    initialMultiplier,
                    incrementMultiplier,
                    step
                );

                totalUsers = Math.min(
                    totalUsers,
                    maxVirtualUsers
                );

                int newUsers = Math.max(
                    0,
                    totalUsers - previousUsers
                );

                for (int i = 0; i < newUsers; i++) {

                    if (shutdownListener.isStopRequested()) {

                        stopReason =
                            shutdownListener.isForceStopRequested()
                            ? "EXTERNAL_FORCE_STOP"
                            : "EXTERNAL_SHUTDOWN";

                        break;
                    }

                    if (System.nanoTime() >= deadline) {
                        stopReason = "MAX_DURATION_REACHED";
                        break;
                    }

                    if (!engine.isActive()) {
                        stopReason = "ENGINE_STOPPED";
                        break;
                    }

                    group.addNewThread(0, engine);
                }

                if (!stopReason.equals("UNKNOWN")) {
                    break;
                }

                if (newUsers > 0) {
                    System.out.println(
                        "Step " + step
                        + " | Target users: " + totalUsers
                        + " | New users: " + newUsers
                        + " | Active threads: "
                        + group.numberOfActiveThreads()
                    );
                }

                previousUsers = totalUsers;
                step++;
            }

        } catch (Exception e) {

            stopReason = "EXECUTION_ERROR";
            throw e;

        } finally {

            if ("AUTOMATIC_STOP".equals(stopReason)) {

                File marker = new File(
                    resultsFile.getParentFile(),
                    "abortada.txt"
                );

                try (FileWriter writer = new FileWriter(marker)) {
                    writer.write(
                        "automatic safety stop: "
                        + safetyStopReason + "\n"
                    );
                } catch (IOException e) {
                    System.err.println(
                        "Cannot write stop marker: "
                        + e.getMessage()
                    );
                }
            }

            System.out.println("Stop reason: " + stopReason);
            System.out.println("Stopping JMeter...");

            try {

                boolean forced =
                    shutdownListener.isForceStopRequested();

                if (engine.isActive()) {
                    engine.stopTest(forced);
                }

                long waitSeconds =
                    "EXTERNAL_SHUTDOWN".equals(stopReason)
                    ? 50L
                    : 15L;

                long stopDeadline = System.nanoTime()
                    + Duration.ofSeconds(waitSeconds).toNanos();

                while (engine.isActive()
                        && System.nanoTime() < stopDeadline) {

                    if (!forced
                            && shutdownListener.isForceStopRequested()) {

                        forced = true;

                        System.out.println(
                            "Escalating to immediate stop"
                        );

                        engine.stopTest(true);
                    }

                    try {
                        engine.awaitTermination(
                            Duration.ofMillis(200)
                        );
                    } catch (java.util.concurrent.TimeoutException e) {
                        // JMeter is still shutting down.
                    }
                }

                if (engine.isActive()) {

                    System.err.println(
                        "Graceful stop timed out; forcing stop"
                    );

                    engine.stopTest(true);

                    try {
                        engine.awaitTermination(
                            Duration.ofSeconds(5)
                        );
                    } catch (java.util.concurrent.TimeoutException e) {
                        System.err.println(
                            "JMeter did not terminate within 5 seconds"
                        );
                    }
                }

                if (engine.isActive()) {
                    System.err.println(
                        "JMeter remains active after forced stop"
                    );
                }

            } finally {
                shutdownListener.close();
            }
        }
    }
}
