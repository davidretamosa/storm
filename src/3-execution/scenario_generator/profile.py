
import re
import xml.etree.ElementTree as ET
from pathlib import Path


def read_baseline_users(jmx_path: str | Path) -> int:
    """Read the default virtual user count from a STORM JMX plan."""

    root = ET.parse(jmx_path).getroot()

    for element in root.iter("stringProp"):
        if element.get("name") != "ThreadGroup.num_threads":
            continue

        value = (element.text or "").strip()

        match = re.fullmatch(r"\$\{__P\(vusers,\s*(\d+)\)\}", value)

        if match:
            users = int(match.group(1))
            if users > 0:
                return users

    raise ValueError("Cannot determine baseline users from JMX")
