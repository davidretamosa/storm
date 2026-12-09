"""IA-07: inferir las sesiones de las peticiones que el log trae sin session_id (traffic_model/sesiones.py)."""
import json
import os
import subprocess
import sys

import pandas as pd
import pytest

from bench.tests.support import JAR, ROOT, generate, sha256
from traffic_model.sesiones import describe_inference, infer_sessions

REFERENCE_LOG = "bench/data/bankapp_vall_pic_3h.jsonl"
T0 = pd.Timestamp("2026-10-01T10:00:00Z")


def log(rows):
    """[(minuto, user_id, método, endpoint, session_id)] -> DataFrame con las columnas que usa infer_sessions."""
    return pd.DataFrame([{"timestamp": T0 + pd.Timedelta(minutes=m), "user_id": u, "method": method,
                          "endpoint": endpoint, "session_id": session} for m, u, method, endpoint, session in rows])


def test_gap_starts_a_new_session():
    df = log([(0, 7, "GET", "/a", None), (10, 7, "GET", "/b", None), (40, 7, "GET", "/c", None),
              (71, 7, "GET", "/d", None)])
    out, report = infer_sessions(df, gap_minutes=30)
    # 0→10: 10 min; 10→40: 30 min (no es más largo que 30); 40→71: 31 min, sesión nueva
    assert list(out["session_id"]) == ["inf-7-1", "inf-7-1", "inf-7-1", "inf-7-2"]
    assert report == {"filled": 4, "sessions": 2, "key": "user_id", "not_inferred": 0, "reason": None,
                      "shared_keys": []}


def test_login_starts_a_new_session():
    df = log([(0, 7, "GET", "/a", None), (1, 7, "POST", "/api/sessions", None), (2, 7, "GET", "/b", None),
              (3, 7, "POST", "/api/login", None), (4, 7, "GET", "/api/sessions", None)])
    out, _ = infer_sessions(df)
    # Solo el POST a /api/sessions (el defecto) corta; un GET a la misma ruta, no
    assert list(out["session_id"]) == ["inf-7-1", "inf-7-2", "inf-7-2", "inf-7-2", "inf-7-2"]
    out, _ = infer_sessions(df, login_endpoints=["/api/login"])
    assert list(out["session_id"]) == ["inf-7-1", "inf-7-1", "inf-7-1", "inf-7-2", "inf-7-2"]


def test_key_is_the_user_and_users_interleave():
    df = log([(0, 1, "GET", "/a", None), (1, 2, "GET", "/a", None), (2, 1, "GET", "/b", None),
              (3, 2.0, "GET", "/b", None)])
    out, _ = infer_sessions(df)
    assert list(out["session_id"]) == ["inf-1-1", "inf-2-1", "inf-1-1", "inf-2-1"]


def values(series):
    """La columna como lista, con None en lugar de NaN (pandas 3 guarda los None de una columna de texto como NaN)."""
    return [None if pd.isna(value) else value for value in series]


def test_blank_sessions_count_as_empty_and_input_is_not_changed():
    df = log([(0, 7, "GET", "/a", None), (1, 7, "GET", "/b", ""), (2, 7, "GET", "/c", "  "),
              (3, None, "GET", "/d", None)])
    out, report = infer_sessions(df)
    assert values(out["session_id"]) == ["inf-7-1", "inf-7-1", "inf-7-1", None]
    assert report["filled"] == 3 and report["not_inferred"] == 1
    # El DataFrame de entrada no cambia
    assert values(df["session_id"]) == [None, "", "  ", None]


def test_a_log_with_any_real_session_is_not_inferred():
    """Con una sola sesión real en el log no se infiere nada, con ninguna clave: ni los login/logout del usuario
    que la tiene, ni las visitas de usuarios que no tienen ninguna (decisión de la central, 04-12)."""
    df = log([(0, 7, "POST", "/api/sessions", None), (1, 7, "GET", "/a", "s-7"), (2, 7, "DELETE", "/x", None),
              (3, 9, "GET", "/b", None)])
    out, report = infer_sessions(df)
    assert out is df and report["filled"] == 0 and report["not_inferred"] == 3
    assert report["reason"] == "el log ya trae sesiones: solo se infieren en un log sin ninguna"
    assert describe_inference(report) == ("ninguna (el log ya trae sesiones: solo se infieren en un log sin "
                                          "ninguna; 3 peticiones sin sesión)")
    # Igual con la clave client_ip
    df = log([(0, None, "POST", "/api/sessions", None), (1, None, "GET", "/a", "s-1")])
    df["client_ip"] = ["10.0.0.9", "10.0.0.1"]
    out, report = infer_sessions(df)
    assert out is df and report["filled"] == 0


def test_full_sessions_return_the_same_object():
    df = log([(0, 7, "GET", "/a", "s1"), (1, 8, "GET", "/b", "s2")])
    out, report = infer_sessions(df)
    assert out is df
    assert report["filled"] == 0 and report["reason"] == "todas las peticiones traen sesión"


def test_without_user_nor_ip_nothing_is_inferred():
    df = log([(0, None, "GET", "/a", None), (1, None, "GET", "/b", None)])
    out, report = infer_sessions(df)
    assert out is df
    assert report["key"] is None and report["filled"] == 0 and report["not_inferred"] == 2
    assert "ni client_ip" in describe_inference(report)


def test_client_ip_and_user_agent_when_there_is_no_user():
    df = log([(0, None, "GET", "/a", None), (1, None, "GET", "/b", None), (2, None, "GET", "/c", None),
              (3, None, "GET", "/d", None)])
    df["client_ip"] = ["10.0.0.1", "10.0.0.1", "10.0.0.1", "10.0.0.2"]
    df["user_agent"] = ["Mozilla", "Mozilla", "curl", "Mozilla"]
    out, report = infer_sessions(df)
    ids = list(out["session_id"])
    assert report["key"] == "client_ip+user_agent" and report["sessions"] == 3
    assert ids[0] == ids[1] != ids[2] and ids[3] not in ids[:3]
    assert all(i.startswith("inf-10.0.0.") and i.endswith("-1") for i in ids)


def test_blank_user_is_not_a_key():
    """Un userId "" o en blanco no es un usuario: la fila se queda sin sesión (no junta todo el tráfico anónimo)."""
    df = log([(0, "", "GET", "/a", None), (1, " ", "GET", "/b", None), (2, "anonymous", "GET", "/c", None)])
    out, report = infer_sessions(df)
    assert values(out["session_id"]) == [None, None, "inf-anonymous-1"]
    assert report["filled"] == 1 and report["not_inferred"] == 2
    df = log([(0, None, "GET", "/a", None), (1, None, "GET", "/b", None)])
    df["client_ip"] = ["", "10.0.0.1"]
    out, report = infer_sessions(df)
    assert values(out["session_id"])[0] is None and report["filled"] == 1


def test_shared_user_warning_changes_nothing():
    # 20 usuarios con una visita de 2 peticiones y el usuario 99 con 40 peticiones seguidas (una cuenta compartida)
    rows = [(m, u, "GET", "/a", None) for u in range(20) for m in (u * 100, u * 100 + 1)]
    rows += [(5000 + m / 10, 99, "GET", "/b", None) for m in range(40)]
    out, report = infer_sessions(log(rows))
    assert report["shared_keys"] == ["99"]
    assert "AVISO, posible usuario compartido: las sesiones inferidas pueden juntar visitas concurrentes" \
        in describe_inference(report)
    assert out["session_id"].nunique() == 21


def test_deterministic_and_independent_of_row_order():
    df = log([(m, m % 3, "GET", f"/p{m}", None) for m in range(0, 300, 7)])
    first, _ = infer_sessions(df)
    second, _ = infer_sessions(df.copy())
    assert list(first["session_id"]) == list(second["session_id"])
    shuffled = df.sample(frac=1, random_state=1)
    third, _ = infer_sessions(shuffled)
    assert third.loc[df.index, "session_id"].tolist() == first["session_id"].tolist()


def main_output(args, output):
    env = {**os.environ, "PYTHONHASHSEED": "0"}
    result = subprocess.run([sys.executable, "main.py", *args, "--output", str(output)],
                            cwd=ROOT, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()


def test_reference_log_plan_is_the_same_with_and_without_the_flag(tmp_path):
    """El log de referencia trae sesión en todo salvo login y logout, que no llevan usuario: nada que inferir."""
    args = ["--logs", REFERENCE_LOG, "--jar", JAR, "--session", "--session-users", "1,2,3"]
    on = generate(args + ["--inferir-sesiones"], tmp_path / "on" / "plan.jmx")
    off = generate(args + ["--no-inferir-sesiones"], tmp_path / "off" / "plan.jmx")
    assert sha256(on) == sha256(off)
    assert sha256(str(on) + ".ai.json") == sha256(str(off) + ".ai.json")


def test_end_to_end_v2_without_sessions(tmp_path):
    """La variante v2 de la consultora (el log de referencia sin sessionId): con --inferir-sesiones las sesiones
    vuelven; sin el flag (apagada por defecto, D-8 Addenda 6), el plan es el de --no-inferir-sesiones."""
    v2 = tmp_path / "v2_sense_sessions.jsonl"
    with open(ROOT / REFERENCE_LOG, encoding="utf-8") as src, open(v2, "w", encoding="utf-8") as dst:
        for line in src:
            if line.strip():
                row = json.loads(line)
                row.pop("sessionId", None)
                dst.write(json.dumps(row) + "\n")
    args = ["--logs", str(v2), "--jar", JAR]
    on = main_output(args + ["--inferir-sesiones"], tmp_path / "on" / "plan.jmx")
    off = main_output(args + ["--no-inferir-sesiones"], tmp_path / "off" / "plan.jmx")
    default = main_output(args, tmp_path / "default" / "plan.jmx")
    assert sha256(tmp_path / "default" / "plan.jmx") == sha256(tmp_path / "off" / "plan.jmx")
    assert "Logs: 12811 peticiones, 0 sesiones." in default
    assert not any(line.startswith("Sesiones inferidas") for line in default)
    inferred = [line for line in on if line.startswith("Sesiones inferidas: ")]
    assert len(inferred) == 1 and inferred[0].startswith(
        "Sesiones inferidas: 6921 peticiones en 244 sesiones (clave user_id); "
        "5890 peticiones sin clave se quedan sin sesión. AVISO, posible usuario compartido")
    assert "Logs: 12811 peticiones, 244 sesiones." in on
    assert "Logs: 12811 peticiones, 0 sesiones." in off
    assert not any(line.startswith("Sesiones inferidas") for line in off)
    # Con --sin-ia sigue apagada, y --inferir-sesiones la enciende igual (una mejora explícita manda)
    team = main_output(args + ["--sin-ia"], tmp_path / "team" / "plan.jmx")
    assert "Logs: 12811 peticiones, 0 sesiones." in team
    assert not any(line.startswith("Sesiones inferidas") for line in team)
    assert sha256(tmp_path / "team" / "plan.jmx") == sha256(
        generate(args + ["--sin-ia", "--no-inferir-sesiones"], tmp_path / "team2" / "plan.jmx"))
    team_on = main_output(args + ["--sin-ia", "--inferir-sesiones"], tmp_path / "team_on" / "plan.jmx")
    assert "Logs: 12811 peticiones, 244 sesiones." in team_on
    # La curva horaria vuelve (sin sesiones, habitual.py no la puede calcular)
    side_on = json.loads((tmp_path / "on" / "plan.jmx.ai.json").read_text(encoding="utf-8"))
    side_off = json.loads((tmp_path / "off" / "plan.jmx.ai.json").read_text(encoding="utf-8"))
    assert side_off["curve"] is None and side_on["curve"] is not None
    assert sha256(tmp_path / "on" / "plan.jmx") != sha256(tmp_path / "off" / "plan.jmx")


# main.py con un parse_logs que añade client_ip y user_agent a todas las filas (como harán los lectores del T-L):
# IP sintética 10.0.0.(userId % 250), la regla de la variante v7 de la consultora; sin usuario, 10.0.0.0
WITH_IP = '''
import runpy, sys
import pandas as pd
import pytest
import log_parser.parser as parser
team_parse_logs = parser.parse_logs
def parse_logs(path):
    df = team_parse_logs(path)
    users = pd.to_numeric(df["user_id"], errors="coerce").fillna(0).astype(int)
    df["client_ip"] = ["10.0.0.%d" % (u % 250) for u in users]
    df["user_agent"] = "Mozilla/5.0"
    return df
parser.parse_logs = parse_logs
sys.argv = ["main.py", *sys.argv[1:]]
runpy.run_path("main.py", run_name="__main__")
'''


def generate_with_ip(script, args, output):
    env = {**os.environ, "PYTHONHASHSEED": "0", "PYTHONPATH": str(ROOT)}
    result = subprocess.run([sys.executable, str(script), *args, "--output", str(output)],
                            cwd=ROOT, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return output, result.stdout


BANKAPP = "../1-input/java-app-mock/logs/bankapp.jsonl"


@pytest.mark.parametrize("args", [
    ["--logs", REFERENCE_LOG, "--jar", JAR],
    ["--logs", REFERENCE_LOG, "--jar", JAR, "--session", "--session-users", "1,2,3"],
    ["--logs", BANKAPP, "--session"],
], ids=["referencia", "referencia-session", "bankapp-session"])
def test_logs_with_sessions_and_ip_do_not_change(tmp_path, args):
    """Con client_ip en todas las filas, un log que ya trae sesiones da el mismo plan con el flag y sin él:
    en un log con alguna sesión real no se infiere nada."""
    script = tmp_path / "with_ip.py"
    script.write_text(WITH_IP, encoding="utf-8")
    on, out_on = generate_with_ip(script, args + ["--inferir-sesiones"], tmp_path / "on" / "plan.jmx")
    off, _ = generate_with_ip(script, args + ["--no-inferir-sesiones"], tmp_path / "off" / "plan.jmx")
    assert sha256(on) == sha256(off)
    assert sha256(str(on) + ".ai.json") == sha256(str(off) + ".ai.json")
    assert any(line.startswith("Sesiones inferidas: ninguna") for line in out_on.splitlines())


def test_users_without_sessions_in_a_log_with_sessions_do_not_change(tmp_path):
    """El log de referencia más 200 logins con userId (10000-10199) y sin sessionId: usuarios sin ninguna sesión
    real en un log que sí las trae. El plan es el mismo con el flag y sin él (segunda pasada del verificador)."""
    lines = (ROOT / REFERENCE_LOG).read_text(encoding="utf-8").splitlines()
    rows = [json.loads(line) for line in lines if line.strip()]
    logins = [row for row in rows if row.get("method") == "POST" and row.get("endpoint") == "/api/sessions"
              and not row.get("sessionId")][:200]
    assert len(logins) == 200
    extra = [{**row, "userId": 10000 + i, "requestId": f"t-s-{i}"} for i, row in enumerate(logins)]
    mixed = tmp_path / "ref_200.jsonl"
    mixed.write_text("".join(json.dumps(row) + "\n" for row in rows + extra), encoding="utf-8")
    args = ["--logs", str(mixed), "--jar", JAR]
    on = main_output(args + ["--inferir-sesiones"], tmp_path / "on" / "plan.jmx")
    main_output(args + ["--no-inferir-sesiones"], tmp_path / "off" / "plan.jmx")
    assert sha256(tmp_path / "on" / "plan.jmx") == sha256(tmp_path / "off" / "plan.jmx")
    assert sha256(tmp_path / "on" / "plan.jmx.ai.json") == sha256(tmp_path / "off" / "plan.jmx.ai.json")
    assert "Logs: 13011 peticiones, 2945 sesiones." in on
    assert any(line.startswith("Sesiones inferidas: ninguna (el log ya trae sesiones") for line in on)
