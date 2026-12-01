
from pathlib import Path

from .config import StepConfig


def export_config(
    config: StepConfig,
    output_path: str | Path,
    max_test_duration: int,
    max_virtual_users: int,
    auto_stop_enabled: bool = True,
    max_error_percent: float = 5.0,
    max_p95_ms: int = 1000,
) -> None:
    """Export step configuration with safety limits."""

    if max_test_duration <= 0:
        raise ValueError("max_test_duration must be positive")

    if max_virtual_users <= 0:
        raise ValueError("max_virtual_users must be positive")

    if not 0 <= max_error_percent <= 100:
        raise ValueError("max_error_percent must be between 0 and 100")

    if max_p95_ms <= 0:
        raise ValueError("max_p95_ms must be positive")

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
        "auto_stop_enabled": str(auto_stop_enabled).lower(),
        "max_error_percent": max_error_percent,
        "max_p95_ms": max_p95_ms,
    }

    with output.open("w", encoding="utf-8") as file:
        for key, value in properties.items():
            file.write(f"{key}={value}\n")
