"""Orquestador de 2-processing: logs y/o .jar -> modelo de tráfico -> plan .jmx.

Uso (desde src/2-processing):
    python main.py --logs samples/access_sample.log                                  # solo logs
    python main.py --jar samples/demo-bankapp.jar                                    # solo .jar (app sin logs)
    python main.py --logs samples/access_sample.log --jar samples/demo-bankapp.jar   # combinado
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
    """'1-3' (segundos) -> [1000, 1500, 2000, 2500, 3000] (milisegundos); '0-0' -> [0]."""
    low, high = (float(x) for x in text.split("-"))
    if low == high:
        return [int(low * 1000)]
    return [int(round(v)) for v in np.linspace(low * 1000, high * 1000, 5)]
    #dona 5 números repartits igualment entre low y high i després jmeter agafa un a latzar a cada pausa

def resolve_ai_flags(opts) -> None:
    """Deja cada mejora de la capa de IA a True o False (D-8, Addenda 5).

    1. Si la opción se ha pasado explícitamente (--x o --no-x), se queda así.
    2. Si no, con --sin-ia, False.
    3. Si no, True, salvo los bodies sin --logs: con el .jar solo empeoran el plan.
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
    """La línea del resumen con el estado de la capa de IA."""
    yes_no = lambda on: "sí" if on else "no"
    return (f"Capa de IA: grupos {yes_no(opts.visit_groups)}, bodies {yes_no(opts.realistic_bodies)}, "
            f"habitual {yes_no(opts.habitual_traffic)}, sesiones {yes_no(opts.inferir_sesiones)}")


def main() -> None:
    args = argparse.ArgumentParser(description="Genera un plan de JMeter a partir de logs y/o del .jar de la aplicación.")
    args.add_argument("--logs", help="access.log de la aplicación (cómo la usa la gente)")
    args.add_argument("--jar", help=".jar de la aplicación (qué endpoints y bodies existen)")
    args.add_argument("--output", default="output/generated_scenario.jmx", help="ruta del .jmx generado")
    args.add_argument("--host", default="localhost", help="host de la aplicación objetivo")
    args.add_argument("--port", type=int, default=8080, help="puerto de la aplicación objetivo")
    args.add_argument("--jar-weight", type=float, default=1,
                      help="cuánto pesa el .jar al mezclarlo con los logs: 1 = como una sesión más")
    args.add_argument("--default-pause", default="1-3",
                      help="pausa (s) cuando no hay datos en los logs, p. ej. 1-3; 0-0 = sin pausa")
    args.add_argument("--min-probability", type=float, default=0.0, help="descarta transiciones menos probables")
    args.add_argument("--max-steps", type=int, default=50, help="máximo de peticiones por sesión simulada")
    args.add_argument("--session", action="store_true",
                      help="la app pide iniciar sesión (POST /api/sessions + cabecera X-Session-Id), como la del banco")
    args.add_argument("--session-endpoint", default="/api/sessions",
                      help="ruta del POST que inicia sesión, si no es /api/sessions")
    args.add_argument("--session-users",
                      help="usuarios con los que iniciar sesión, p. ej. 1,2,3 (por defecto, los de los logs)")
    args.add_argument(
        "--allowed-headers",
        default="",
        help="Cabeceras HTTP permitidas, separadas por comas"
    )
    args.add_argument("--habitual-traffic", action=argparse.BooleanOptionalAction, default=None,
                      help="tráfico habitual (capa de IA): los {id} de las rutas solo de las respuestas 2xx, "
                           "el fichero <plan>.jmx.ai.json (duraciones p50/p95, errores 4xx/5xx y curva horaria) "
                           "y la curva horaria en el plan, apagada salvo -Jcurva_horaria=1. "
                           "Por defecto: sí; se apaga con --no-habitual-traffic o --sin-ia")
    args.add_argument("--visit-groups", action=argparse.BooleanOptionalAction, default=None,
                      help="agrupa las sesiones del log en tipos de visita y hace un modelo para cada uno. "
                           "Por defecto: sí; se apaga con --no-visit-groups o --sin-ia")
    args.add_argument("--realistic-bodies", action=argparse.BooleanOptionalAction, default=None,
                      help="cuerpos JSON realistas (capa de IA): el modelo de los bodies sale solo de las peticiones 2xx; "
                           "con --jar, las peticiones sin campos en los logs salen del DTO; "
                           "aprende cuantiles, campos distintos y campos únicos, "
                           "y JMeter corrige cada body justo antes de enviarlo. "
                           "Por defecto: sí con --logs, no con el .jar solo; se apaga con --no-realistic-bodies o --sin-ia")
    # IA-07 va aparte de resolve_ai_flags: apagada por defecto (D-8, Addenda 6)
    args.add_argument("--inferir-sesiones", action=argparse.BooleanOptionalAction, default=False,
                      help="sesiones inferidas (capa de IA): a las peticiones del log sin sessionId se les pone "
                           "una sesión por usuario (o por client_ip + user_agent), cortada tras 30 min sin "
                           "peticiones o en cada login (--session-endpoint). Las que ya traen sesión no cambian. "
                           "Por defecto: no (D-8, Addenda 6): en el banco de fidelidad con el log sin sesiones (v2) "
                           "empeora el plan (forma horaria 0,207 contra 0,173 sin ella; bodies 0,252 contra 0,109; "
                           "17 sesiones contra 86). Se enciende con --inferir-sesiones, también con --sin-ia")
    args.add_argument("--sin-ia", action="store_true",
                      help="apaga las mejoras de la capa de IA: el plan del equipo, byte a byte. "
                           "Por defecto: no. Una mejora pedida explícitamente (p. ej. --visit-groups) manda sobre --sin-ia")
    # T-L: lector universal (apagado por defecto, fuera de resolve_ai_flags: --sin-ia no lo toca)
    args.add_argument("--lector-universal", action=argparse.BooleanOptionalAction, default=False,
                      help="detecta el formato del log y lee también access logs de texto (Apache, Nginx, Tomcat) "
                           "y CSV con cabecera. Por defecto: no (se lee como siempre: JSON del equipo y OTel)")
    args.add_argument("--mapa-campos",
                      help="fichero .yaml o .json que dice qué campo del log es cada dato, para un formato "
                           "desconocido (ejemplo: samples/mapa_campos_ejemplo.yaml); implica --lector-universal")
    opts = args.parse_args()
    resolve_ai_flags(opts)

    if not opts.logs and not opts.jar:
        args.error("hace falta --logs, --jar o los dos")
    # Git Bash convierte "/api/..." en "C:/Program Files/Git/api/...": se deshace
    if ":" in opts.session_endpoint and "/api/" in opts.session_endpoint:
        opts.session_endpoint = opts.session_endpoint[opts.session_endpoint.index("/api/"):]

    print("--- 1. LECTURA ---")
    df_logs = None
    lectura = None
    if opts.logs:
        # T-L: lectura por log_parser/universal.py, con diagnóstico; nunca un plan vacío en silencio
        try:
            df_logs, lectura = read_logs_report(opts.logs, opts.lector_universal, opts.mapa_campos)
        except MapaError as error:
            print(f"ERROR en --mapa-campos: {error}", file=sys.stderr)
            sys.exit(2)
        except LecturaError as error:
            print(error, file=sys.stderr)
            sys.exit(2)
        if lectura["peticiones"] == 0:
            print(empty_error(lectura), file=sys.stderr)
            sys.exit(2)
        # Capa de IA (IA-07): sesiones para las peticiones que el log trae sin sessionId
        if opts.inferir_sesiones:
            df_logs, inferred = infer_sessions(df_logs, login_endpoints=[opts.session_endpoint])
            print(f"Sesiones inferidas: {describe_inference(inferred)}")
        print(f"Logs: {len(df_logs)} peticiones, {df_logs['session_id'].nunique()} sesiones.")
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
            print(f"  - Nunca usado en los logs (se probará poco, por el .jar): {request}")
        for request in coverage["unknown"]:
            print(f"  - En los logs pero no en el .jar: {request}")

    # El log tal como se ha leído, con las peticiones de sesión: duraciones y errores de --habitual-traffic
    df_read = df_logs
    # Si la app pide iniciar sesión, JMeter lo hará al principio de cada sesión:
    # las peticiones de sesión no forman parte del modelo
    session = None
    if opts.session:
        users = [int(u) for u in opts.session_users.split(",")] if opts.session_users else None
        session = build_session_config(opts.session_endpoint, df_logs, users)
        df_logs, endpoints = remove_session_requests(df_logs, endpoints, opts.session_endpoint)
        print(f"Inicio de sesión: POST {opts.session_endpoint} con userId en "
              f"{[u for u, _ in session['users']]}; cabecera {session['header']}.")

    print("--- 2. MODELADO DEL TRÁFICO ---")
    model = build_markov_model(df_logs, opts.min_probability, opts.max_steps,
                               endpoints=endpoints, jar_weight=opts.jar_weight)
    # T-L: nunca un plan vacío en silencio, tampoco cuando no queda nada que modelar
    if lectura is not None and not model["states"]:
        print(no_states_error(lectura), file=sys.stderr)
        sys.exit(2)
    think_times = add_default_pauses(build_think_times(df_logs), model, pause_range(opts.default_pause))
    visit_groups = None
    report = None
    if opts.visit_groups:
        chain = {"min_probability": opts.min_probability, "endpoints": endpoints, "jar_weight": opts.jar_weight}
        groups, report = find_visit_groups(df_logs, chain)
        print(f"Grupos de visita: {describe(report)}")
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
    print(f"{len(header_models)} peticiones con cabeceras HTTP.")
    bodies = build_body_models(df_logs, endpoints, only_2xx=opts.realistic_bodies)
    dto_unique = {}
    replaced = []
    if opts.realistic_bodies and opts.jar:
        replaced, dto_unique = add_dto_bodies(bodies, df_logs, endpoints, read_jar_classes(opts.jar))
        print(f"Bodies realistas: {len(replaced)} peticiones con el body del DTO del .jar.")
    body_rules = None
    if opts.realistic_bodies:
        body_rules = learn_body_rules(df_logs, bodies, dto_unique)
        hide_unique_values(bodies, body_rules)
        print(f"Bodies realistas: reglas en {len(body_rules)} peticiones "
              f"({sum(1 for r in body_rules.values() if r['numbers'])} con cuantiles, "
              f"{sum(1 for r in body_rules.values() if r['different'])} con campos distintos, "
              f"{sum(1 for r in body_rules.values() if r['unique'])} con campos únicos).")
    profile = predict_traffic_scale(df_logs)
    curve = concurrency_curve(df_logs) if opts.habitual_traffic else None
    correlation = build_correlation(model, bodies)
    # Los POST que crean algo no mandan su propio id (lo pone la app)
    bodies = strip_own_ids(bodies, correlation)
    print(f"{len(model['states'])} estados en la cadena de Markov; {profile['vusers']} usuarios virtuales.")
    print(f"{len(path_params)} peticiones con parámetros de ruta; "
      f"{len(query_params)} con parámetros de consulta; "
      f"{len(bodies)} con cuerpo JSON.")
    print(f"Correlación: {len(correlation['creates'])} peticiones crean algo; sus ids se reutilizan en la sesión.")
    # Cobertura: las peticiones con {id} sin origen se saltan durante la prueba; la visita sigue
    sin_origen = unlinked_params(model, correlation, path_params)
    if sin_origen:
        print(f"AVISO de cobertura: {len(sin_origen)} peticiones tienen un {{id}} sin origen (ni logs ni un POST que lo cree). "
              "En la prueba se saltan solo estas peticiones y la visita sigue con otra:")
        for state in sin_origen:
            print(f"   - {state}")

    # T-L: diagnóstico de mejoras (si se han aplicado, si cambian el plan y por qué)
    mejoras = improvements_report(opts, df_logs, endpoints, report, visit_groups, body_rules, replaced, curve,
                                  path_params)
    print(describe_improvements(mejoras))

    print("--- 3. GENERACIÓN DEL ESCENARIO ---")
    generate_jmx(
        model, think_times, profile, opts.output,
        opts.host, opts.port, path_params, bodies,
        correlation, session, query_params=query_params, 
        header_models=header_models,
        hourly_curve=curve["values"] if curve else None,
        visit_groups=visit_groups,
        body_rules=body_rules,
    )
    print(f"Plan generado: {opts.output}")
    if opts.habitual_traffic:
        side_file = write_side_file(opts.output, df_read, curve)
        add_to_side_file(side_file, {"lectura": lectura, "mejoras": mejoras})
        print(f"Tráfico habitual: {side_file}")
    print(ai_summary(opts))


if __name__ == "__main__":
    main()
