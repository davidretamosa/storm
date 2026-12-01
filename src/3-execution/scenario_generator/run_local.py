
import os
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def run_step_test():
    jmx = Path(
        os.environ.get(
            "STORM_JMX",
            str(ROOT / "k8s" / "planes" / "storm.jmx")
        )
    ).expanduser().resolve()

    config = ROOT / "steps-output" / "steps.properties"
    controller = ROOT / "dynamic_controller"
    output = ROOT / "steps-output"

    if not jmx.is_file():
        raise FileNotFoundError(
            f"JMeter test plan not found: {jmx}"
        )

    if not config.is_file():
        raise FileNotFoundError(
            f"Step configuration not found: {config}"
        )

    output.mkdir(parents=True, exist_ok=True)

    # JMeter libraries needed to compile and run Java.
    classpath = (
        "/opt/jmeter/bin/ApacheJMeter.jar:"
        "/opt/jmeter/lib/*:"
        "/opt/jmeter/lib/ext/*"
    )

    command = [
        "docker", "run", "--rm",
        "--add-host=host.docker.internal:host-gateway",
        "-v", f"{controller}:/controller:ro",
        "-v", f"{jmx}:/test-plan/plan.jmx:ro",
        "-v", f"{output}:/output",
        "--entrypoint", "sh",
        "storm-jmeter-dev:latest",
        "-c",
        (
            f'CP="{classpath}"; '
            'mkdir -p /tmp/storm-classes && '
            'javac -proc:none -cp "$CP" '
            '-d /tmp/storm-classes /controller/*.java && '
            'java '
            '-Djmeter.home=/opt/jmeter '
            '-Dtarget.host=host.docker.internal '
            '-Dtarget.port=8765 '
            '-Dresults.path=/output/steps-results.jtl '
            '-cp "/tmp/storm-classes:$CP" '
            'DynamicLoadController '
            '/test-plan/plan.jmx '
            '/output/steps.properties'
        )
    ]

    print("\nStarting local Step Load Test...")
    subprocess.run(command, check=True)


if __name__ == "__main__":
    run_step_test()
