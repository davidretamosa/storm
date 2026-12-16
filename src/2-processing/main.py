"""2-processing orchestrator: logs and/or .jar -> traffic model -> .jmx plan.

Usage (from src/2-processing):
    python main.py --logs samples/access_sample.log                                  # logs only
    python main.py --jar samples/demo-bankapp.jar                                    # .jar only (app without logs)
    python main.py --logs samples/access_sample.log --jar samples/demo-bankapp.jar   # combined
    python main.py --logs logs/access.log --output output/plan.jmx --host bankapp --port 8080
"""
import argparse
import sys

import numpy as np

from jar_parser.parser import compare_with_logs, parse_jar, read_jar_classes
from jmx_generator.generator import generate_jmx
from log_parser.mapeo import MapaError
from log_parser.universal import (LecturaError, add_to_side_file, describe_improvements, describe_reading,
                                  empty_error, few_warning, improvements_report, no_states_error,
                                  read_logs_report)
from traffic_model.body_rules import hide_unique_values, learn_body_rules
from traffic_model.correlation import build_correlation, strip_own_ids, unlinked_params
from traffic_model.habitual import concurrency_curve, write_side_file
from traffic_model.dto_bodies import add_dto_bodies
from traffic_model.markov import build_markov_model
from traffic_model.payloads import build_body_models, build_path_params, build_query_params
from traffic_model.scaling import predict_traffic_scale
from traffic_model.session import build_session_config, remove_session_requests
from traffic_model.sesiones import describe_inference, infer_sessions
from traffic_model.think_time import add_default_pauses, build_think_times
from traffic_model.visit_groups import build_group_models, describe, describe_models, find_visit_groups
from traffic_model.headers import build_header_models


def pause_range(text):
    """'1-3' (seconds) -> [1000, 1500, 2000, 2500, 3000] (milliseconds); '0-0' -> [0]."""
    low, high = (float(x) for x in text.split("-"))
    if low == high:
        return [int(low * 1000)]
    return [int(round(v)) for v in np.linspace(low * 1000, high * 1000, 5)]
    # gives 5 numbers evenly spread between low and high, and JMeter picks one at random for each pause

def resolve_ai_flags(opts) -> None:
    """Sets each AI layer improvement to True or False (D-8, Addenda 5).

    1. If the option was passed explicitly (--x or --no-x), it stays that way.
    2. Otherwise, with --sin-ia, False.
    3. Otherwise, True, except bodies without --logs: with the .jar alone they make the plan worse.
    """
    for name in ("habitual_traffic", "visit_groups", "realistic_bodies"):
        if getattr(opts, name) is not None:
            continue
        if opts.sin_ia:
            setattr(opts, name, False)
        elif name == "realistic_bodies" and not opts.logs:
            setattr(opts, name, False)
        else:
            setattr(opts, name, True)


def ai_summary(opts) -> str:
    """The summary line with the state of the AI layer."""
    yes_no = lambda on: "yes" if on else "no"
    return (f"AI layer: groups {yes_no(opts.visit_groups)}, bodies {yes_no(opts.realistic_bodies)}, "
            f"habitual {yes_no(opts.habitual_traffic)}, sessions {yes_no(opts.inferir_sesiones)}")


def main() -> None:
    args = argparse.ArgumentParser(description="Generates a JMeter plan from logs and/or the application's .jar.")
    args.add_argument("--logs", help="the application's access.log (how people use it)")
    args.add_argument("--jar", help="the application's .jar (which endpoints and bodies exist)")
    args.add_argument("--output", default="output/generated_scenario.jmx", help="path of the generated .jmx")
    args.add_argument("--host", default="localhost", help="host of the target application")
    args.add_argument("--port", type=int, default=8080, help="port of the target application")
    args.add_argument("--jar-weight", type=float, default=1,
                      help="how much the .jar weighs when mixed with the logs: 1 = like one more session")
    args.add_argument("--default-pause", default="1-3",
                      help="pause (s) when there is no data in the logs, e.g. 1-3; 0-0 = no pause")
    args.add_argument("--min-probability", type=float, default=0.0, help="drops less likely transitions")
    args.add_argument("--max-steps", type=int, default=50, help="maximum requests per simulated session")
    args.add_argument("--session", action="store_true",
                      help="the app requires logging in (POST /api/sessions + X-Session-Id header), like the bank one")
    args.add_argument("--session-endpoint", default="/api/sessions",
                      help="path of the POST that logs in, if it is not /api/sessions")
    args.add_argument("--session-users",
                      help="users to log in with, e.g. 1,2,3 (by default, the ones in the logs)")
    args.add_argument(
        "--allowed-headers",
        default="",
        help="Allowed HTTP headers, comma-separated"
    )
    args.add_argument("--habitual-traffic", action=argparse.BooleanOptionalAction, default=None,
                      help="usual traffic (AI layer): the {id}s of the paths only from 2xx responses, "
                           "the <plan>.jmx.ai.json file (p50/p95 durations, 4xx/5xx errors and hourly curve) "
                           "and the hourly curve in the plan, off unless -Jcurva_horaria=1. "
                           "Default: yes; turned off with --no-habitual-traffic or --sin-ia")
    args.add_argument("--visit-groups", action=argparse.BooleanOptionalAction, default=None,
                      help="groups the log sessions into visit types and builds a model for each one. "
                           "Default: yes; turned off with --no-visit-groups or --sin-ia")
    args.add_argument("--realistic-bodies", action=argparse.BooleanOptionalAction, default=None,
                      help="realistic JSON bodies (AI layer): the body model comes only from 2xx requests; "
                           "with --jar, the requests without fields in the logs come from the DTO; "
                           "it learns quantiles, different fields and unique fields, "
                           "and JMeter fixes each body right before sending it. "
                           "Default: yes with --logs, no with the .jar alone; turned off with --no-realistic-bodies or --sin-ia")
    # IA-07 is separate from resolve_ai_flags: off by default (D-8, Addenda 6)
    args.add_argument("--inferir-sesiones", action=argparse.BooleanOptionalAction, default=False,
                      help="inferred sessions (AI layer): log requests without a sessionId get "
                           "one session per user (or per client_ip + user_agent), cut after 30 min without "
                           "requests or at each login (--session-endpoint). Those that already have a session do not change. "
                           "Default: no (D-8, Addenda 6): on the fidelity bench with the log without sessions (v2) "
                           "it makes the plan worse (hourly shape 0.207 against 0.173 without it; bodies 0.252 against 0.109; "
                           "17 sessions against 86). Turned on with --inferir-sesiones, also with --sin-ia")
    args.add_argument("--sin-ia", action="store_true",
                      help="turns off the AI layer improvements: the team's plan, byte for byte. "
                           "Default: no. An explicitly requested improvement (e.g. --visit-groups) wins over --sin-ia")
    # T-L: universal reader (off by default, outside resolve_ai_flags: --sin-ia does not touch it)
    args.add_argument("--lector-universal", action=argparse.BooleanOptionalAction, default=False,
                      help="detects the log format and also reads text access logs (Apache, Nginx, Tomcat) "
                           "and CSV with a header. Default: no (it reads as always: the team's JSON and OTel)")
    args.add_argument("--mapa-campos",
                      help=".yaml or .json file that says which log field is each piece of data, for an "
                           "unknown format (example: samples/mapa_campos_ejemplo.yaml); implies --lector-universal")
    opts = args.parse_args()
    resolve_ai_flags(opts)

    if not opts.logs and not opts.jar:
        args.error("--logs, --jar or both are needed")
    # Git Bash turns "/api/..." into "C:/Program Files/Git/api/...": undo it
    if ":" in opts.session_endpoint and "/api/" in opts.session_endpoint:
        opts.session_endpoint = opts.session_endpoint[opts.session_endpoint.index("/api/"):]

    print("--- 1. READING ---")
    df_logs = None
    lectura = None
    if opts.logs:
        # T-L: reading through log_parser/universal.py, with diagnostics; never an empty plan in silence
        try:
            df_logs, lectura = read_logs_report(opts.logs, opts.lector_universal, opts.mapa_campos)
        except MapaError as error:
            print(f"ERROR in --mapa-campos: {error}", file=sys.stderr)
            sys.exit(2)
        except LecturaError as error:
            print(error, file=sys.stderr)
            sys.exit(2)
        if lectura["peticiones"] == 0:
            print(empty_error(lectura), file=sys.stderr)
            sys.exit(2)
        # AI layer (IA-07): sessions for the requests that come in the log without a sessionId
        if opts.inferir_sesiones:
            df_logs, inferred = infer_sessions(df_logs, login_endpoints=[opts.session_endpoint])
            print(f"Inferred sessions: {describe_inference(inferred)}")
        print(f"Logs: {len(df_logs)} requests, {df_logs['session_id'].nunique()} sessions.")
        for line in describe_reading(lectura):
            print(line)
        warning = few_warning(lectura)
        if warning:
            print(warning)

    endpoints = None
    if opts.jar:
        endpoints = parse_jar(opts.jar)
        print(f".jar: {len(endpoints)} endpoints.")

    if df_logs is not None and endpoints is not None:
        coverage = compare_with_logs(endpoints, df_logs)
        for request in coverage["never_used"]:
            print(f"  - Never used in the logs (will be tested a little, from the .jar): {request}")
        for request in coverage["unknown"]:
            print(f"  - In the logs but not in the .jar: {request}")

    # The log as read, with the session requests: durations and errors for --habitual-traffic
    df_read = df_logs
    # If the app requires logging in, JMeter will do it at the start of each session:
    # the session requests are not part of the model
    session = None
    if opts.session:
        users = [int(u) for u in opts.session_users.split(",")] if opts.session_users else None
        session = build_session_config(opts.session_endpoint, df_logs, users)
        df_logs, endpoints = remove_session_requests(df_logs, endpoints, opts.session_endpoint)
        print(f"Login: POST {opts.session_endpoint} with userId in "
              f"{[u for u, _ in session['users']]}; header {session['header']}.")

    print("--- 2. TRAFFIC MODELLING ---")
    model = build_markov_model(df_logs, opts.min_probability, opts.max_steps,
                               endpoints=endpoints, jar_weight=opts.jar_weight)
    # T-L: never an empty plan in silence, not even when there is nothing left to model
    if lectura is not None and not model["states"]:
        print(no_states_error(lectura), file=sys.stderr)
        sys.exit(2)
    think_times = add_default_pauses(build_think_times(df_logs), model, pause_range(opts.default_pause))
    visit_groups = None
    report = None
    if opts.visit_groups:
        chain = {"min_probability": opts.min_probability, "endpoints": endpoints, "jar_weight": opts.jar_weight}
        groups, report = find_visit_groups(df_logs, chain)
        print(f"Visit groups: {describe(report)}")
        if len(set(groups.values())) > 1:
            visit_groups = build_group_models(df_logs, groups, model, chain, pause_range(opts.default_pause))
            print(f"  {describe_models(visit_groups)}")
    path_params = build_path_params(df_logs, only_2xx=opts.habitual_traffic)
    query_params = build_query_params(df_logs)
    allowed_headers = [
        name.strip().lower()
        for name in opts.allowed_headers.split(",")
        if name.strip()
    ]
    
    header_models = build_header_models(
        df_logs,
        allowed_headers
    )
    print(f"{len(header_models)} requests with HTTP headers.")
    bodies = build_body_models(df_logs, endpoints, only_2xx=opts.realistic_bodies)
    dto_unique = {}
    replaced = []
    if opts.realistic_bodies and opts.jar:
        replaced, dto_unique = add_dto_bodies(bodies, df_logs, endpoints, read_jar_classes(opts.jar))
        print(f"Realistic bodies: {len(replaced)} requests with the body from the .jar's DTO.")
    body_rules = None
    if opts.realistic_bodies:
        body_rules = learn_body_rules(df_logs, bodies, dto_unique)
        hide_unique_values(bodies, body_rules)
        print(f"Realistic bodies: rules in {len(body_rules)} requests "
              f"({sum(1 for r in body_rules.values() if r['numbers'])} with quantiles, "
              f"{sum(1 for r in body_rules.values() if r['different'])} with different fields, "
              f"{sum(1 for r in body_rules.values() if r['unique'])} with unique fields).")
    profile = predict_traffic_scale(df_logs)
    curve = concurrency_curve(df_logs) if opts.habitual_traffic else None
    correlation = build_correlation(model, bodies)
    # POSTs that create something do not send their own id (the app sets it)
    bodies = strip_own_ids(bodies, correlation)
    print(f"{len(model['states'])} states in the Markov chain; {profile['vusers']} virtual users.")
    print(f"{len(path_params)} requests with path parameters; "
      f"{len(query_params)} with query parameters; "
      f"{len(bodies)} with a JSON body.")
    print(f"Correlation: {len(correlation['creates'])} requests create something; their ids are reused in the session.")
    # Coverage: requests with an {id} without a source are skipped during the test; the visit goes on
    sin_origen = unlinked_params(model, correlation, path_params)
    if sin_origen:
        print(f"Coverage WARNING: {len(sin_origen)} requests have an {{id}} without a source (neither logs nor a POST that creates it). "
              "In the test only these requests are skipped and the visit goes on with another one:")
        for state in sin_origen:
            print(f"   - {state}")

    # T-L: improvements diagnostics (whether they were applied, whether they change the plan and why)
    mejoras = improvements_report(opts, df_logs, endpoints, report, visit_groups, body_rules, replaced, curve,
                                  path_params)
    print(describe_improvements(mejoras))

    print("--- 3. SCENARIO GENERATION ---")
    generate_jmx(
        model, think_times, profile, opts.output,
        opts.host, opts.port, path_params, bodies,
        correlation, session, query_params=query_params, 
        header_models=header_models,
        hourly_curve=curve["values"] if curve else None,
        visit_groups=visit_groups,
        body_rules=body_rules,
    )
    print(f"Plan generated: {opts.output}")
    if opts.habitual_traffic:
        side_file = write_side_file(opts.output, df_read, curve)
        add_to_side_file(side_file, {"lectura": lectura, "mejoras": mejoras})
        print(f"Habitual traffic: {side_file}")
    print(ai_summary(opts))


if __name__ == "__main__":
    main()
