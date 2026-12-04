"""El banc de fidelitat (encàrrec T-FID): la simulació reprodueix el comportament del log, sigui quin sigui el log?

    python -m bench.fidelitat --log L --contra eco|bankapp --runs N --split 0.7 --seed 0 --out DIR \\
        [--plan-args="--session"] [--duration 300] [--sostre 20] [--bankapp-jar app.jar | --bankapp-build]

S'executa des de src/2-processing. Fa això:
1. Parteix el log per sessions (bench/particio.py): el `--split` (70 %) per entrenar i la resta per comparar.
2. Entrena 3 plans amb la part d'entrenament: l'INGENU (bench/ingenu.py), SENSE IA (main.py --sin-ia) i
   AMB IA (main.py per defecte, STORM amb la capa). `--plan-args` s'afegeix a tots tres (p. ej. --session).
   `--ignorar` treu de la comparació peticions que cap pla no fa (p. ej. un inici de sessió que no és
   /api/sessions, si es corre sense --session contra l'eco).
   Tots tres corren amb els mateixos usuaris (els del pla de STORM, -Jvusers) i la mateixa durada.
   `--curva-horaria` passa a tots tres `curva_horaria=1` i `rampup=0` (com l'escenari «habitual» del
   laboratori): només el pla amb IA porta la corba, i sense aquesta opció la forma al llarg del temps del
   pla amb IA es mesura amb el pic constant.
3. Els passa `--runs` vegades contra l'eco o contra la bankapp, alternant l'ordre (a cada execució el
   primer passa a l'últim: A B C, B C A, C A B...), i compara el trànsit de cada execució amb la part
   que cap pla no ha vist.
   - Eco: el pla instrumentat (bench.run.instrument) contra el servidor eco, que escriu el que rep.
   - Bankapp: el pla tal qual contra una bankapp nova a cada execució; la fidelitat es calcula amb el log
     que escriu la mateixa bankapp (`<carpeta>/logs/bankapp.jsonl`), i a més se'n dona el % de 2xx del .jtl.
4. El sostre: `--sostre` particions 50/50 a l'atzar (llavors seed, seed+1...), sense JMeter; per a cada
   dimensió, la distància entre les dues meitats, amb la mitjana i l'interval.
   El PERFECTE: el sostre a la mida de la comparació de debò (verificador del T-FID). Les meitats tenen
   moltes més sessions que una execució de JMeter, i amb poques sessions les distàncies pugen per pur
   atzar. El perfecte fa de generador perfecte: `--sostre` vegades, n sessions reals de la part
   d'entrenament, triades a l'atzar, contra la part de prova; n = la mediana de sessions que ha generat el
   pla amb IA (o `--perfecte-sessions`). El semàfor es mesura contra el més alt dels dos.
5. Escriu `resum.json`, `execucions.json` i l'informe HTML (bench/informe_fidelitat.py) a `--out`.

Contra l'eco, al costat de cada resultat surt el % de respostes no 2xx de l'original, amb la nota ECO_NOTE.
Els ports, del rang PORTS (el del taller T-FID). JMeter es crida tal qual: el torn (eines/torn_jmeter.sh) el
posa qui llança aquesta ordre.
"""
import argparse
import json
import os
import platform
import shlex
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from bench import bankapp, ingenu, jmeter, metrics, particio
from bench.run import ROOT, acceptance_run, fidelity_run, generate_plan, instrument, plan_options, scalar, \
    session_requests

PORTS = range(8190, 8200)
LABELS = ("ingenu", "sense_ia", "amb_ia")
NAMES = {"ingenu": "Ingenu", "sense_ia": "Sense IA", "amb_ia": "Amb IA", "sostre": "Sostre",
         "perfecte": "Perfecte (n sessions reals)"}
HEALTH = "GET /actuator/health"   # la bankapp el registra: és la petició de salut de bench.bankapp, no trànsit

ECO_NOTE = ("el eco solo es válido si el original es 2xx; las transiciones por código (`status_transitions`) "
            "no se ejercitan")

PREDICTION = ("Predicció, escrita abans de mesurar (pla del 04-12, secció F): ingenu → sense IA → amb IA, "
              "cada cop més a prop del sostre. És a dir, a cada dimensió, la distància de l'ingenu és la més "
              "gran, la de sense IA més petita, la d'amb IA més petita encara, i cap baixa del sostre (dues "
              "meitats del mateix log) més enllà del soroll.")

# Les dimensions de la taula semàfor: (clau, nom, camí dins del resultat d'una execució). 0 = idèntic.
DIMENSIONS = [
    ("endpoint_js", "Endpoints (JS)", ("fidelity", "endpoint_js")),
    ("sequence_js", "Bigrames (JS)", ("fidelity", "sequence_js")),
    ("first_request_js", "Primera petició (JS)", ("fidelity", "first_request_js")),
    ("visit_types_js", "Tipus de visita (JS)", ("fidelity", "visit_types", "js")),
    ("pauses_ks", "Pauses (KS)", ("fidelity", "pauses", "ks")),
    ("session_length_ks", "Llargada de la visita (KS)", ("fidelity", "session_length", "ks")),
    ("session_duration_ks", "Durada de la visita (KS)", ("fidelity", "session_duration", "ks")),
    ("hourly_js", "Forma al llarg del temps (JS)", ("fidelity", "hourly_js")),
    ("body_quantiles", "Quantils dels bodies", ("fidelity", "body_quantiles", "mean")),
    ("pct_2xx_gap", "% de 2xx (diferència, punts)", ("fidelity", "pct_2xx_gap")),
]
# Altres xifres que es resumeixen (no són distàncies)
EXTRA = [
    ("pauses_wasserstein_s", ("fidelity", "pauses", "wasserstein")),
    ("session_duration_wasserstein_s", ("fidelity", "session_duration", "wasserstein")),
    ("requests_generated", ("fidelity", "requests_generated")),
    ("sessions_generated", ("fidelity", "sessions_generated")),
    ("pct_2xx_generated", ("fidelity", "pct_2xx_generated")),
    ("active_threads_mean", ("fidelity", "active_threads", "mean")),
    ("acceptance_pct_2xx_jtl", ("acceptance", "total")),
]


def port_in_range(ports=PORTS):
    """El primer port lliure del rang."""
    for port in ports:
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise RuntimeError(f"cap port lliure entre {ports.start} i {ports.stop - 1}")


def plan_vusers(plan):
    """Els usuaris per defecte del .jmx: ${__P(vusers,N)}."""
    text = Path(plan).read_text(encoding="utf-8")
    marker = "${__P(vusers,"
    start = text.index(marker) + len(marker)
    return int(text[start:text.index(")", start)])


def machine():
    """Les condicions de la màquina (sense res personal)."""
    info = {"hora_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "sistema": platform.platform(), "cpu": os.cpu_count(), "python": platform.python_version()}
    try:
        info["carrega_1_5_15"] = [round(x, 2) for x in os.getloadavg()]
    except OSError:
        pass
    try:
        batt = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=10).stdout
        info["alimentacio"] = batt.splitlines()[0] if batt else None
    except (OSError, subprocess.SubprocessError):
        info["alimentacio"] = None
    for package in ("numpy", "pandas", "scipy", "scikit-learn"):
        try:
            from importlib.metadata import version
            info[package] = version(package)
        except Exception:   # noqa: BLE001 — només és informació
            info[package] = None
    return info


def with_gap(result):
    """Afegeix la diferència de % de 2xx (en punts) entre el trànsit generat i l'original."""
    fid = result.get("fidelity")
    if fid is not None:
        fid["pct_2xx_gap"] = abs(fid["pct_2xx_generated"] - fid["pct_2xx_original"])
    return result


def ceiling(log, fraction_runs, seed, ignore, folder):
    """El sostre: `fraction_runs` particions 50/50, i la fidelitat entre les dues meitats de cadascuna."""
    from log_parser.parser import parse_logs

    folder.mkdir(parents=True, exist_ok=True)
    results = []
    for i in range(fraction_runs):
        a, b = folder / "meitat_a.jsonl", folder / "meitat_b.jsonl"
        particio.split_file(log, a, b, 0.5, seed + i)
        df_a, df_b = parse_logs(str(a)), parse_logs(str(b))
        types = metrics.VisitTypes(metrics.requests(df_a, ignore))
        results.append(with_gap({"seed": seed + i,
                                 "fidelity": metrics.fidelity(df_a, df_b, None, ignore, types)}))
        print(f"sostre {i + 1}/{fraction_runs}: fet", flush=True)
    a.unlink()
    b.unlink()
    return results


def perfect(train_df, test_df, sessions_n, repeats, seed, ignore, types):
    """El generador perfecte: `repeats` vegades, `sessions_n` sessions reals de l'entrenament contra la prova."""
    import numpy as np

    train = metrics.requests(train_df, ignore).dropna(subset=["session_id"])
    ids = sorted(train["session_id"].astype(str).unique())
    if not ids or sessions_n < 1:
        return []
    results = []
    for i in range(repeats):
        rng = np.random.default_rng(seed + i)
        chosen = set(rng.choice(ids, size=min(sessions_n, len(ids)), replace=False))
        sample = train[train["session_id"].astype(str).isin(chosen)]
        results.append(with_gap({"seed": seed + i, "sessions": len(chosen),
                                 "fidelity": metrics.fidelity(test_df, sample, None, ignore, types)}))
    return results


def summarize(results):
    return {key: metrics.confidence_interval([scalar(r, path) for r in results])
            for key, _, path in DIMENSIONS} | \
           {key: metrics.confidence_interval([scalar(r, path) for r in results]) for key, path in EXTRA}


def build_plans(train, out, extra, seed, exclude=()):
    plans = {"ingenu": ingenu.build(train, out / "pla_ingenu.jmx", seed, extra, exclude=exclude)}
    plans["sense_ia"] = generate_plan(["--logs", str(train), *extra, "--sin-ia"], out / "pla_sense_ia.jmx")
    plans["amb_ia"] = generate_plan(["--logs", str(train), *extra], out / "pla_amb_ia.jmx")
    for label in LABELS:
        plans[label]["jmx"] = str(out / f"pla_{label}.jmx")
        plans[label]["vusers_del_pla"] = plan_vusers(out / f"pla_{label}.jmx")
    return plans


def one_run(label, plans, opts, out, r, properties, test_df, ignore, types, jar):
    from log_parser.parser import parse_logs

    folder = out / f"exec_{r + 1}" / label
    plan = Path(plans[label]["jmx"])
    if opts.contra == "eco":
        bench_plan = plan.with_name(plan.stem + "_banc.jmx")
        instrument(plan, bench_plan)   # sempre: en una carpeta reaprofitada, el d'abans pot ser d'un altre pla
        fid = fidelity_run(bench_plan, Path(opts.log).resolve(), plan_options(opts.plan_args_list),
                           folder, properties, test_df, port=port_in_range(), visit_types=types,
                           ignore=ignore)
        result = {"fidelity": fid}
    else:
        acceptance = acceptance_run(plan, jar, folder, properties, port=port_in_range())
        log = folder / "logs" / "bankapp.jsonl"
        if not log.exists() or log.stat().st_size == 0:
            raise RuntimeError(f"la bankapp no ha escrit cap log a {log}")
        generated = parse_logs(str(log))
        jtl = jmeter.read_jtl(folder / "acceptacio.jtl")
        result = {"fidelity": metrics.fidelity(test_df, generated, jtl, ignore, types),
                  "acceptance": acceptance}
        received = generated
    if opts.contra == "eco":
        received = parse_logs(str(folder / "rebut.jsonl"))
    result["profile"] = metrics.profile(received, result["fidelity"]["hourly_bins"], ignore)
    return with_gap(result)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m bench.fidelitat", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--log", required=True, help="el log (camí absolut o relatiu a src/2-processing)")
    parser.add_argument("--contra", choices=["eco", "bankapp"], required=True)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--split", type=float, default=0.7, help="la part per entrenar (la resta, per comparar)")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--out", required=True)
    parser.add_argument("--plan-args", default="", help="més arguments de main.py per als 3 plans, amb = (p. ej. --plan-args=--session)")
    parser.add_argument("--ignorar", action="append", default=[],
                        help="una petició que no compta, p. ej. \"POST /api/login\" (es pot repetir). Les d'inici i "
                             "final de sessió de --session ja no compten")
    parser.add_argument("--duration", type=int, default=300, help="segons de cada execució de JMeter")
    parser.add_argument("--prop", action="append", default=[], help="més propietats de JMeter, p. ej. rampup=10")
    parser.add_argument("--sostre", type=int, default=20,
                        help="quantes particions 50/50 per al sostre, i quantes mostres per al perfecte (0 = cap)")
    parser.add_argument("--perfecte-sessions", type=int,
                        help="sessions de cada mostra del perfecte (per defecte, la mediana de les del pla amb IA)")
    parser.add_argument("--curva-horaria", action="store_true",
                        help="curva_horaria=1 i rampup=0 per als tres plans (la corba del pla amb IA, encesa)")
    parser.add_argument("--bankapp-jar", help="el .jar de la bankapp (--contra bankapp)")
    parser.add_argument("--bankapp-build", action="store_true",
                        help="treure la bankapp d'origin/develop amb git archive i compilar-la (--contra bankapp)")
    opts = parser.parse_args(argv)
    opts.plan_args_list = shlex.split(opts.plan_args)
    log = Path(opts.log) if Path(opts.log).is_absolute() else ROOT / opts.log
    opts.log = str(log)
    out = Path(opts.out).resolve()
    out.mkdir(parents=True, exist_ok=True)

    jar = None
    if opts.contra == "bankapp":
        if opts.bankapp_jar:
            jar = Path(opts.bankapp_jar).resolve()
        elif opts.bankapp_build:
            directory, _ = bankapp.extract(out)
            jar = bankapp.build(directory)
        else:
            parser.error("--contra bankapp necessita --bankapp-jar o --bankapp-build")

    from log_parser.parser import parse_logs

    started = time.time()
    report = {"started": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "command": "python -m bench.fidelitat " + shlex.join(argv if argv is not None else sys.argv[1:]),
              "log": opts.log, "contra": opts.contra, "runs": opts.runs, "split": opts.split, "seed": opts.seed,
              "plan_args": opts.plan_args_list, "duration_s": opts.duration, "prediction": PREDICTION,
              "curva_horaria": opts.curva_horaria,
              "machine_start": machine(), "names": NAMES,
              "dimensions": [[key, name] for key, name, _ in DIMENSIONS]}

    train, test = out / "entrenament.jsonl", out / "prova.jsonl"
    report["partition"] = particio.split_file(log, train, test, opts.split, opts.seed)
    ignore = session_requests(plan_options(opts.plan_args_list)) + opts.ignorar
    if opts.contra == "bankapp":
        ignore.append(HEALTH)
    test_df = parse_logs(str(test))
    full_df = parse_logs(str(log))
    report["original"] = {"pct_2xx_prova": metrics.pct_2xx(test_df), "pct_2xx_log": metrics.pct_2xx(full_df),
                          "pct_no_2xx_log": 100 - metrics.pct_2xx(full_df), "ignored": ignore}
    if opts.contra == "eco":
        report["original"]["eco_note"] = ECO_NOTE
    types = metrics.VisitTypes(metrics.requests(test_df, ignore))

    plans = build_plans(train, out, opts.plan_args_list, opts.seed, opts.ignorar)
    vusers = plans["amb_ia"]["vusers_del_pla"]
    properties = {"vusers": vusers, "duration": opts.duration,
                  **({"curva_horaria": 1, "rampup": 0} if opts.curva_horaria else {}),
                  **dict(p.split("=", 1) for p in opts.prop)}
    report["plans"], report["properties"] = plans, properties
    if jar:
        report["bankapp_jar"] = str(jar)

    runs = []
    for r in range(opts.runs):
        order = list(LABELS[r % len(LABELS):] + LABELS[:r % len(LABELS)])
        results = {"order": order}
        for label in order:
            results[label] = one_run(label, plans, opts, out, r, properties, test_df, ignore, types, jar)
            print(f"execució {r + 1}/{opts.runs} pla {label}: fet", flush=True)
        runs.append(results)
        (out / "execucions.json").write_text(json.dumps(runs, indent=1, default=str), encoding="utf-8")

    sostre = ceiling(log, opts.sostre, opts.seed, ignore, out / "sostre") if opts.sostre else []
    report["summary"] = {label: summarize([run[label] for run in runs]) for label in LABELS}
    if sostre:
        report["summary"]["sostre"] = summarize(sostre)
    report["sostre_runs"] = len(sostre)
    generated = sorted(run["amb_ia"]["fidelity"]["sessions_generated"] for run in runs)
    sessions_n = opts.perfecte_sessions or (generated[len(generated) // 2] if generated else 0)
    perfecte = perfect(parse_logs(str(train)), test_df, sessions_n, opts.sostre, opts.seed, ignore, types)
    if perfecte:
        report["summary"]["perfecte"] = summarize(perfecte)
    report["perfecte"] = {"sessions": sessions_n, "runs": len(perfecte)}
    hourly_bins = runs[0]["amb_ia"]["fidelity"]["hourly_bins"] if runs else 1
    report["profiles"] = {"original": metrics.profile(test_df, hourly_bins, ignore),
                          **{label: runs[0][label]["profile"] for label in LABELS if runs}}
    report["visit_types"] = {label: runs[0][label]["fidelity"]["visit_types"] for label in LABELS if runs}
    report["body_quantiles"] = {label: runs[0][label]["fidelity"]["body_quantiles"] for label in LABELS if runs}
    report["machine_end"] = machine()
    report["elapsed_s"] = round(time.time() - started)
    (out / "resum.json").write_text(json.dumps(report, indent=1, default=str, ensure_ascii=False),
                                    encoding="utf-8")

    from bench import informe_fidelitat
    html = informe_fidelitat.write(report, out / "informe_fidelitat.html")
    print(f"Resultats a {out} (resum.json, {html.name})")
    return report


if __name__ == "__main__":
    main()
