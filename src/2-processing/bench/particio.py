"""La partició d'un log en dues parts per sessions, amb llavor fixa (banc de fidelitat, encàrrec T-FID).

    from bench.particio import split_file
    split_file("log.jsonl", "entrenament.jsonl", "prova.jsonl", fraction=0.7, seed=0)

Cada sessió va sencera a una part o a l'altra: totes les seves línies van juntes. Cada sessió fa un sorteig
(un número entre 0 i 1 del generador de la llavor); si surt per sota de `fraction`, va a la primera part.
Les peticions sense sessió es reparteixen pel mateix sorteig, però una per una (cada línia fa el seu).

L'ordre del sorteig és fix i no depèn de l'ordre del fitxer: primer les sessions, en ordre alfabètic del
seu identificador, i després les línies sense sessió, en l'ordre en què surten al fitxer. Així, la mateixa
llavor i el mateix log donen sempre la mateixa partició.

Es parteix el fitxer línia a línia (les línies es copien tal qual), i la sessió de cada línia es llegeix amb
`parse_line` del lector de l'equip: el que llegeix main.py. Les línies que `parse_line` no sap llegir (text,
una exportació OTLP sencera en una línia...) compten com a línies sense sessió. Un `sessionId` buit ("") és
una sessió, com a `get_steps`.
"""
from pathlib import Path

import numpy as np

from log_parser.parser import parse_line


def line_sessions(lines):
    """La sessió de cada línia (None si no en té o no es pot llegir)."""
    sessions = []
    for line in lines:
        row = parse_line(line) if line.strip() else None
        session = row.get("session_id") if row else None
        sessions.append(None if session is None else str(session))
    return sessions


def assign(sessions, fraction, seed):
    """True/False per línia: True = primera part. `sessions` és la sessió de cada línia (o None)."""
    rng = np.random.default_rng(seed)
    named = sorted({s for s in sessions if s is not None})
    draws = dict(zip(named, rng.random(len(named))))
    loose = [i for i, s in enumerate(sessions) if s is None]
    loose_draws = dict(zip(loose, rng.random(len(loose))))
    return [bool((draws[s] if s is not None else loose_draws[i]) < fraction) for i, s in enumerate(sessions)]


def split_lines(lines, fraction=0.7, seed=0):
    """(primera, segona, informe): les línies de cada part, en l'ordre del fitxer."""
    if not 0 < fraction < 1:
        raise ValueError(f"la fracció ha de ser entre 0 i 1, no {fraction}")
    sessions = line_sessions(lines)
    sides = assign(sessions, fraction, seed)
    first = [line for line, side in zip(lines, sides) if side]
    second = [line for line, side in zip(lines, sides) if not side]
    named = {s for s in sessions if s is not None}
    first_sessions = {s for s, side in zip(sessions, sides) if s is not None and side}
    report = {
        "fraction": fraction, "seed": seed, "lines": len(lines),
        "lines_first": len(first), "lines_second": len(second),
        "sessions": len(named), "sessions_first": len(first_sessions),
        "sessions_second": len(named) - len(first_sessions),
        "lines_without_session": sum(1 for s in sessions if s is None),
    }
    return first, second, report


def split_file(log, first_path, second_path, fraction=0.7, seed=0):
    """Parteix `log` en dos fitxers nous; torna l'informe de split_lines."""
    lines = Path(log).read_text(encoding="utf-8").splitlines(keepends=True)
    first, second, report = split_lines(lines, fraction, seed)
    Path(first_path).write_text("".join(first), encoding="utf-8")
    Path(second_path).write_text("".join(second), encoding="utf-8")
    return report
