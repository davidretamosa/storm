
import math
import os
import subprocess
from pathlib import Path

from .presets import create_step_config
from .profile import read_baseline_users
from .steps import calculate_step
from .export_config import export_config


ROOT = Path(__file__).resolve().parent.parent
K8S_DIR = ROOT / "k8s"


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
    # Optional explicit baseline.
    override = os.environ.get("STORM_BASELINE_USERS")

    if override is not None:
        return get_positive_setting(
            "STORM_BASELINE_USERS"
        )

    # Read baseline from the available JMX plan.
    jmx = os.environ.get("STORM_JMX")

    if jmx:
        path = Path(jmx).expanduser().resolve()
    else:
        path = K8S_DIR / "planes" / "storm.jmx"

    if not path.is_file():
        raise ValueError(
            "No JMeter test plan is available. "
            "Load a test plan or configure "
            "STORM_BASELINE_USERS."
        )

    return read_baseline_users(path)


def run_test(mode, scenario):
    """
    Execute the selected load test using the
    existing STORM Kubernetes launcher.
    """

    target = os.environ.get(
        "STORM_TARGET", "storm"
    )

    command = [
        "sh",
        "lanzar-prueba.sh",
        scenario,
        target,
        "--mode",
        mode
    ]

    print("\nStarting load test...", flush=True)

    try:
        subprocess.run(
            command,
            cwd=K8S_DIR,
            check=True
        )

    except subprocess.CalledProcessError as error:
        print(
            f"\nLoad test failed or was interrupted "
            f"(exit code: {error.returncode})."
        )
        return

    except OSError as error:
        print(f"\nUnable to start load test: {error}")
        return

    print("\nLoad test completed.")
    print("Check the execution report for the test verdict.")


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


def select_steps():
    print("\n=== STEP LOAD TEST ===")
    print("Select a step profile:\n")

    for number, (name, _) in STEP_PROFILES.items():
        print(f"  {number}. {name}")

    print("  0. Back")

    selection = select_option(STEP_PROFILES)

    if selection is None:
        return

    name, preset = selection

    try:
        # Baseline users
        baseline = get_baseline()

        # General safety limits
        max_duration = get_positive_setting(
            "STORM_MAX_DURATION"
        )

        max_users = get_positive_setting(
            "STORM_MAX_USERS"
        )

        overrides = {}

        # Only Custom allows modifying step parameters.
        if preset == "custom":
            print("\n=== CUSTOM CONFIGURATION ===")

            overrides["initial_multiplier"] = ask_positive(
                "Initial multiplier: ",
                float
            )

            overrides["increment_multiplier"] = ask_positive(
                "Increment multiplier: ",
                float
            )

            overrides["step_duration"] = ask_positive(
                "Step duration (seconds): "
            )

        # Create configuration from the selected profile.
        config = create_step_config(
            preset=preset,
            baseline_users=baseline,
            **overrides
        )

        # Calculate initial load.
        first_step = calculate_step(config, 1)

        if first_step["total_users"] > max_users:
            raise ValueError(
                "Initial users exceed the maximum user limit."
            )

        output = (
            ROOT / "steps-output" / "steps.properties"
        )

        # Configuration summary
        print("\n=== CONFIGURATION SUMMARY ===")
        print("Mode: Step Load")
        print(f"Profile: {name}")
        print(f"Baseline users: {baseline}")
        print(
            f"Initial users: "
            f"{first_step['total_users']}"
        )
        print(
            f"Step duration: "
            f"{config.step_duration} seconds"
        )
        print(
            f"Increment: "
            f"{config.increment_multiplier * 100:g}%"
        )
        print(
            f"Maximum duration: "
            f"{max_duration} seconds"
        )
        print(
            f"Maximum users: {max_users}"
        )

        confirmation = input(
            "\nStart test? [y/N]: "
        ).strip().lower()

        if confirmation != "y":
            print("Test cancelled.")
            return

        # Generate the Step Load configuration.
        export_config(
            config=config,
            output_path=output,
            max_test_duration=max_duration,
            max_virtual_users=max_users
        )

    except (ValueError, OSError) as error:
        print(f"\nConfiguration error: {error}")
        return

    # Execute Step Load using Kubernetes.
    run_test(
        mode="steps",
        scenario=preset
    )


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
            continue

        input(
            "\nPress Enter to return to the menu..."
        )


if __name__ == "__main__":
    main()
