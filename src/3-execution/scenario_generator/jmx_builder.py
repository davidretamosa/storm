
from copy import deepcopy
from pathlib import Path
import xml.etree.ElementTree as ET

from .config import StepConfig
from .steps import calculate_step


def build_step_plan(
    source_path: str | Path,
    output_path: str | Path,
    config: StepConfig,
    number_of_steps: int = 3,
) -> None:
    """Create a JMeter test plan with scheduled load steps."""

    if number_of_steps < 1:
        raise ValueError("Number of steps must be positive")

    tree = ET.parse(source_path)
    root = tree.getroot()

    # Find the children of the JMeter TestPlan.
    plan_tree = root.find("./hashTree/hashTree")
    if plan_tree is None:
        raise ValueError("Invalid JMeter test plan structure")

    children = list(plan_tree)
    groups = [
        index
        for index, element in enumerate(children)
        if element.tag == "ThreadGroup"
    ]

    if len(groups) != 1:
        raise ValueError("Expected exactly one ThreadGroup")

    index = groups[0]
    original_group = children[index]

    # JMX elements are followed by their associated hashTree.
    if index + 1 >= len(children) or children[index + 1].tag != "hashTree":
        raise ValueError("ThreadGroup has no associated hashTree")

    original_content = children[index + 1]

    total_duration = number_of_steps * config.step_duration

    # Replace the original group with scheduled step groups.
    plan_tree.remove(original_group)
    plan_tree.remove(original_content)

    for number in range(1, number_of_steps + 1):
        step = calculate_step(config, number)

        group = deepcopy(original_group)
        content = deepcopy(original_content)

        group.set("testname", f"Load Step {number}")

        properties = {
            "ThreadGroup.num_threads": step["new_users"],
            "ThreadGroup.ramp_time": 0,
            "ThreadGroup.delay": step["start_seconds"],
            "ThreadGroup.duration": (
                total_duration - step["start_seconds"]
            ),
        }

        for name, value in properties.items():
            element = group.find(f"./stringProp[@name='{name}']")
            if element is None:
                raise ValueError(f"Missing JMeter property: {name}")
            element.text = str(value)

        plan_tree.insert(index + 2 * (number - 1), group)
        plan_tree.insert(index + 2 * (number - 1) + 1, content)

    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)

    tree.write(output, encoding="utf-8", xml_declaration=True)
