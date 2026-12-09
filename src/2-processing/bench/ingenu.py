"""El pla ingenu: el terra del banc de fidelitat (encàrrec T-FID).

    python -m bench.ingenu --log entrenament.jsonl --output ingenu.jmx [--seed 0] [-- <més arguments de main.py>]

Un .jmx que fa peticions a l'atzar entre els endpoints del log d'entrenament, amb pauses fixes de 2 s. No
sap res de l'ordre de les visites, ni de quines peticions són més freqüents, ni de quant duren les pauses.

Com es fa: s'escriu un log sintètic i se'n fa el pla amb `main.py --sin-ia`, la cadena de l'equip sense cap
millora. Així el pla ingenu fa servir les mateixes peces que els altres dos (inici de sessió, ids de les
rutes, bodies, correlació), i l'única diferència és el que ha après:
- cada sessió sintètica tria cada pas a l'atzar, amb la mateixa probabilitat, entre els endpoints del log i
  «acabar» (que compta com un endpoint més; el primer pas no pot acabar), fins a MAX_STEPS;
- cada pas copia una petició del log d'entrenament d'aquell endpoint, triada a l'atzar (la ruta amb el seu
  id, el body, el codi i l'usuari), perquè els ids i els bodies siguin dels que l'app coneix;
- totes les peticions duren 0 ms i van separades exactament PAUSE_S segons: la pausa apresa és de 2 s.

Els usuaris i la durada no surten d'aquí: l'orquestrador (bench.fidelitat) passa a JMeter els mateixos
usuaris (`-Jvusers`) i la mateixa durada que el pla de STORM.

Les peticions d'inici i de final de sessió (`--session`) no entren al sorteig: main.py les treu del model. Les
que l'orquestrador no compta (`--ignorar`) tampoc.
"""
import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from bench.run import generate_plan, plan_options, session_requests

PAUSE_S = 2.0
MAX_STEPS = 50
SESSIONS = 2000           # prou sessions perquè les transicions apreses siguin gairebé iguals
END = None


def synthetic_rows(df, seed=0, sessions=SESSIONS, exclude=()):
    """Les línies del log sintètic (diccionaris en el format JSON del projecte)."""
    keys = df["method"] + " " + df["endpoint"]
    df = df.assign(key=keys)[~keys.isin(list(exclude))]
    endpoints = sorted(df["key"].unique())
    if not endpoints:
        raise ValueError("el log d'entrenament no té cap petició per sortejar")
    rows_by_key = {key: group.to_dict("records") for key, group in df.groupby("key", sort=True)}
    rng = np.random.default_rng(seed)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    lines = []
    for s in range(sessions):
        moment = start + timedelta(seconds=s * (MAX_STEPS + 1) * PAUSE_S)   # sessions sense solapar-se
        for step in range(MAX_STEPS):
            choices = endpoints if step == 0 else [*endpoints, END]
            pick = choices[rng.integers(len(choices))]
            if pick is END:
                break
            candidates = rows_by_key[pick]
            row = candidates[rng.integers(len(candidates))]
            lines.append({
                "timestamp": moment.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                "timestampKind": "start",
                "sessionId": f"ingenu-{s}",
                "userId": _plain(row.get("user_id")),
                "method": row["method"],
                "endpoint": row["endpoint"],
                "path": row.get("path") if isinstance(row.get("path"), str) else row["endpoint"],
                "status": _plain(row.get("status")),
                "durationMs": 0,
                "body": row.get("body") if isinstance(row.get("body"), dict) else None,
            })
            moment += timedelta(seconds=PAUSE_S)
    return lines, endpoints


def _plain(value):
    """Els números de pandas/numpy a int de Python (i NaN a None), perquè json els escrigui."""
    if value is None or value != value:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return value


def build(log, output, seed=0, extra_args=(), sessions=SESSIONS, exclude=()):
    """Escriu el log sintètic al costat de `output` i en fa el pla; torna el que en diu generate_plan.
    `exclude`: més peticions que no entren al sorteig (a més de les de --session)."""
    from log_parser.parser import parse_logs

    output = Path(output)
    extra_args = list(extra_args)
    df = parse_logs(str(log))
    rows, endpoints = synthetic_rows(df, seed, sessions, [*session_requests(plan_options(extra_args)), *exclude])
    synthetic = output.with_suffix(".log_sintetic.jsonl")
    synthetic.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    plan = generate_plan(["--logs", str(synthetic.resolve()), *extra_args, "--sin-ia"], output)
    plan.update({"synthetic_log": str(synthetic), "endpoints": endpoints, "seed": seed,
                 "pause_s": PAUSE_S, "sessions": sessions})
    return plan


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m bench.ingenu", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--log", required=True, help="log d'entrenament")
    parser.add_argument("--output", required=True, help="el .jmx que s'escriu")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("extra", nargs=argparse.REMAINDER, help="després de --, més arguments de main.py")
    opts = parser.parse_args(argv)
    extra = opts.extra[1:] if opts.extra[:1] == ["--"] else opts.extra
    print(json.dumps(build(opts.log, opts.output, opts.seed, extra), indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
