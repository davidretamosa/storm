"""R JMeter runs with a plan (or two, paired) and their metrics with a confidence interval.

    python -m bench --log samples/access_sample.log --runs 5 --out sortida/ \\
        --plan "--logs samples/access_sample.log" [--vs "--logs samples/access_sample.log <improvement flag>"] \\
        [--acceptance --bankapp-jar bankapp.jar | --acceptance --bankapp-build] [--prop duration=60]

It is run from src/2-processing. Each plan is generated with `python main.py <arguments>` in a subprocess with
PYTHONHASHSEED=0 and the working directory at src/2-processing.
- Fidelity: JMeter against the echo server with an instrumented copy of the plan (header X-Storm-Bench =
  thread-iteration, to know which session each request belongs to); the received traffic is compared with --log. With
  --session, the session start and end (POST <session-endpoint> and DELETE <session-endpoint>/{id}) do not
  count: the main.py model does not contain them.
- Acceptance: JMeter with the plan as is against a bankapp freshly started for each run.
- With --vs, the runs are paired and alternated (A B, B A, A B...) and the difference B - A of each pair
  is given with its confidence interval. JMeter's randomness cannot be fixed: that is why R >= 5.
"""
import argparse
import hashlib
import json
import os
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

from bench import bankapp, jmeter, jmx, metrics
from bench.echo_server import BENCH_HEADER

ROOT = Path(__file__).resolve().parents[1]   # src/2-processing

# The figures summarised with a confidence interval: (name, path inside the result)
SCALARS = [
    ("endpoint_js", ("fidelity", "endpoint_js")),
    ("hourly_js", ("fidelity", "hourly_js")),
    ("sequence_js", ("fidelity", "sequence_js")),
    ("pauses_wasserstein_s", ("fidelity", "pauses", "wasserstein")),
    ("pauses_ks", ("fidelity", "pauses", "ks")),
    ("session_length_wasserstein", ("fidelity", "session_length", "wasserstein")),
    ("session_length_ks", ("fidelity", "session_length", "ks")),
    ("session_duration_wasserstein_s", ("fidelity", "session_duration", "wasserstein")),
    ("session_duration_median_generated_s", ("fidelity", "session_duration", "median_generated")),
    ("sessions_generated", ("fidelity", "sessions_generated")),
    ("requests_generated", ("fidelity", "requests_generated")),
    ("concurrent_sessions_generated_mean", ("fidelity", "concurrency_generated", "mean")),
    ("active_threads_mean", ("fidelity", "active_threads", "mean")),
    ("active_threads_peak", ("fidelity", "active_threads", "peak")),
    ("acceptance_pct_2xx", ("acceptance", "total")),
]


def generate_plan(plan_args, output):
    env = {**os.environ, "PYTHONHASHSEED": "0"}
    command = [sys.executable, "main.py", *plan_args, "--output", str(output)]
    result = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"the plan could not be generated: {result.stderr}")
    return {"command": f"PYTHONHASHSEED=0 python main.py {shlex.join(plan_args)} --output {output.name}",
            "sha256": hashlib.sha256(output.read_bytes()).hexdigest()}


def instrument(plan, output):
    """Copy of the plan with a header that says which session each request belongs to (JMeter thread-iteration).

    Only for the echo server: it changes neither the route nor the pauses. Standard element (HeaderManager).
    """
    tree = jmx.read(plan)
    root = tree.getroot()
    thread_group = root.find(".//ThreadGroup")
    children = jmx.child_tree(root, thread_group)
    manager = ET.Element("HeaderManager", {"guiclass": "HeaderPanel", "testclass": "HeaderManager",
                                            "testname": "STORM bench: session"})
    headers = ET.SubElement(manager, "collectionProp", {"name": "HeaderManager.headers"})
    header = ET.SubElement(headers, "elementProp", {"name": "", "elementType": "Header"})
    header.append(jmx.string_prop("Header.name", BENCH_HEADER))
    header.append(jmx.string_prop("Header.value", "${__threadNum}-${__groovy(vars.getIteration())}"))
    children.insert(0, manager)
    children.insert(1, ET.Element("hashTree"))
    jmx.write(tree, output)


def plan_options(plan_args):
    """Of what is passed to main.py, what the bench needs to know: --jar, --session and its endpoint."""
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--jar")
    parser.add_argument("--session", action="store_true")
    parser.add_argument("--session-endpoint", default="/api/sessions")
    opts, _ = parser.parse_known_args(plan_args)
    return opts


def session_requests(options):
    """The session start and end requests, which do not count for fidelity (outside the model)."""
    if not options.session:
        return []
    return [f"POST {options.session_endpoint}", f"DELETE {options.session_endpoint}/{{id}}"]


def _stop(server, timeout=10):
    """Stops the echo server. First SIGINT (clean exit); if it does not quit, SIGTERM and finally SIGKILL.
    Needed because a process launched in the background (`&`) from a non-interactive shell, as JMeter's
    turn does, inherits SIGINT ignored and never receives it."""
    for send in (lambda: server.send_signal(signal.SIGINT), server.terminate, server.kill):
        send()
        try:
            server.wait(timeout=timeout)
            return
        except subprocess.TimeoutExpired:
            continue


def fidelity_run(plan, log, options, folder, properties, original_df, port=None, visit_types=None, ignore=None):
    """JMeter against the echo server and the fidelity of what it has received. `port`: otherwise, a free one.
    `ignore`: the requests that do not count; if not given, the session start and end ones (--session)."""
    from log_parser.parser import parse_logs

    folder.mkdir(parents=True, exist_ok=True)
    port = port or bankapp.free_port()
    received = folder / "rebut.jsonl"
    command = [sys.executable, "-m", "bench.echo_server", "--out", str(received), "--port", str(port),
               "--logs", str(log)]
    if options.jar:
        command += ["--jar", options.jar]
    if options.session:
        command.append("--require-session")
    with open(folder / "servidor.out", "w", encoding="utf-8") as out:
        server = subprocess.Popen(command, cwd=ROOT, stdout=out, stderr=subprocess.STDOUT)
        try:
            _wait_for_port(port, server)
            code, output = jmeter.run(plan, folder / "fidelitat.jtl", folder / "jmeter.log",
                                      {"host": "127.0.0.1", "port": port, **properties})
        finally:
            _stop(server)
    (folder / "jmeter.out").write_text(output, encoding="utf-8")
    if code != 0:
        raise RuntimeError(f"JMeter has finished with {code} (see {folder / 'jmeter.out'})")
    ignore = session_requests(options) if ignore is None else ignore
    jtl = jmeter.read_jtl(folder / "fidelitat.jtl")
    return metrics.fidelity(original_df, parse_logs(str(received)), jtl, ignore, visit_types)


def acceptance_run(plan, jar, folder, properties, port=None):
    """JMeter against a new bankapp. The bankapp writes its log to folder/logs/bankapp.jsonl."""
    folder.mkdir(parents=True, exist_ok=True)
    with bankapp.Bankapp(jar, folder / "bankapp.out", port=port) as app:
        code, output = jmeter.run(plan, folder / "acceptacio.jtl", folder / "jmeter.log",
                                  {"host": "127.0.0.1", "port": app.port, **properties})
    (folder / "jmeter.out").write_text(output, encoding="utf-8")
    if code != 0:
        raise RuntimeError(f"JMeter has finished with {code} (see {folder / 'jmeter.out'})")
    return metrics.acceptance(jmeter.read_jtl(folder / "acceptacio.jtl"))


def _wait_for_port(port, process, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if process.poll() is not None:
            raise RuntimeError("the echo server stopped while starting")
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.2)
    raise RuntimeError("the echo server has not started")


def scalar(result, path):
    value = result
    for key in path:
        if not isinstance(value, dict) or key not in value:
            return float("nan")
        value = value[key]
    return value


def summarize(runs, labels):
    summary = {label: {name: metrics.confidence_interval([scalar(r[label], path) for r in runs])
                       for name, path in SCALARS} for label in labels}
    if len(labels) == 2:
        a, b = labels
        summary["paired_difference"] = {
            name: metrics.confidence_interval([scalar(r[b], path) - scalar(r[a], path) for r in runs])
            for name, path in SCALARS}
    return summary


def markdown(report):
    lines = [f"# STORM bench · {report['started']}", "", f"- log: `{report['log']}`",
             f"- runs: {report['runs']}", f"- JMeter properties: `{report['properties']}`", ""]
    for label, plan in report["plans"].items():
        lines.append(f"- plan **{label}**: `{plan['command']}` · sha256 `{plan['sha256']}`")
    lines += ["", "| metric | " + " | ".join(report["summary"]) + " |",
              "|---|" + "---|" * len(report["summary"])]
    for name, _ in SCALARS:
        cells = []
        for block in report["summary"].values():
            ci = block[name]
            cells.append("—" if ci["n"] == 0 else f"{ci['mean']:.4g} [{ci['low']:.4g}, {ci['high']:.4g}]")
        lines.append(f"| {name} | " + " | ".join(cells) + " |")
    lines += ["", "Mean [95 % confidence interval]. Distances: 0 = identical to the log."]
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m bench", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--log", required=True, help="original log against which fidelity is measured")
    parser.add_argument("--plan", required=True, help="main.py arguments for plan A (in quotes)")
    parser.add_argument("--vs", help="main.py arguments for plan B, to compare it paired with A")
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--out", help="results folder (by default, a temporary one)")
    parser.add_argument("--no-fidelity", action="store_true", help="do not measure fidelity")
    parser.add_argument("--acceptance", action="store_true", help="measure acceptance against the bankapp")
    parser.add_argument("--bankapp-jar", help="already built bankapp .jar")
    parser.add_argument("--bankapp-build", action="store_true",
                        help="extract the bankapp from origin/develop with git archive and build it")
    parser.add_argument("--prop", action="append", default=[], help="JMeter property, e.g. duration=60")
    opts = parser.parse_args(argv)

    out = Path(opts.out or tempfile.mkdtemp(prefix="storm-bench-")).resolve()
    out.mkdir(parents=True, exist_ok=True)
    properties = dict(p.split("=", 1) for p in opts.prop)
    plans_args = {"A": shlex.split(opts.plan)}
    if opts.vs:
        plans_args["B"] = shlex.split(opts.vs)
    labels = list(plans_args)

    report = {"started": datetime.now(timezone.utc).isoformat(timespec="seconds"), "log": opts.log,
              "runs": opts.runs, "properties": properties, "plans": {}, "bankapp": None}
    plans, bench_plans, options = {}, {}, {}
    for label, args in plans_args.items():
        plans[label] = out / f"pla_{label}.jmx"
        report["plans"][label] = generate_plan(args, plans[label])
        bench_plans[label] = out / f"pla_{label}_banc.jmx"
        instrument(plans[label], bench_plans[label])
        options[label] = plan_options(args)

    # absolute: the bankapp is started with the working directory at its results folder
    jar = Path(opts.bankapp_jar).resolve() if opts.bankapp_jar else None
    if opts.acceptance and not jar:
        if not opts.bankapp_build:
            parser.error("--acceptance needs --bankapp-jar or --bankapp-build")
        directory, commit = bankapp.extract(out)
        jar = bankapp.build(directory)
        report["bankapp"] = {"ref": "origin/develop", "commit": commit}
    if opts.acceptance:
        report["bankapp"] = {**(report["bankapp"] or {}), "jar": str(jar)}

    from log_parser.parser import parse_logs
    original_df = parse_logs(str(ROOT / opts.log) if not Path(opts.log).is_absolute() else opts.log)

    runs = []
    for r in range(opts.runs):
        order = labels if r % 2 == 0 else list(reversed(labels))   # alternated: A B, B A, ...
        results = {}
        for label in order:
            folder = out / f"exec_{r + 1}" / label
            result = {}
            if not opts.no_fidelity:
                result["fidelity"] = fidelity_run(bench_plans[label], ROOT / opts.log, options[label],
                                                  folder / "fidelitat", properties, original_df)
            if opts.acceptance:
                result["acceptance"] = acceptance_run(plans[label], jar, folder / "acceptacio", properties)
            results[label] = result
            print(f"run {r + 1}/{opts.runs} plan {label}: done", flush=True)
        runs.append(results)
        (out / "execucions.json").write_text(json.dumps(runs, indent=1, default=str), encoding="utf-8")

    report["summary"] = summarize(runs, labels)
    (out / "resum.json").write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    (out / "resum.md").write_text(markdown(report), encoding="utf-8")
    print(markdown(report))
    print(f"Results in {out}")
    return report
