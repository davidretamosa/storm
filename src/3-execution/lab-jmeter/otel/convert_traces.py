import json
from pathlib import Path

source = Path("resultados/otel/traces.json")
destination = Path("resultados/otel/realworld-otel.jsonl")

count = 0

with source.open(encoding="utf-8") as entrada, \
     destination.open("w", encoding="utf-8") as salida:

    for line in entrada:
        if not line.strip():
            continue

        data = json.loads(line)

        for resource in data.get("resourceSpans", []):
            for scope in resource.get("scopeSpans", []):
                for span in scope.get("spans", []):

                    # Solo procesamos peticiones HTTP recibidas por la aplicación.
                    if span.get("kind") not in (2, "SPAN_KIND_SERVER"):
                        continue

                    # Convertimos los atributos OTLP a un diccionario sencillo.
                    attributes = {}

                    for item in span.get("attributes", []):
                        value = item.get("value", {})

                        if "stringValue" in value:
                            attributes[item["key"]] = value["stringValue"]
                        elif "intValue" in value:
                            attributes[item["key"]] = int(value["intValue"])
                        elif "boolValue" in value:
                            attributes[item["key"]] = value["boolValue"]

                    # Solo guardamos spans HTTP que el parser pueda interpretar.
                    if not attributes.get("http.request.method"):
                        continue

                    if not (
                        attributes.get("http.route")
                        or attributes.get("url.path")
                    ):
                        continue

                    record = {
                        "startTimeUnixNano": span.get("startTimeUnixNano"),
                        "spanId": span.get("spanId"),
                        "attributes": attributes
                    }

                    salida.write(json.dumps(record) + "\n")
                    count += 1

print(f"Peticiones HTTP convertidas: {count}")
print(f"Archivo generado: {destination}")
