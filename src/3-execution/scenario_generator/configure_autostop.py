import json
import os
import sys
import urllib.request
from pathlib import Path


def read_properties(path):
    data = {}

    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if sep:
            data[key.strip()] = value.strip()

    return data


def main():
    if len(sys.argv) != 2:
        raise SystemExit(
            "Usage: configure_autostop.py steps.properties"
        )

    props = read_properties(sys.argv[1])

    enabled = props["auto_stop_enabled"].lower()
    if enabled not in ("true", "false"):
        raise ValueError("Invalid auto_stop_enabled")

    duration = int(props["max_test_duration"])
    errors = float(props["max_error_percent"])
    p95 = float(props["max_p95_ms"])

    if duration <= 0 or not 0 <= errors <= 100 or p95 <= 0:
        raise ValueError("Invalid safety limits")

    # Adapt short tests so monitoring starts before they end.
    grace = min(60, max(5, duration // 4))
    sustained = min(30, max(5, duration // 6))

    payload = {
        "activa": enabled == "true",
        "gracia": grace,
        "sostenido": sustained,
        "criterios": {
            "errores_servidor": errors,
            "latencia_p95": p95,
        },
    }

    base = os.environ.get(
        "STORM_PARADA_URL",
        "http://localhost:30082"
    ).rstrip("/")

    token = os.environ.get("STORM_PARADA_TOKEN")

    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    with urllib.request.urlopen(base + "/estado", timeout=5) as response:
        state = json.load(response)

    if state.get("prueba_en_marcha"):
        raise RuntimeError(
            "Another JMeter test is active. "
            "Autostop configuration was not changed."
        )

    request = urllib.request.Request(
        base + "/autoparada",
        data=json.dumps(payload).encode(),
        headers=headers,
        method="POST",
    )

    with urllib.request.urlopen(request, timeout=5) as response:
        result = json.load(response)

    actual = result.get("config", {})

    if actual.get("activa") != payload["activa"]:
        raise RuntimeError("Autostop activation mismatch")

    if actual.get("criterios") != payload["criterios"]:
        raise RuntimeError("Autostop criteria mismatch")

    # Readable summary (the stop service answers with Spanish keys)
    print("STORM AUTOSTOP CONFIGURED")
    print(f"  Enabled: {'yes' if actual.get('activa') else 'no'}")
    labels = {"errores_servidor": "server errors (%)", "latencia_p95": "p95 latency (ms)"}
    for name, threshold in (actual.get("criterios") or {}).items():
        print(f"  Stop if {labels.get(name, name)} > {threshold:g}")
    if "gracia" in actual:
        print(f"  Grace period: {actual['gracia']} s")
    if "sostenido" in actual:
        print(f"  Must be sustained for: {actual['sostenido']} s")


if __name__ == "__main__":
    main()
