"""Helpers to read, touch and write a .jmx (standard JMeter 5.6.3 elements).

The bench only uses them to make an instrumented copy (run.instrument): the main.py plan is never
touched. Reading and writing the XML back changes the form (quotes, empty tags, escaping) but not
the content.
"""
import xml.etree.ElementTree as ET


def read(path):
    return ET.parse(path)


def write(tree, path):
    tree.write(path, encoding="UTF-8", xml_declaration=True)


def child_tree(root, element):
    """The <hashTree> right after an element (where its children live, in .jmx format)."""
    parent = parent_of(root, element)
    siblings = list(parent)
    index = siblings.index(element)
    following = siblings[index + 1] if index + 1 < len(siblings) else None
    if following is None or following.tag != "hashTree":
        raise ValueError(f"{element.tag} does not have its <hashTree> after it")
    return following


def parent_of(root, element):
    for parent in root.iter():
        for child in parent:
            if child is element:
                return parent
    raise ValueError(f"{element.tag} is not inside the plan")


def string_prop(name, value):
    prop = ET.Element("stringProp", {"name": name})
    prop.text = value
    return prop
