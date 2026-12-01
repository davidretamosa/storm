"""Generación del plan de JMeter (.jmx) a partir del modelo de tráfico."""

import json
import re
from pathlib import Path
from typing import Dict, List, Optional

from jinja2 import Environment, FileSystemLoader, select_autoescape

TEMPLATES_DIR = Path(__file__).parent / "templates"
PATH_PARAM = re.compile(r"\{(\w+)\}")
# Groovy no admite literales de más de 65.535 caracteres: el JSON de los grupos va a trozos
CHUNK = 10_000
GROUP_KEYS = ("start", "transitions", "status_transitions", "think_time_ms")
BODY_RULES_PLACEHOLDER = "__BODY_RULES_JSON__"


def _to_jmeter_path(endpoint: str) -> str:
    """Convierte los parámetros de ruta en variables de JMeter."""
    return PATH_PARAM.sub(r"${\1}", endpoint)


def build_samplers(
    states: List[str],
    bodies: Optional[dict] = None
) -> List[dict]:
    """Una petición HTTP por estado de la cadena de Markov."""

    bodies = bodies or {}
    samplers = []

    for state in states:
        method, endpoint = state.split(" ", 1)

        samplers.append({
            "name": state,
            "method": method,
            "path": _to_jmeter_path(endpoint),
            "params": PATH_PARAM.findall(endpoint),
            "has_body": state in bodies,
        })

    return samplers


# Groovy no admite un literal de texto de mas de 65535 bytes (en UTF-8). Con los
# caracteres no ASCII ocupando hasta 3 bytes, troceamos con mucho margen.
MAX_LITERAL_CHARS = 20000

TRIPLE = "'" * 3


def _groovy_literal(text: str) -> str:
    """Texto como literal de Groovy entre triples comillas simples (con barras y comillas escapadas)."""
    escaped = text.replace("\\", "\\\\").replace("'", "\\'")
    return TRIPLE + escaped + TRIPLE


def _groovy(script: str, model_json: str) -> str:
    """Script de JMeter con el modelo incrustado."""

    common = (
        TEMPLATES_DIR / "markov_common.groovy"
    ).read_text(encoding="utf-8")

    placeholder = TRIPLE + "__MODEL_JSON__" + TRIPLE

    if len(model_json) <= MAX_LITERAL_CHARS:
        # Modelo pequeno: un solo literal, como siempre
        common = common.replace(placeholder, _groovy_literal(model_json))
    else:
        # Modelo grande: varios literales unidos al ejecutar. Cada trozo se escapa por
        # separado, asi que un corte nunca deja una barra o una comilla a medias.
        pieces = [
            _groovy_literal(model_json[i:i + MAX_LITERAL_CHARS])
            for i in range(0, len(model_json), MAX_LITERAL_CHARS)
        ]
        common = common.replace(placeholder, "[" + ", ".join(pieces) + "].join('')")

    return common + (TEMPLATES_DIR / script).read_text(encoding="utf-8")


def hourly_curve_script(values: List[float]) -> str:
    """Script del temporizador de la curva horaria (capa de IA, tráfico habitual), con los valores
    de la curva incrustados. El plan solo lo aplica si se lanza con -Jcurva_horaria=1."""

    template = (TEMPLATES_DIR / "hourly_curve.groovy").read_text(encoding="utf-8")
    return template.replace(
        "__CURVE_VALUES__", ", ".join(repr(float(v)) for v in values)
    )

def _groovy_text(text: str) -> str:
    """Expresión de Groovy que vale `text`: ['''trozo''', '''trozo''', ...].join().

    Trozos de CHUNK caracteres, cada uno escapado por separado (primero \\ y después '), de modo que
    ningún trozo cierra el literal ni parte un escape."""

    chunks = [text[i:i + CHUNK] for i in range(0, len(text), CHUNK)] or [""]
    literals = [
        "'''" + chunk.replace("\\", "\\\\").replace("'", "\\'") + "'''"
        for chunk in chunks
    ]
    return "[" + ", ".join(literals) + "].join()"


def _visit_group_script(model_json: str, visit_groups: list) -> str:
    """Script del selector de grupo de visita: el modelo general incrustado (markov_common.groovy) y,
    en lugar de __GROUPS_JSON__, los pesos y los modelos de los grupos."""

    # En ASCII puro: Groovy 3.0.20 puede corromper un carácter fuera del BMP en un literal largo
    groups_json = json.dumps(
        {
            "weights": [g["weight"] for g in visit_groups],
            "groups": [{k: g[k] for k in GROUP_KEYS} for g in visit_groups],
        },
        ensure_ascii=True,
        separators=(",", ":"),
    )

    # rpartition: el marcador de la plantilla va después del modelo incrustado
    head, mark, tail = _groovy(
        "visit_group.groovy", model_json
    ).rpartition("__GROUPS_JSON__")
    if not mark:
        raise ValueError("visit_group.groovy no tiene el marcador __GROUPS_JSON__")

    return head + _groovy_text(groups_json) + tail

def _body_fix_script(rules: dict) -> str:
    """PreProcessor de la capa de IA (--realistic-bodies) con las reglas de los bodies incrustadas.

    Las reglas se escapan igual que el modelo en _groovy, para que el Groovy las lea tal cual.
    """

    rules_json = json.dumps(
        rules, ensure_ascii=False, separators=(",", ":")
    )

    embedded = rules_json.replace(
        "\\", "\\\\"
    ).replace("'''", "\\'\\'\\'")

    return (
        TEMPLATES_DIR / "body_fix.groovy"
    ).read_text(encoding="utf-8").replace(
        BODY_RULES_PLACEHOLDER, embedded
    )


def generate_jmx(
    model: dict,
    think_times: Dict[str, Dict[str, List[int]]],
    profile: Dict[str, int],
    output_path: str,
    host: str = "localhost",
    port: int = 8080,
    path_params: Optional[dict] = None,
    bodies: Optional[dict] = None,
    correlation: Optional[dict] = None,
    session: Optional[dict] = None,
    query_params: Optional[dict] = None,
    header_models: Optional[dict] = None,
    hourly_curve: Optional[List[float]] = None,
    visit_groups: Optional[list] = None,
    body_rules: Optional[dict] = None,
) -> None:
    """Escribe el plan JMX generado."""

    path_params = path_params or {}
    bodies = bodies or {}
    correlation = correlation or {}

    samplers = build_samplers(model["states"], bodies)

    path_variables = sorted({
        name
        for s in samplers
        for name in s["params"]
    })

    model_json = json.dumps(
        {
            **model,
            "think_time_ms": think_times,
            "path_params": path_params,
            "query_params": query_params or {},
            "header_models": header_models or {},
            "bodies": bodies,
            "correlation": correlation,
            "session": session,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )

    env = Environment(
        loader=FileSystemLoader(TEMPLATES_DIR),
        autoescape=select_autoescape(["j2"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )

    rendered = env.get_template("plan.jmx.j2").render(
        vusers=profile["vusers"],
        ramp_up=profile["ramp_up_seconds"],
        duration=profile["duration_seconds"],
        host=host,
        port=port,
        samplers=samplers,
        path_variables=path_variables,
        request_headers_script=(
            TEMPLATES_DIR / "request_headers.groovy"
        ).read_text(encoding="utf-8"),
        session_start_script=_groovy(
            "session_start.groovy", model_json
        ),
        next_request_script=_groovy(
            "next_request.groovy", model_json
        ),
        session=session,
        login_response_script=_groovy(
            "login_response.groovy", model_json
        ) if session else "",
        hourly_curve_script=hourly_curve_script(hourly_curve) if hourly_curve else "",
        visit_group_script=_visit_group_script(
            model_json, visit_groups
        ) if visit_groups else "",
        body_fix_script=_body_fix_script(
            body_rules
        ) if body_rules else "",
    )

    Path(output_path).parent.mkdir(
        parents=True, exist_ok=True
    )

    Path(output_path).write_text(
        rendered, encoding="utf-8"
    )

    Path(output_path).parent.mkdir(
        parents=True, exist_ok=True
    )

    Path(output_path).write_text(
        rendered, encoding="utf-8"
    )