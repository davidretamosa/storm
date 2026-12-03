
import pytest

from scenario_generator.profile import read_baseline_users


def test_read_baseline_users(tmp_path):
    jmx = tmp_path / "test.jmx"

    jmx.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
        <jmeterTestPlan>
            <ThreadGroup>
                <stringProp name="ThreadGroup.num_threads">
                    ${__P(vusers,25)}
                </stringProp>
            </ThreadGroup>
        </jmeterTestPlan>
        """,
        encoding="utf-8",
    )

    assert read_baseline_users(jmx) == 25


def test_missing_baseline_users(tmp_path):
    jmx = tmp_path / "test.jmx"
    jmx.write_text("<jmeterTestPlan/>", encoding="utf-8")

    with pytest.raises(ValueError):
        read_baseline_users(jmx)
