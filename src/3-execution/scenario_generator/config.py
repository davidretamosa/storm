
from dataclasses import dataclass


@dataclass
class StepConfig:
    # Reference concurrency estimated by Processing
    baseline_users: int = 10

    # Initial load relative to the baseline
    initial_multiplier: float = 1.0

    # Load increase at each new step
    increment_multiplier: float = 1.0

    # Time spent at each step, in seconds
    step_duration: int = 120

    # Preserve realistic think times
    pause_factor: float = 1.0
