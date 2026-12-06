
import math
import os
import subprocess
from pathlib import Path

from .presets import create_step_config
from .profile import read_baseline_users
from .steps import calculate_step
from .export_config import export_config


ROOT = Path(__file__).resolve().parent.parent

# Laboratorio donde se lanzan las pruebas (su lanzar-prueba.sh). Por defecto, el lab distribuido
# (en el repo, src/3-execution/lab-distribuido/cluster-bc; en pcb, junto a esta carpeta).
# Se puede cambiar con STORM_LAB_DIR (y el objetivo con STORM_TARGET).
LAB_DIR = Path(
    os.environ.get("STORM_LAB_DIR", ROOT / "lab-distribuido" / "cluster-bc")
).expanduser().resolve()


# Continuous Ramp profiles
RAMP_PROFILES = {
    "1": ("Slow", "lento"),
    "2": ("Moderate", "moderado"),
    "3": ("Fast", "rapido"),
}


# Step Load profiles
STEP_PROFILES = {
    "1": ("Gentle", "gentle"),
    "2": ("Standard", "standard"),
    "3": ("Fast", "fast"),
    "4": ("Custom", "custom"),
}


def select_option(options):
    while True:
        choice = input("\nEnter your choice: ").strip()

        if choice == "0":
            return None

        if choice in options:
            return options[choice]

        print("Invalid option. Please try again.")


def ask_positive(message, number_type=int):
    while True:
        try:
            value = number_type(input(message).strip())

            if not math.isfinite(value) or value <= 0:
                raise ValueError

            return value

        except ValueError:
            print("Enter a valid positive number.")


def get_positive_setting(name):
    value = os.environ.get(name)

    if value is None:
        raise ValueError(
            f"Missing configuration: {name}"
        )

    try:
        number = int(value)

    except ValueError:
        raise ValueError(
            f"{name} must be a positive integer"
        )

    if number <= 0:
        raise ValueError(
            f"{name} must be a positive integer"
        )

    return number


def get_baseline():
    override = os.environ.get("STORM_BASELINE_USERS")

    if override is not None:
        return get_positive_setting(
            "STORM_BASELINE_USERS"
        )

    jmx = os.environ.get("STORM_JMX")

    if jmx:
        path = Path(jmx).expanduser().resolve()
    else:
        # El plan cargado con ./cargar-plan.sh
        path = LAB_DIR / "planes" / "storm.jmx"

    if not path.is_file():
        raise ValueError(
            "No JMeter test plan is available. "
            "Load a test plan or configure "
            "STORM_BASELINE_USERS."
        )

    return read_baseline_users(path)


def run_test(mode, scenario, workers=0):
    """
    Execute a real load test through Kubernetes.

    After execution, close STORM regardless of whether
    the test passed, failed or was automatically stopped.
    """

    target = os.environ.get(
        "STORM_TARGET", "externo"
    )

    command = [
        "sh",
        "lanzar-prueba.sh",
        scenario,
        target,
        "--mode",
        mode
    ]

    if workers > 0:
        command.extend(["--workers", str(workers)])

    print("\nStarting load test...", flush=True)

    try:
        result = subprocess.run(
            command,
            cwd=LAB_DIR,
            check=False
        )

    except OSError as error:
        print(f"\nUnable to start load test: {error}")
        print("\nExiting STORM.")
        raise SystemExit(2)

    if result.returncode == 0:
        print("\nLoad test completed successfully.")

    elif result.returncode == 3:
        print("\nLoad test automatically or manually aborted.")
        print("Check the execution report for the stop reason.")

    else:
        print(
            f"\nLoad test failed "
            f"(exit code: {result.returncode})."
        )
        print("Check the execution logs for details.")

    print("\nExiting STORM.")

    raise SystemExit(result.returncode)


def select_ramp():
    print("\n=== CONTINUOUS RAMP TEST ===")
    print("Select a ramp profile:\n")

    for number, (name, _) in RAMP_PROFILES.items():
        print(f"  {number}. {name}")

    print("  0. Back")

    selection = select_option(RAMP_PROFILES)

    if selection is None:
        return

    name, scenario = selection

    print("\n=== CONFIGURATION SUMMARY ===")
    print("Mode: Continuous Ramp")
    print(f"Profile: {name}")

    confirmation = input(
        "\nStart test? [y/N]: "
    ).strip().lower()

    if confirmation != "y":
        print("Test cancelled.")
        return

    run_test(
        mode="ramp",
        scenario=scenario
    )


def ask_setting(
    label,
    current,
    minimum=1,
    number_type=int,
    maximum=None
):
    while True:
        raw = input(f"{label} [{current}]: ").strip()

        if not raw:
            return current

        try:
            value = number_type(raw)

            if not math.isfinite(value) or value < minimum:
                raise ValueError

            if maximum is not None and value > maximum:
                raise ValueError

            return value

        except ValueError:
            print("Invalid value. Please try again.")


def preview_steps(config, duration, max_users):
    print("\n=== STEP LOAD PREVIEW ===")
    print(f"{'Start (s)':<12}{'Users':<12}")

    step = 1

    while True:
        info = calculate_step(config, step)

        if info["start_seconds"] >= duration:
            break

        users = min(
            max_users,
            info["total_users"]
        )

        print(
            f"{info['start_seconds']:<12}"
            f"{users:<12}"
        )

        step += 1

    print("\nPreview only: no load generated.")


def select_steps():
    print("\n=== STEP LOAD TEST ===")
    print("Select a step profile:\n")

    for number, (name, _) in STEP_PROFILES.items():
        print(f"  {number}. {name}")

    print("  0. Back")

    selected = select_option(STEP_PROFILES)

    if selected is None:
        return

    name, preset = selected

    try:
        baseline = get_baseline()
        overrides = {}

        if preset == "custom":
            print("\n=== CUSTOM CONFIGURATION ===")

            overrides["initial_multiplier"] = ask_setting(
                "Initial multiplier",
                1.0,
                0.01,
                float
            )

            overrides["increment_multiplier"] = ask_setting(
                "Increment multiplier",
                0.5,
                0.01,
                float
            )

            overrides["step_duration"] = ask_setting(
                "Step duration (seconds)",
                120
            )

        config = create_step_config(
            preset=preset,
            baseline_users=baseline,
            **overrides
        )

        initial = calculate_step(
            config, 1
        )["total_users"]

        max_duration = int(
            os.environ.get(
                "STORM_MAX_DURATION", "3600"
            )
        )

        max_users = int(
            os.environ.get(
                "STORM_MAX_USERS", "200"
            )
        )

        if max_duration <= 0 or max_users < initial:
            raise ValueError(
                "Invalid safety limits: increase "
                "STORM_MAX_USERS or reduce initial users"
            )

    except (ValueError, OSError) as exc:
        print(f"Configuration error: {exc}")
        return

    state = {
        "max_duration": max_duration,
        "max_users": max_users,
        "auto_stop": True,
        "max_errors": 5.0,
        "max_p95": 1000,
    }

    while True:
        print("\n=== CONFIGURATION SUMMARY ===")
        print("Mode: Step Load")
        print(f"Profile: {name}")
        print(f"Baseline users: {baseline}")
        print(f"Initial users: {initial}")
        print(f"Step duration: {config.step_duration} seconds")
        print(
            f"Increment: "
            f"{config.increment_multiplier * 100:g}% of baseline"
        )

        print("\nSAFETY LIMITS")
        print(
            f"Maximum duration: "
            f"{state['max_duration']} seconds"
        )
        print(f"Maximum users: {state['max_users']}")

        print("\nAUTOMATIC STOP")
        print(
            f"Enabled: "
            f"{'Yes' if state['auto_stop'] else 'No'}"
        )
        print(
            f"Maximum server errors: "
            f"{state['max_errors']}%"
        )
        print(
            f"Maximum P95 latency: "
            f"{state['max_p95']} ms"
        )

        print("\n1. Start test")
        print("2. Edit safety limits")
        print("3. Edit automatic stop criteria")
        print("4. Preview test")
        print("0. Back")

        choice = input("\nEnter your choice: ").strip()

        if choice == "0":
            return

        if choice == "2":
            state["max_duration"] = ask_setting(
                "Maximum duration (seconds)",
                state["max_duration"]
            )

            state["max_users"] = ask_setting(
                "Maximum users",
                state["max_users"],
                initial
            )
            continue

        if choice == "3":
            answer = input(
                "Enable automatic stop? [Y/n]: "
            ).strip().lower()

            state["auto_stop"] = answer not in ("n", "no")

            if state["auto_stop"]:
                state["max_errors"] = ask_setting(
                    "Maximum server errors (%)",
                    state["max_errors"],
                    0,
                    float,
                    100
                )

                state["max_p95"] = ask_setting(
                    "Maximum P95 latency (ms)",
                    state["max_p95"]
                )

            continue

        if choice == "4":
            preview_steps(
                config,
                state["max_duration"],
                state["max_users"]
            )
            continue

        if choice != "1":
            print("Invalid option.")
            continue

        workers = ask_setting(
            "Workers (0 = local)", 0, minimum=0
        )

        target = os.environ.get(
            "STORM_TARGET", "externo"
        )

        print(f"\nTarget: {target}")
        print(f"Workers: {workers}")

        confirmation = input(
            "Confirm real load test? [y/N]: "
        ).strip().lower()

        if confirmation != "y":
            print("Test cancelled.")
            continue

        try:
            output = (
                LAB_DIR / "steps-output" / "steps.properties"
            )

            export_config(
                config=config,
                output_path=output,
                max_test_duration=state["max_duration"],
                max_virtual_users=state["max_users"],
                auto_stop_enabled=state["auto_stop"],
                max_error_percent=state["max_errors"],
                max_p95_ms=state["max_p95"],
            )

        except (ValueError, OSError) as exc:
            print(f"Configuration error: {exc}")
            continue

        print(f"Configuration exported: {output}")

        run_test(
            mode="steps",
            scenario=preset,
            workers=workers
        )

        return


def main():
    while True:
        print("\n================================")
        print("       STORM - LOAD TESTING")
        print("================================")
        print("1. Continuous Ramp Test")
        print("2. Step Load Test")
        print("0. Exit")

        choice = input(
            "\nEnter your choice: "
        ).strip()

        if choice == "0":
            print("\nExiting STORM.")
            return

        elif choice == "1":
            select_ramp()

        elif choice == "2":
            select_steps()

        else:
            print("Invalid option. Please try again.")


if __name__ == "__main__":
    main()
