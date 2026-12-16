"""The fidelity bench (T-FID brief): does the simulation reproduce the behaviour of the log, whatever the log is?

    python -m bench.fidelitat --log L --contra eco|bankapp --runs N --split 0.7 --seed 0 --out DIR \\
        [--plan-args="--session"] [--duration 300] [--sostre 20] [--bankapp-jar app.jar | --bankapp-build]

It is run from src/2-processing. It does this:
1. Splits the log by sessions (bench/particio.py): the `--split` (70 %) to train and the rest to compare.
2. Trains 3 plans with the training part: the NAIVE one (bench/ingenu.py), WITHOUT AI (main.py --sin-ia) and
   WITH AI (main.py by default, STORM with the layer). `--plan-args` is added to all three (e.g. --session).
   `--ignorar` removes from the comparison requests that no plan makes (e.g. a session start that is not
   /api/sessions, if it is run without --session against the echo server).
   All three run with the same users (those of the STORM plan, -Jvusers) and the same duration.
   `--curva-horaria` passes `curva_horaria=1` and `rampup=0` to all three (like the lab's «habitual»
   scenario): only the plan with AI carries the curve, and without this option the shape over time of the
   plan with AI is measured with the constant peak.
3. Runs them `--runs` times against the echo server or against the bankapp, alternating the order (in each run the
   first goes to the end: A B C, B C A, C A B...), and compares the traffic of each run with the part
   no plan has seen.
   - Echo: the instrumented plan (bench.run.instrument) against the echo server, which writes what it receives.
   - Bankapp: the plan as is against a new bankapp in each run; fidelity is computed with the log
     the bankapp itself writes (`<folder>/logs/bankapp.jsonl`), and the % of 2xx of the .jtl is also given.
4. The ceiling: `--sostre` random 50/50 splits (seeds seed, seed+1...), without JMeter; for each
   dimension, the distance between the two halves, with the mean and the interval.
   The PERFECT one: the ceiling at the size of the real comparison (T-FID verifier). The halves have
   many more sessions than a JMeter run, and with few sessions the distances go up by pure
   chance. The perfect one acts as a perfect generator: `--sostre` times, n real sessions of the training
   part, picked at random, against the test part; n = the median of the sessions the plan with AI has
   generated (or `--perfecte-sessions`). The traffic light is measured against the higher of the two.
5. Writes `resum.json`, `execucions.json` and the HTML report (bench/informe_fidelitat.py) to `--out`.

Against the echo server, next to each result the % of non-2xx responses of the original appears, with the note ECO_NOTE.
The ports, from the PORTS range (that of the T-FID workshop). JMeter is called as is: the turn (eines/torn_jmeter.sh) is
set by whoever launches this command.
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
NAMES = {"ingenu": "Naive", "sense_ia": "Without AI", "amb_ia": "With AI", "sostre": "Ceiling",
         "perfecte": "Perfect (n real sessions)"}
HEALTH = "GET /actuator/health"   # the bankapp logs it: it is bench.bankapp's health request, not traffic

ECO_NOTE = ("the echo server is only valid if the original is 2xx; the transitions by code (`status_transitions`) "
            "are not exercised")

PREDICTION = ("Prediction, written before measuring (plan of 04-12, section F): naive → without AI → with AI, "
              "each one closer to the ceiling. That is, in each dimension, the distance of the naive one is the "
              "largest, that of without AI smaller, that of with AI smaller still, and none goes below the ceiling (two "
              "halves of the same log) beyond the noise.")

# The dimensions of the traffic light table: (key, name, path inside the result of a run). 0 = identical.
DIMENSIONS = [
    ("endpoint_js", "Endpoints (JS)", ("fidelity", "endpoint_js")),
    ("sequence_js", "Bigrams (JS)", ("fidelity", "sequence_js")),
    ("first_request_js", "First request (JS)", ("fidelity", "first_request_js")),
    ("visit_types_js", "Visit type (JS)", ("fidelity", "visit_types", "js")),
    ("pauses_ks", "Pauses (KS)", ("fidelity", "pauses", "ks")),
    ("session_length_ks", "Visit length (KS)", ("fidelity", "session_length", "ks")),
    ("session_duration_ks", "Visit duration (KS)", ("fidelity", "session_duration", "ks")),
    ("hourly_js", "Shape over time (JS)", ("fidelity", "hourly_js")),
    ("body_quantiles", "Body quantiles", ("fidelity", "body_quantiles", "mean")),
    ("pct_2xx_gap", "% of 2xx (difference, points)", ("fidelity", "pct_2xx_gap")),
]
# Other figures that are summarised (they are not distances)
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
    """The first free port of the range."""
    for port in ports:
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise RuntimeError(f"no free port between {ports.start} and {ports.stop - 1}")


def plan_vusers(plan):
    """The default users of the .jmx: ${__P(vusers,N)}."""
    text = Path(plan).read_text(encoding="utf-8")
    marker = "${__P(vusers,"
    start = text.index(marker) + len(marker)
    return int(text[start:text.index(")", start)])


def machine():
    """The machine conditions (nothing personal)."""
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
        except Exception:   # noqa: BLE001 — it is only information
            info[package] = None
    return info


def with_gap(result):
    """Adds the difference in % of 2xx (in points) between the generated traffic and the original."""
    fid = result.get("fidelity")
    if fid is not None:
        fid["pct_2xx_gap"] = abs(fid["pct_2xx_generated"] - fid["pct_2xx_original"])
    return result


def ceiling(log, fraction_runs, seed, ignore, folder):
    """The ceiling: `fraction_runs` 50/50 splits, and the fidelity between the two halves of each one."""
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
        print(f"ceiling {i + 1}/{fraction_runs}: done", flush=True)
    a.unlink()
    b.unlink()
    return results


def perfect(train_df, test_df, sessions_n, repeats, seed, ignore, types):
    """The perfect generator: `repeats` times, `sessions_n` real sessions of the training part against the test part."""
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
        instrument(plan, bench_plan)   # always: in a reused folder, the previous one may be from another plan
        fid = fidelity_run(bench_plan, Path(opts.log).resolve(), plan_options(opts.plan_args_list),
                           folder, properties, test_df, port=port_in_range(), visit_types=types,
                           ignore=ignore)
        result = {"fidelity": fid}
    else:
        acceptance = acceptance_run(plan, jar, folder, properties, port=port_in_range())
        log = folder / "logs" / "bankapp.jsonl"
        if not log.exists() or log.stat().st_size == 0:
            raise RuntimeError(f"the bankapp has not written any log to {log}")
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
    parser.add_argument("--log", required=True, help="the log (absolute path or relative to src/2-processing)")
    parser.add_argument("--contra", choices=["eco", "bankapp"], required=True)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--split", type=float, default=0.7, help="the part to train (the rest, to compare)")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--out", required=True)
    parser.add_argument("--plan-args", default="", help="more main.py arguments for the 3 plans, with = (e.g. --plan-args=--session)")
    parser.add_argument("--ignorar", action="append", default=[],
                        help="a request that does not count, e.g. \"POST /api/login\" (it can be repeated). The session start "
                             "and end ones of --session already do not count")
    parser.add_argument("--duration", type=int, default=300, help="seconds of each JMeter run")
    parser.add_argument("--prop", action="append", default=[], help="more JMeter properties, e.g. rampup=10")
    parser.add_argument("--sostre", type=int, default=20,
                        help="how many 50/50 splits for the ceiling, and how many samples for the perfect one (0 = none)")
    parser.add_argument("--perfecte-sessions", type=int,
                        help="sessions of each sample of the perfect one (by default, the median of those of the plan with AI)")
    parser.add_argument("--curva-horaria", action="store_true",
                        help="curva_horaria=1 and rampup=0 for the three plans (the curve of the plan with AI, on)")
    parser.add_argument("--bankapp-jar", help="the bankapp .jar (--contra bankapp)")
    parser.add_argument("--bankapp-build", action="store_true",
                        help="extract the bankapp from origin/develop with git archive and build it (--contra bankapp)")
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
            parser.error("--contra bankapp needs --bankapp-jar or --bankapp-build")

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
            print(f"run {r + 1}/{opts.runs} plan {label}: done", flush=True)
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
    print(f"Results in {out} (resum.json, {html.name})")
    return report


if __name__ == "__main__":
    main()
