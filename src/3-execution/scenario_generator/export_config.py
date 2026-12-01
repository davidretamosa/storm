
from pathlib import Path

from .config import StepConfig


def export_config(
    config: StepConfig,
    output_path: str | Path,
    max_test_duration: int,
    max_virtual_users: int,
) -> None:
    """Export step configuration with safety limits."""

    if max_test_duration <= 0:
        raise ValueError("max_test_duration must be positive")

    if max_virtual_users <= 0:
        raise ValueError("max_virtual_users must be positive")

    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)

    properties = {
        "baseline_users": config.baseline_users,
        "initial_multiplier": config.initial_multiplier,
        "increment_multiplier": config.increment_multiplier,
        "step_duration": config.step_duration,
        "pause_factor": config.pause_factor,
        "max_test_duration": max_test_duration,
        "max_virtual_users": max_virtual_users,
    }

    with output.open("w", encoding="utf-8") as file:
        for key, value in properties.items():
            file.write(f"{key}={value}\n")
