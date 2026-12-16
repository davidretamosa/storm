
import sys

import pytest

from scenario_generator.prepare import main


def test_prepare_standard(tmp_path, monkeypatch):
    output = tmp_path / "steps.properties"
    jmx = tmp_path / "example.jmx"
    jmx.write_text("<jmeterTestPlan/>")

    monkeypatch.setattr(sys, "argv", [
        "prepare",
        "--jmx", str(jmx),
        "--preset", "standard",
        "--baseline-users", "10",
        "--max-duration", "3600",
        "--max-users", "100",
        "--output", str(output),
    ])

    main()

    content = output.read_text()

    assert "baseline_users=10" in content
    assert "initial_multiplier=1.0" in content
    assert "increment_multiplier=0.5" in content
    assert "step_duration=120" in content


def test_prepare_custom(tmp_path, monkeypatch):
    output = tmp_path / "steps.properties"
    jmx = tmp_path / "example.jmx"
    jmx.write_text("<jmeterTestPlan/>")

    monkeypatch.setattr(sys, "argv", [
        "prepare",
        "--jmx", str(jmx),
        "--preset", "custom",
        "--baseline-users", "20",
        "--initial-multiplier", "2",
        "--increment-multiplier", "0.25",
        "--step-duration", "30",
        "--max-duration", "600",
        "--max-users", "100",
        "--output", str(output),
    ])

    main()

    content = output.read_text()

    assert "baseline_users=20" in content
    assert "initial_multiplier=2.0" in content
    assert "increment_multiplier=0.25" in content
    assert "step_duration=30" in content


def test_prepare_rejects_initial_load_above_limit(
    tmp_path, monkeypatch
):
    output = tmp_path / "steps.properties"
    jmx = tmp_path / "example.jmx"
    jmx.write_text("<jmeterTestPlan/>")

    monkeypatch.setattr(sys, "argv", [
        "prepare",
        "--jmx", str(jmx),
        "--preset", "standard",
        "--baseline-users", "20",
        "--max-duration", "600",
        "--max-users", "10",
        "--output", str(output),
    ])

    with pytest.raises(SystemExit) as exc_info:
        main()

    assert exc_info.value.code == 2
    assert not output.exists()


def test_prepare_rejects_missing_jmx(tmp_path, monkeypatch):
    output = tmp_path / "steps.properties"

    monkeypatch.setattr(sys, "argv", [
        "prepare",
        "--jmx", str(tmp_path / "missing.jmx"),
        "--preset", "standard",
        "--baseline-users", "10",
        "--max-duration", "600",
        "--max-users", "100",
        "--output", str(output),
    ])

    with pytest.raises(SystemExit) as exc_info:
        main()

    assert exc_info.value.code == 2
    assert not output.exists()
