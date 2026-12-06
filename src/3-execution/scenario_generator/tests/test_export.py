
import pytest

from scenario_generator.config import StepConfig
from scenario_generator.export_config import export_config


def test_export_config(tmp_path):
    output = tmp_path / "steps.properties"

    config = StepConfig(
        baseline_users=10,
        initial_multiplier=1.0,
        increment_multiplier=0.5,
        step_duration=120,
        pause_factor=1.0,
    )

    export_config(
        config=config,
        output_path=output,
        max_test_duration=3600,
        max_virtual_users=100,
    )

    properties = dict(
        line.split("=", 1)
        for line in output.read_text().splitlines()
    )

    assert properties == {
        "baseline_users": "10",
        "initial_multiplier": "1.0",
        "increment_multiplier": "0.5",
        "step_duration": "120",
        "pause_factor": "1.0",
        "max_test_duration": "3600",
        "max_virtual_users": "100",
        "auto_stop_enabled": "true",
        "max_error_percent": "5.0",
        "max_p95_ms": "1000",
    }


@pytest.mark.parametrize(
    "duration,max_users",
    [
        (0, 100),
        (-1, 100),
        (3600, 0),
        (3600, -1),
    ],
)
def test_invalid_safety_limits(tmp_path, duration, max_users):
    output = tmp_path / "steps.properties"

    with pytest.raises(ValueError):
        export_config(
            config=StepConfig(),
            output_path=output,
            max_test_duration=duration,
            max_virtual_users=max_users,
        )

    assert not output.exists()
