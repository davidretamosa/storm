
import pytest

from scenario_generator.config import StepConfig
from scenario_generator.steps import calculate_step


def test_default_steps():
    config = StepConfig()

    assert calculate_step(config, 1)["total_users"] == 10
    assert calculate_step(config, 2)["total_users"] == 20
    assert calculate_step(config, 3)["total_users"] == 30


def test_custom_configuration():
    config = StepConfig(
        baseline_users=20,
        initial_multiplier=1,
        increment_multiplier=2,
        step_duration=180,
    )

    step = calculate_step(config, 3)

    assert step["total_users"] == 100
    assert step["new_users"] == 40
    assert step["start_seconds"] == 360


def test_invalid_step_number():
    config = StepConfig()

    with pytest.raises(ValueError):
        calculate_step(config, 0)


def test_invalid_baseline():
    config = StepConfig(baseline_users=0)

    with pytest.raises(ValueError):
        calculate_step(config, 1)


def test_invalid_duration():
    config = StepConfig(step_duration=-10)

    with pytest.raises(ValueError):
        calculate_step(config, 1)


def test_step_100():
    config = StepConfig()

    step = calculate_step(config, 100)

    assert step["total_users"] == 1000
    assert step["start_seconds"] == 11880
