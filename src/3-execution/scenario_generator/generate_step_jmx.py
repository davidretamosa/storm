
"""Generate a scheduled JMeter plan for STORM Step Load."""

import argparse
import copy
import math
import xml.etree.ElementTree as ET
from pathlib import Path


def read_properties(path):
    properties = {}

    for line in Path(path).read_text().splitlines():
        line = line.strip()

        if not line or line.startswith("#"):
            continue

        key, separator, value = line.partition("=")

        if separator:
            properties[key.strip()] = value.strip()

    return properties


def calculate_schedule(properties):
    baseline = int(properties["baseline_users"])
    initial = float(properties["initial_multiplier"])
    increment = float(properties["increment_multiplier"])
    step_duration = int(properties["step_duration"])
    max_duration = int(properties["max_test_duration"])
    max_users = int(properties["max_virtual_users"])

    if (
        baseline <= 0
        or not math.isfinite(initial)
        or initial <= 0
        or not math.isfinite(increment)
        or increment <= 0
        or step_duration <= 0
        or max_duration <= 0
        or max_users <= 0
    ):
        raise ValueError("Invalid Step Load configuration")

    schedule = []
    previous = 0

    for start in range(0, max_duration, step_duration):
        step_number = len(schedule) + 1

        target = min(
            max_users,
            math.ceil(
                baseline * (
                    initial
                    + (step_number - 1) * increment
                )
            ),
        )

        if target <= 0:
            raise ValueError("Invalid calculated user count")

        added = target - previous

        if added > 0:
            schedule.append({
                "step": step_number,
                "start": start,
                "duration": max_duration - start,
                "previous": previous,
                "target": target,
                "added": added,
            })

        previous = target

    return schedule


def allocated(total, worker, workers):
    base, remainder = divmod(total, workers)
    return base + int(worker < remainder)


def worker_expression(previous, target):
    """
    Return exactly the new users assigned to this worker.

    storm.worker.ips is supplied to all remote engines.
    POD_IP is local to each worker container.
    """

    script = (
        "def raw=props.get('storm.worker.ips') ?: '';"
        "def hosts=raw ? raw.tokenize(';') : [];"
        "def n=hosts.size() ?: 1;"
        "def i=raw ? hosts.indexOf(System.getenv('POD_IP')) : 0;"
        "if(i<0) throw new IllegalStateException('Unknown worker');"
        f"def a={target};"
        f"def b={previous};"
        "def current=a.intdiv(n)+(i<a%n ? 1 : 0);"
        "def old=b.intdiv(n)+(i<b%n ? 1 : 0);"
        "return current-old"
    )

    return "${__groovy(" + script + ")}"


def set_property(element, name, value, tag="stringProp"):
    for child in element:
        if child.get("name") == name:
            child.text = str(value)
            return

    child = ET.SubElement(
        element,
        tag,
        {"name": name},
    )
    child.text = str(value)


def generate(source, destination, properties):
    schedule = calculate_schedule(properties)

    tree = ET.parse(source)
    root = tree.getroot()

    if root.tag != "jmeterTestPlan":
        raise ValueError("Not a JMeter test plan")

    outer = root.find("hashTree")

    if outer is None:
        raise ValueError("Missing JMeter hashTree")

    testplan_tree = None

    for index, child in enumerate(outer):
        if child.tag == "TestPlan":
            if index + 1 < len(outer):
                testplan_tree = outer[index + 1]
            break

    if testplan_tree is None:
        raise ValueError("Missing TestPlan structure")

    children = list(testplan_tree)

    groups = [
        index
        for index, child in enumerate(children)
        if child.tag == "ThreadGroup"
    ]

    if len(groups) != 1:
        raise ValueError(
            "Expected exactly one original ThreadGroup"
        )

    index = groups[0]

    if index + 1 >= len(children):
        raise ValueError("Missing ThreadGroup hashTree")

    original_group = children[index]
    original_tree = children[index + 1]

    if original_tree.tag != "hashTree":
        raise ValueError("Invalid ThreadGroup structure")

    # Remove the original ThreadGroup and its samplers subtree.
    testplan_tree.remove(original_group)
    testplan_tree.remove(original_tree)

    insertion = index

    for step in schedule:
        group = copy.deepcopy(original_group)
        subtree = copy.deepcopy(original_tree)

        group.set(
            "testname",
            f"STORM Step {step['step']}",
        )

        set_property(
            group,
            "ThreadGroup.num_threads",
            worker_expression(
                step["previous"],
                step["target"],
            ),
        )

        set_property(group, "ThreadGroup.ramp_time", 0)

        set_property(
            group,
            "ThreadGroup.scheduler",
            "true",
            tag="boolProp",
        )

        set_property(
            group,
            "ThreadGroup.delay",
            step["start"],
        )

        set_property(
            group,
            "ThreadGroup.duration",
            step["duration"],
        )

        controller = next(
            (
                child
                for child in group
                if child.get("name")
                == "ThreadGroup.main_controller"
            ),
            None,
        )

        if controller is None:
            raise ValueError("Missing LoopController")

        set_property(
            controller,
            "LoopController.loops",
            -1,
        )

        set_property(
            controller,
            "LoopController.continue_forever",
            "true",
            tag="boolProp",
        )

        testplan_tree.insert(insertion, group)
        testplan_tree.insert(insertion + 1, subtree)
        insertion += 2

    output = Path(destination)
    output.parent.mkdir(parents=True, exist_ok=True)

    tree.write(
        output,
        encoding="utf-8",
        xml_declaration=True,
    )

    return schedule


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--plan", required=True)
    parser.add_argument("--config", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--workers", type=int, default=1)

    args = parser.parse_args()

    if args.workers < 1:
        parser.error("--workers must be at least 1")

    properties = read_properties(args.config)

    schedule = generate(
        args.plan,
        args.output,
        properties,
    )

    print("\nSTORM STEP LOAD SCHEDULE")
    print("Start | Added | Total | Per worker")

    for step in schedule:
        counts = [
            allocated(
                step["target"],
                worker,
                args.workers,
            )
            for worker in range(args.workers)
        ]

        print(
            f"{step['start']:>5}s | "
            f"{step['added']:>5} | "
            f"{step['target']:>5} | {counts}"
        )

    print(f"\nJMX generated: {args.output}")


if __name__ == "__main__":
    main()
