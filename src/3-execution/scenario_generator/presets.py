
from .config import StepConfig


def create_step_config(
    preset: str,
    baseline_users: int,
    **overrides,
) -> StepConfig:
    """Create a step configuration from a preset."""

    presets = {
        "gentle": {
            "initial_multiplier": 1.0,
            "increment_multiplier": 0.25,
            "step_duration": 120,
        },
        "standard": {
            "initial_multiplier": 1.0,
            "increment_multiplier": 0.5,
            "step_duration": 120,
        },
        "fast": {
            "initial_multiplier": 1.0,
            "increment_multiplier": 1.0,
            "step_duration": 60,
        },
    }

    if preset == "custom":
        values = {
            "baseline_users": baseline_users,
            **overrides,
        }
    else:
        if preset not in presets:
            raise ValueError(f"Unknown preset: {preset}")

        if overrides:
            raise ValueError(
                "Overrides are only allowed for custom preset"
            )

        values = {
            "baseline_users": baseline_users,
            **presets[preset],
        }

    return StepConfig(**values)
