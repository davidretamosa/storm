
import pytest

from scenario_generator.presets import create_step_config
from scenario_generator.steps import calculate_step


@pytest.mark.parametrize(
    "preset,expected_users",
    [
        ("gentle", [20, 25, 30, 35]),
        ("standard", [20, 30, 40, 50]),
        ("fast", [20, 40, 60, 80]),
    ],
)
def test_preset_progression(preset, expected_users):
    config = create_step_config(
        preset=preset,
        baseline_users=20,
    )

    actual_users = [
        calculate_step(config, step)["total_users"]
        for step in range(1, 5)
    ]

    assert actual_users == expected_users


def test_custom_preset():
    config = create_step_config(
        preset="custom",
        baseline_users=10,
        initial_multiplier=2.0,
        increment_multiplier=0.5,
        step_duration=30,
    )

    assert config.step_duration == 30
    assert calculate_step(config, 1)["total_users"] == 20
    assert calculate_step(config, 2)["total_users"] == 25
