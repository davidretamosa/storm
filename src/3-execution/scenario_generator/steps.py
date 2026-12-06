
import math

from .config import StepConfig


def calculate_step(config: StepConfig, step_number: int) -> dict:
    """
    Calculate the load configuration for a specific step.

    Steps are numbered starting from 1.
    The number of users increases progressively without
    requiring a predefined number of steps.
    """

    if config.baseline_users <= 0:
        raise ValueError("Baseline users must be positive")

    if step_number < 1:
        raise ValueError("Step number must be at least 1")

    if config.step_duration <= 0:
        raise ValueError("Step duration must be positive")

    if not math.isfinite(config.initial_multiplier) or config.initial_multiplier <= 0:
        raise ValueError("Initial multiplier must be positive and finite")

    if not math.isfinite(config.increment_multiplier) or config.increment_multiplier <= 0:
        raise ValueError("Increment multiplier must be positive and finite")

    # Calculate total concurrent users for this step
    multiplier = (
        config.initial_multiplier
        + (step_number - 1) * config.increment_multiplier
    )

    total_users = math.ceil(config.baseline_users * multiplier)

    # Calculate the users already present in previous steps
    previous_users = 0

    if step_number > 1:
        previous_multiplier = (
            config.initial_multiplier
            + (step_number - 2) * config.increment_multiplier
        )

        previous_users = math.ceil(
            config.baseline_users * previous_multiplier
        )

    return {
        "step_number": step_number,
        "start_seconds": (step_number - 1) * config.step_duration,
        "duration_seconds": config.step_duration,
        "total_users": total_users,
        "new_users": total_users - previous_users,
    }
