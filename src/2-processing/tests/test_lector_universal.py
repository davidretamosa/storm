"""T-L: format detection, new readers (access log, CSV, field map), the 0 requests error
and main.py's diagnostics."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

from log_parser.access_log import match_line, parse_access_log
from log_parser.csv_log import parse_csv
from log_parser.detect import detect_format
from log_parser.mapeo import MapaError, check_required, load_mapa
from log_parser.tabla import template_path, to_ms
import hashlib

from log_parser.universal import CONTRACT_COLUMNS, LecturaError, read_logs_report

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "lector"
COMBINED = FIX / "access_combined_ms.txt"
COMMON = FIX / "access_common.txt"
SAMPLE = ROOT / "samples" / "access_sample.log"
EXAMPLE_MAP = ROOT / "samples" / "mapa_campos_ejemplo.yaml"

CSV_TEXT = ("timestamp,method,path,status,duration_ms,session_id,client_ip\n"
            "2026-10-01T10:00:00Z,GET,/api/accounts/1,200,12,s1,10.0.0.1\n"
            "2026-10-01T10:00:01Z,POST,/api/accounts/1/deposit,201,30,s1,10.0.0.1\n"
            "2026-10-01T10:00:02Z,GET,/api/accounts/2,404,5,s2,10.0.0.2\n")

ODD_CSV = ("fecha;verbo;url;codigo;tiempo;sid;cliente;origen;navegador\n"
           "04/12/2026 10:00:01;GET;/api/accounts/3;200;0.012;s-1;7;10.0.0.5;Mozilla/5.0\n"
           "04/12/2026 10:00:02;post;/api/accounts/3/deposit?x=1;201;0.030;s-1;7;10.0.0.5;Mozilla/5.0\n")


def run_main(*args, cwd=ROOT):
    env = {**os.environ, "PYTHONHASHSEED": "0"}
    return subprocess.run([sys.executable, "main.py", *map(str, args)], cwd=cwd, env=env,
                          capture_output=True, text=True)


# --- Detection ---

def test_detect_team_json():
    assert detect_format(SAMPLE)["formato"] == "json_equipo"


def test_detect_access_logs():
    combined, common = detect_format(COMBINED), detect_format(COMMON)
    assert combined["formato"] == common["formato"] == "access_log"
    assert "combined, with duration" in combined["detalle"]
    assert "common, without duration" in common["detalle"]


def test_detect_csv_and_unknown(tmp_path):
    (tmp_path / "a.csv").write_text(CSV_TEXT)
    (tmp_path / "b.txt").write_text("hola\nesto no es un log\n")
    (tmp_path / "c.txt").write_text("")
    assert detect_format(tmp_path / "a.csv")["formato"] == "csv"
    assert detect_format(tmp_path / "b.txt")["formato"] == "desconocido"
    assert detect_format(tmp_path / "c.txt")["formato"] == "desconocido"


def test_detect_otel_and_unknown_json(tmp_path):
    otel = {"spanId": "x", "startTimeUnixNano": "1793215436463604096",
            "attributes": {"http.request.method": "GET", "url.path": "/a"}}
    (tmp_path / "o.jsonl").write_text(json.dumps(otel) + "\n")
    (tmp_path / "j.jsonl").write_text(json.dumps({"when": 1, "verb": "GET"}) + "\n")
    assert detect_format(tmp_path / "o.jsonl")["formato"] == "otel"
    assert detect_format(tmp_path / "j.jsonl")["formato"] == "json_desconocido"


# --- Piezas ---

@pytest.mark.parametrize("path, expected", [
    ("/api/accounts/3", "/api/accounts/{id}"),
    ("/api/sessions/5398471e-a969-46d0-ac35-379a7e892f3d", "/api/sessions/{id}"),
    ("/api/accounts/3/transactions?page=2", "/api/accounts/{id}/transactions"),
    ("/api/users/me", "/api/users/me"),
    ("/", "/"),
])
def test_template_path(path, expected):
    assert template_path(path) == expected


def test_to_ms_guesses_the_unit():
    assert to_ms(["130", "20"]) == ([130.0, 20.0], "ms")
    assert to_ms(["130000", "20000"]) == ([130.0, 20.0], "us")
    assert to_ms(["0.130", "0.020"])[1] == "s"
    assert to_ms([None, None]) == ([None, None], "ms")
    assert to_ms(["5"], "s") == ([5000.0], "s")


def test_match_line_rejects_other_text():
    assert match_line("hola") is None
    assert match_line('1.2.3.4 - - [28/Oct/2026:19:23:56 +0000] "GET /a HTTP/1.1" 200 5')["path"] == "/a"


# --- Lectores ---

def test_access_log_combined():
    df, info = parse_access_log(COMBINED)
    assert list(df.columns) == CONTRACT_COLUMNS
    assert len(df) == 40 and info == {"lineas": 40, "descartadas": 0, "unidad_duracion": "ms"}
    first = df.iloc[0]
    assert (first["method"], first["endpoint"], first["status"]) == ("POST", "/api/sessions", 201)
    assert first["client_ip"] == "10.0.0.0" and first["user_agent"] == "Mozilla/5.0"
    assert first["duration_ms"] in (130.0, 202.0)
    assert str(df["timestamp"].dt.tz) == "UTC" and df["timestamp"].is_monotonic_increasing
    assert df["session_id"].isna().all()
    assert "/api/sessions/{id}" in set(df["endpoint"])


def test_access_log_common_has_no_duration_nor_agent():
    df, info = parse_access_log(COMMON)
    assert len(df) == 40 and info["unidad_duracion"] is None
    assert df["duration_ms"].isna().all() and df["user_agent"].isna().all()
    assert df["client_ip"].notna().all()


def test_access_log_counts_bad_lines(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text(COMBINED.read_text().splitlines()[0] + "\nbasura\n"
                    '1.2.3.4 - - [99/Xxx/2026:19:23:56 +0000] "GET /a HTTP/1.1" 200 5\n')
    df, info = parse_access_log(path)
    assert len(df) == 1 and info["lineas"] == 3 and info["descartadas"] == 2


def test_csv_by_column_names(tmp_path):
    path = tmp_path / "log.csv"
    path.write_text(CSV_TEXT)
    df, info = parse_csv(path)
    assert list(df.columns) == CONTRACT_COLUMNS and len(df) == 3 and info["descartadas"] == 0
    assert df["endpoint"].tolist() == ["/api/accounts/{id}", "/api/accounts/{id}/deposit", "/api/accounts/{id}"]
    assert df["session_id"].tolist() == ["s1", "s1", "s2"]
    assert df["status"].tolist() == [200, 201, 404]
    assert df["duration_ms"].tolist() == [12.0, 30.0, 5.0]


def test_csv_with_odd_names_needs_the_map(tmp_path):
    path = tmp_path / "raro.csv"
    path.write_text(ODD_CSV)
    df, info = parse_csv(path)
    # fecha and url are recognised by their name; verbo is not
    assert df.empty and info["faltan"] == ["metodo"]


def test_example_map_reads_the_odd_csv(tmp_path):
    path = tmp_path / "raro.csv"
    path.write_text(ODD_CSV)
    df, lectura = read_logs_report(path, universal=True, mapa_path=EXAMPLE_MAP)
    assert lectura["lector"] == "mapa" and lectura["peticiones"] == 2 and lectura["descartadas"] == 0
    assert df["method"].tolist() == ["GET", "POST"]
    assert df["path"].tolist() == ["/api/accounts/3", "/api/accounts/3/deposit"]
    assert pd.isna(df["query"].iloc[0]) and df["query"].iloc[1] == "x=1"
    assert df["endpoint"].tolist() == ["/api/accounts/{id}", "/api/accounts/{id}/deposit"]
    assert df["duration_ms"].tolist() == [12.0, 30.0]
    assert df["timestamp"].iloc[0] == pd.Timestamp("2026-12-04T10:00:01Z")
    assert (df["client_ip"].iloc[0], df["user_agent"].iloc[0], df["user_id"].iloc[0]) == (
        "10.0.0.5", "Mozilla/5.0", "7")


def test_json_map_with_nested_fields(tmp_path):
    lines = [{"t": 1793215436.5, "req": {"verb": "get", "url": "/x/12"}, "res": {"code": 200}},
             {"t": 1793215437.5, "req": {"verb": "post", "url": "/x"}, "res": {"code": 500}},
             {"otra": "cosa"}]
    path = tmp_path / "raro.jsonl"
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\n")
    mapa = tmp_path / "m.json"
    mapa.write_text(json.dumps({"formato": "json", "timestamp": "t", "metodo": "req.verb", "ruta": "req.url",
                                "estado": "res.code"}))
    df, lectura = read_logs_report(path, universal=False, mapa_path=mapa)
    assert lectura["formato"] == "json_desconocido" and lectura["lector"] == "mapa"
    assert lectura["peticiones"] == 2 and lectura["descartadas"] == 1
    assert df["endpoint"].tolist() == ["/x/{id}", "/x"] and df["status"].tolist() == [200, 500]


def test_bad_maps(tmp_path):
    bad = tmp_path / "m.yaml"
    bad.write_text("timestamp: t\nmetodo: m\n")
    with pytest.raises(MapaError, match="ruta"):
        check_required(load_mapa(bad))
    with pytest.raises(MapaError, match="cannot read"):
        load_mapa(tmp_path / "no_existe.yaml")
    bad.write_text("timestamp: t\nmetodo: m\nruta: r\ncolor: azul\n")
    with pytest.raises(MapaError, match="color"):
        load_mapa(bad)


def test_without_the_flag_reading_is_parse_logs():
    # Negative control: without --lector-universal, the access log is not read (as today) even if it is detected
    df, lectura = read_logs_report(COMBINED)
    assert lectura["formato"] == "access_log" and lectura["lector"] == "parse_logs"
    assert df.empty and lectura["descartadas"] == 40


def test_reading_report_fields():
    df, lectura = read_logs_report(SAMPLE)
    assert lectura["lector"] == "parse_logs" and not lectura["lector_universal"]
    assert lectura["peticiones"] == len(df) and lectura["lineas"] >= len(df)
    assert lectura["campos"]["sesion"] == len(df) and lectura["campos"]["ip"] == 0


# --- main.py: never an empty plan in silence, and the diagnostics ---

def test_main_zero_requests_is_an_error_without_plan(tmp_path):
    plan = tmp_path / "plan.jmx"
    result = run_main("--logs", COMBINED, "--output", plan)
    assert result.returncode == 2
    assert "no request has been read" in result.stderr
    assert "text access log" in result.stderr and "--lector-universal" in result.stderr
    assert not plan.exists() and not Path(f"{plan}.ai.json").exists()


def test_main_zero_requests_also_with_jar(tmp_path):
    plan = tmp_path / "plan.jmx"
    result = run_main("--logs", COMBINED, "--jar", "samples/demo-bankapp.jar", "--output", plan)
    assert result.returncode == 2 and not plan.exists()


def test_main_with_the_flag_reads_the_access_log(tmp_path):
    plan = tmp_path / "plan.jmx"
    # Without IA-07: the access log carries no sessions (ia3 integration: with IA-07 they are inferred, test below)
    result = run_main("--logs", COMBINED, "--lector-universal", "--no-inferir-sesiones", "--output", plan)
    assert result.returncode == 0, result.stderr
    assert "Logs: 40 requests" in result.stdout
    assert "WARNING: only 40 requests" in result.stdout
    assert "Diagnostics: format text access log" in result.stdout
    assert "groups: yes, no effect (the log has no sessions)" in result.stdout
    content = json.loads(Path(f"{plan}.ai.json").read_text(encoding="utf-8"))
    diagnostico = content["diagnostico"]
    assert diagnostico["lectura"]["lector"] == "access_log"
    assert diagnostico["lectura"]["campos"]["ip"] == 40
    assert diagnostico["mejoras"]["grupos"] == {"aplicada": True, "cambia_el_plan": False,
                                                "motivo": "the log has no sessions"}


def test_main_sin_ia_diagnostic_on_stdout_only(tmp_path):
    plan = tmp_path / "plan.jmx"
    result = run_main("--logs", "samples/access_sample.log", "--sin-ia", "--output", plan)
    assert result.returncode == 0, result.stderr
    assert "Improvements diagnostics: groups: no (turned off with --sin-ia)" in result.stdout
    assert "WARNING" not in result.stdout
    assert sorted(p.name for p in tmp_path.iterdir()) == ["plan.jmx"]


def test_main_jar_only_unchanged(tmp_path):
    plan = tmp_path / "plan.jmx"
    result = run_main("--jar", "samples/demo-bankapp.jar", "--output", plan)
    assert result.returncode == 0, result.stderr
    assert "Diagnostics:" not in result.stdout and plan.exists()


def test_main_bad_map_is_an_error(tmp_path):
    bad = tmp_path / "m.yaml"
    bad.write_text("timestamp: t\ncolor: azul\n")
    result = run_main("--logs", COMBINED, "--mapa-campos", bad, "--output", tmp_path / "p.jmx")
    assert result.returncode == 2 and "--mapa-campos" in result.stderr and "color" in result.stderr
    bad.write_text("timestamp: t\n")
    result = run_main("--logs", COMBINED, "--mapa-campos", bad, "--output", tmp_path / "p.jmx")
    assert result.returncode == 0 and "field map not used" in result.stdout


# --- Second pass (what the verifier refuted) ---

LINE = '10.0.0.1 - u1 [28/Oct/2026:19:00:00 +0000] "GET /api/users/5 HTTP/1.1" 200 546 "-" "Mozilla/5.0 (X11)"'


@pytest.mark.parametrize("line, agent", [
    (LINE + ' "-"', "Mozilla/5.0 (X11)"),                                          # Nginx main
    ("example.com:80 " + LINE, "Mozilla/5.0 (X11)"),                               # vhost_combined
    (LINE.replace("Mozilla/5.0 (X11)", 'Mozilla \\"q\\" x'), 'Mozilla "q" x'),       # comillas escapadas
    (LINE.replace(":00 +0000]", ":00.123 +0000]"), "Mozilla/5.0 (X11)"),           # milliseconds in the time
])
def test_access_log_variants(tmp_path, line, agent):
    path = tmp_path / "a.txt"
    path.write_text(line + "\n")
    assert detect_format(path)["formato"] == "access_log"
    df, info = parse_access_log(path)
    assert len(df) == 1 and info["descartadas"] == 0
    assert (df["client_ip"].iloc[0], df["user_agent"].iloc[0], df["endpoint"].iloc[0]) == (
        "10.0.0.1", agent, "/api/users/{id}")


def test_duration_unit_forced_by_a_map_with_only_the_unit(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("\n".join(f"{LINE} {s}" for s in (0, 1, 2)) + "\n")   # Apache %T, whole seconds
    df, lectura = read_logs_report(path, universal=True)
    assert lectura["unidad_duracion"] == "ms" and lectura["unidad_adivinada"]   # guessed (and wrong): it warns
    mapa = tmp_path / "m.yaml"
    mapa.write_text("unidad_duracion: s\n")
    df, lectura = read_logs_report(path, universal=True, mapa_path=mapa)
    assert df["duration_ms"].tolist() == [0.0, 1000.0, 2000.0]
    assert lectura["unidad_duracion"] == "s" and not lectura["unidad_adivinada"]


def test_map_ignored_on_the_team_format_says_so(tmp_path):
    mapa = tmp_path / "m.yaml"
    mapa.write_text("timestamp: t\nmetodo: m\nruta: r\n")
    df, lectura = read_logs_report(SAMPLE, mapa_path=mapa)
    assert lectura["lector"] == "parse_logs" and "formato: json" in lectura["mapa_ignorado"]


def test_unreadable_files(tmp_path):
    (tmp_path / "bin.log").write_bytes(b"\xff\xfe\x00\x81" * 100)
    for path in (tmp_path / "no_existe.log", tmp_path, tmp_path / "bin.log"):
        with pytest.raises(LecturaError):
            read_logs_report(path)


@pytest.mark.parametrize("target", ["no_existe.log", ".", "bin.log"])
def test_main_unreadable_file_is_a_clear_error(tmp_path, target):
    (tmp_path / "bin.log").write_bytes(b"\xff\xfe\x00\x81" * 100)
    result = run_main("--logs", tmp_path / target, "--output", tmp_path / "p.jmx")
    assert result.returncode == 2 and "Traceback" not in result.stderr and "ERROR" in result.stderr
    assert not (tmp_path / "p.jmx").exists()


def test_main_only_session_requests_is_an_error(tmp_path):
    line = {"timestamp": "2026-10-01T10:00:00Z", "sessionId": "s", "method": "POST",
            "endpoint": "/api/sessions", "path": "/api/sessions", "status": 201}
    log = tmp_path / "s.jsonl"
    log.write_text("\n".join(json.dumps(line) for _ in range(3)) + "\n")
    result = run_main("--logs", log, "--session", "--output", tmp_path / "p.jmx")
    assert result.returncode == 2 and "0 estados" in result.stderr
    assert not (tmp_path / "p.jmx").exists()


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def test_changes_the_plan_matches_the_plan_hash(tmp_path):
    """«changes the plan» of each improvement == the .jmx changes when only that improvement is turned off."""
    base = tmp_path / "base.jmx"
    assert run_main("--logs", SAMPLE, "--output", base).returncode == 0
    diagnostico = json.loads(Path(f"{base}.ai.json").read_text(encoding="utf-8"))["diagnostico"]["mejoras"]
    flags = {"grupos": "--no-visit-groups", "bodies": "--no-realistic-bodies", "habitual": "--no-habitual-traffic"}
    seen = set()
    for name, flag in flags.items():
        other = tmp_path / f"{name}.jmx"
        assert run_main("--logs", SAMPLE, flag, "--output", other).returncode == 0
        changed = _sha(other) != _sha(base)
        assert diagnostico[name]["cambia_el_plan"] == changed, name
        seen.add(changed)
    # the sample log has sessions and bodies: some improvement changes the plan
    assert True in seen


def test_access_log_with_ip_gets_inferred_sessions(tmp_path):
    """ia3 integration: the universal reader gives client_ip and user_agent, and IA-07 (off by default since the
    v2 bench, D-8 Addenda 6) infers the sessions with that key when asked to."""
    plan = tmp_path / "plan.jmx"
    result = run_main("--logs", COMBINED, "--lector-universal", "--inferir-sesiones", "--output", plan)
    assert result.returncode == 0, result.stderr
    assert "Inferred sessions: 40 requests in 12 sessions (key client_ip+user_agent)" in result.stdout
    assert "Logs: 40 requests, 12 sessions." in result.stdout
    assert "sessions yes" in result.stdout
