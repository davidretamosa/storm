"""Reading of a Java .class file (bytecode) without running it.

A .class is binary and always has the same structure (JVM specification, chapter 4):

    header | constant pool | class name | fields | methods | attributes

- The "constant pool" is a list with all the texts and numbers of the class. The rest of the
  file does not repeat the texts: it stores their position in that list (e.g. "the name is at 14").
- The annotations (@RestController, @GetMapping("/{id}")...) are stored as "attributes"
  of the class, of each method and of each parameter.

This module only extracts what the jar_parser needs: class name, annotations,
fields (with their type) and methods (with their parameters and annotations).
"""
import struct

# Basic Java types in the descriptors: "J" = long, "Z" = boolean...
PRIMITIVES = {
    "B": "byte", "C": "char", "D": "double", "F": "float",
    "I": "int", "J": "long", "S": "short", "Z": "boolean", "V": "void",
}
ACC_STATIC = 0x0008
ACC_ENUM = 0x4000   # on a field: it is an enum constant


class Reader:
    """Reads numbers from a block of bytes, moving the position forward (big-endian format)."""

    def __init__(self, data):
        self.data = data
        self.pos = 0

    def u1(self):
        value = self.data[self.pos]
        self.pos += 1
        return value

    def u2(self):
        value = struct.unpack_from(">H", self.data, self.pos)[0]
        self.pos += 2
        return value

    def u4(self):
        value = struct.unpack_from(">I", self.data, self.pos)[0]
        self.pos += 4
        return value

    def bytes(self, length):
        value = self.data[self.pos:self.pos + length]
        self.pos += length
        return value


def read_constant_pool(reader):
    """List with the texts (Utf8), integers (Integer) and classes (Class) of the class.

    The other entry types are skipped (we do not need them), but they have to be read
    to know where the next one starts.
    """
    count = reader.u2()
    pool = [None] * count  # position 0 is not used
    i = 1
    while i < count:
        tag = reader.u1()
        if tag == 1:                      # Utf8: un texto
            length = reader.u2()
            pool[i] = reader.bytes(length).decode("utf-8", errors="replace")
        elif tag == 3:                    # Integer
            pool[i] = struct.unpack(">i", reader.bytes(4))[0]
        elif tag == 4:                    # Float
            pool[i] = struct.unpack(">f", reader.bytes(4))[0]
        elif tag in (5, 6):               # Long, Double: they take two positions
            pool[i] = struct.unpack(">q" if tag == 5 else ">d", reader.bytes(8))[0]
            i += 1
        elif tag == 7:                    # Class: position of the text with its name
            pool[i] = ("class", reader.u2())
        elif tag in (8, 16, 19, 20):      # String, MethodType, Module, Package
            reader.u2()
        elif tag in (9, 10, 11, 12, 17, 18):  # references to fields/methods, NameAndType, Dynamic...
            reader.bytes(4)
        elif tag == 15:                   # MethodHandle
            reader.bytes(3)
        else:
            raise ValueError(f"Unknown constant type: {tag}")
        i += 1
    return pool


def descriptor_to_type(descriptor):
    """'Ljava/math/BigDecimal;' -> 'java.math.BigDecimal' ; 'J' -> 'long' ; '[I' -> 'int[]'."""
    if descriptor.startswith("["):
        return descriptor_to_type(descriptor[1:]) + "[]"
    if descriptor.startswith("L"):
        return descriptor[1:-1].replace("/", ".")
    return PRIMITIVES[descriptor]


def method_parameter_types(descriptor):
    """'(Ljava/lang/Long;Lcom/pae/Dto;)V' -> ['java.lang.Long', 'com.pae.Dto']."""
    params = descriptor[1:descriptor.index(")")]
    types = []
    i = 0
    while i < len(params):
        start = i
        while params[i] == "[":  # arrays: "[" before the type
            i += 1
        if params[i] == "L":     # class: up to the ";"
            i = params.index(";", i)
        i += 1
        types.append(descriptor_to_type(params[start:i]))
    return types


def read_element_value(reader, pool):
    """Value of an annotation element, e.g. the "/{id}" of @GetMapping("/{id}")."""
    tag = chr(reader.u1())
    if tag == "s":                        # texto
        return pool[reader.u2()]
    if tag in "BCISZ":                    # entero / booleano
        return pool[reader.u2()]
    if tag in "DFJ":                      # double / float / long (@Min(1), @DecimalMax...)
        return pool[reader.u2()]
    if tag == "e":                        # enum, e.g. RequestMethod.GET -> "GET"
        reader.u2()                       # enum type
        return pool[reader.u2()]
    if tag == "c":                        # a class, e.g. String.class
        return descriptor_to_type(pool[reader.u2()])
    if tag == "@":                        # an annotation inside another
        return read_annotation(reader, pool)
    if tag == "[":                        # a list of values
        return [read_element_value(reader, pool) for _ in range(reader.u2())]
    raise ValueError(f"Unknown annotation value type: {tag}")


def read_annotation(reader, pool):
    """{"type": "org.springframework...GetMapping", "values": {"value": ["/{id}"]}}"""
    annotation_type = descriptor_to_type(pool[reader.u2()])
    values = {}
    for _ in range(reader.u2()):
        name = pool[reader.u2()]
        values[name] = read_element_value(reader, pool)
    return {"type": annotation_type, "values": values}


def read_attributes(reader, pool):
    """Reads the attributes of a class, field or method and returns only the annotations:

    {"annotations": [...], "param_annotations": [[...], [...], ...], "signature": "..." | None}

    "signature" carries the generics: List<Role> is stored as "Ljava/util/List<Lcom/x/Role;>;".
    """
    result = {"annotations": [], "param_annotations": [], "signature": None}
    for _ in range(reader.u2()):
        name = pool[reader.u2()]
        length = reader.u4()
        if name == "RuntimeVisibleAnnotations":
            result["annotations"] = [read_annotation(reader, pool) for _ in range(reader.u2())]
        elif name == "RuntimeVisibleParameterAnnotations":
            for _ in range(reader.u1()):  # one group of annotations per parameter
                result["param_annotations"].append(
                    [read_annotation(reader, pool) for _ in range(reader.u2())]
                )
        elif name == "Signature":
            result["signature"] = pool[reader.u2()]
        else:
            reader.bytes(length)  # the method code and the like: we do not need it
    return result


def read_class(data):
    """Reads the bytes of a .class and returns:

    {
      "name": "com.pae.bankapp.controller.AccountController",
      "annotations": [{"type": ..., "values": {...}}, ...],
      "fields":  [{"name": "amount", "type": "java.math.BigDecimal", "static": False, "enum": False,
                   "annotations": [...], "signature": None}, ...],
      "methods": [{"name": "deposit", "params": ["java.lang.Long", "com.pae...DepositRequest"],
                   "annotations": [...], "param_annotations": [[...], [...]]}, ...],
    }
    """
    reader = Reader(data)
    if reader.u4() != 0xCAFEBABE:  # every .class starts with these 4 bytes
        raise ValueError("Not a .class file")
    reader.u2()  # minor version
    reader.u2()  # major version
    pool = read_constant_pool(reader)

    reader.u2()  # class modifiers (public, final...)
    this_class = pool[reader.u2()]
    name = pool[this_class[1]].replace("/", ".")
    super_index = reader.u2()  # superclass (0 = none)
    superclass = pool[pool[super_index][1]].replace("/", ".") if super_index else None
    interfaces = []
    for _ in range(reader.u2()):  # interfaces it implements (or extends, if it is an interface)
        interfaces.append(pool[pool[reader.u2()][1]].replace("/", "."))

    fields = []
    for _ in range(reader.u2()):
        access = reader.u2()
        field_name = pool[reader.u2()]
        field_type = descriptor_to_type(pool[reader.u2()])
        attributes = read_attributes(reader, pool)
        fields.append({
            "name": field_name, "type": field_type, "static": bool(access & ACC_STATIC),
            "enum": bool(access & ACC_ENUM),
            "annotations": attributes["annotations"], "signature": attributes["signature"],
        })

    methods = []
    for _ in range(reader.u2()):
        reader.u2()  # modificadores
        method_name = pool[reader.u2()]
        descriptor = pool[reader.u2()]
        attributes = read_attributes(reader, pool)
        methods.append({
            "name": method_name,
            "params": method_parameter_types(descriptor),
            "annotations": attributes["annotations"],
            "param_annotations": attributes["param_annotations"],
        })

    class_annotations = read_attributes(reader, pool)["annotations"]
    return {"name": name, "super": superclass, "interfaces": interfaces, "annotations": class_annotations, "fields": fields, "methods": methods}
