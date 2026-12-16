"""IA-07: infer the sessions of the requests that come in the log without session_id (traffic_model/sesiones.py)."""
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
    """[(minute, user_id, method, endpoint, session_id)] -> DataFrame with the columns infer_sessions uses."""
    return pd.DataFrame([{"timestamp": T0 + pd.Timedelta(minutes=m), "user_id": u, "method": method,
                          "endpoint": endpoint, "session_id": session} for m, u, method, endpoint, session in rows])


def test_gap_starts_a_new_session():
    df = log([(0, 7, "GET", "/a", None), (10, 7, "GET", "/b", None), (40, 7, "GET", "/c", None),
              (71, 7, "GET", "/d", None)])
    out, report = infer_sessions(df, gap_minutes=30)
    # 0→10: 10 min; 10→40: 30 min (it is not longer than 30); 40→71: 31 min, new session
    assert list(out["session_id"]) == ["inf-7-1", "inf-7-1", "inf-7-1", "inf-7-2"]
    assert report == {"filled": 4, "sessions": 2, "key": "user_id", "not_inferred": 0, "reason": None,
                      "shared_keys": []}


def test_login_starts_a_new_session():
    df = log([(0, 7, "GET", "/a", None), (1, 7, "POST", "/api/sessions", None), (2, 7, "GET", "/b", None),
              (3, 7, "POST", "/api/login", None), (4, 7, "GET", "/api/sessions", None)])
    out, _ = infer_sessions(df)
    # Only the POST to /api/sessions (the default) cuts; a GET to the same path, does not
    assert list(out["session_id"]) == ["inf-7-1", "inf-7-2", "inf-7-2", "inf-7-2", "inf-7-2"]
    out, _ = infer_sessions(df, login_endpoints=["/api/login"])
    assert list(out["session_id"]) == ["inf-7-1", "inf-7-1", "inf-7-1", "inf-7-2", "inf-7-2"]


def test_key_is_the_user_and_users_interleave():
    df = log([(0, 1, "GET", "/a", None), (1, 2, "GET", "/a", None), (2, 1, "GET", "/b", None),
              (3, 2.0, "GET", "/b", None)])
    out, _ = infer_sessions(df)
    assert list(out["session_id"]) == ["inf-1-1", "inf-2-1", "inf-1-1", "inf-2-1"]


def values(series):
    """The column as a list, with None instead of NaN (pandas 3 stores the Nones of a text column as NaN)."""
    return [None if pd.isna(value) else value for value in series]


def test_blank_sessions_count_as_empty_and_input_is_not_changed():
    df = log([(0, 7, "GET", "/a", None), (1, 7, "GET", "/b", ""), (2, 7, "GET", "/c", "  "),
              (3, None, "GET", "/d", None)])
    out, report = infer_sessions(df)
    assert values(out["session_id"]) == ["inf-7-1", "inf-7-1", "inf-7-1", None]
    assert report["filled"] == 3 and report["not_inferred"] == 1
    # The input DataFrame does not change
    assert values(df["session_id"]) == [None, "", "  ", None]


def test_a_log_with_any_real_session_is_not_inferred():
    """With a single real session in the log nothing is inferred, with any key: neither the logins/logouts of the user
    who has it, nor the visits of users who have none (decision of the hub, 04-12)."""
    df = log([(0, 7, "POST", "/api/sessions", None), (1, 7, "GET", "/a", "s-7"), (2, 7, "DELETE", "/x", None),
              (3, 9, "GET", "/b", None)])
    out, report = infer_sessions(df)
    assert out is df and report["filled"] == 0 and report["not_inferred"] == 3
    assert report["reason"] == "the log already has sessions: they are only inferred in a log without any"
    assert describe_inference(report) == ("none (the log already has sessions: they are only inferred in a log without "
                                          "any; 3 requests without a session)")
    # The same with the client_ip key
    df = log([(0, None, "POST", "/api/sessions", None), (1, None, "GET", "/a", "s-1")])
    df["client_ip"] = ["10.0.0.9", "10.0.0.1"]
    out, report = infer_sessions(df)
    assert out is df and report["filled"] == 0


def test_full_sessions_return_the_same_object():
    df = log([(0, 7, "GET", "/a", "s1"), (1, 8, "GET", "/b", "s2")])
    out, report = infer_sessions(df)
    assert out is df
    assert report["filled"] == 0 and report["reason"] == "every request carries a session"


def test_without_user_nor_ip_nothing_is_inferred():
    df = log([(0, None, "GET", "/a", None), (1, None, "GET", "/b", None)])
    out, report = infer_sessions(df)
    assert out is df
    assert report["key"] is None and report["filled"] == 0 and report["not_inferred"] == 2
    assert "nor client_ip" in describe_inference(report)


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
    """A userId "" or blank is not a user: the row is left without a session (it does not merge all the anonymous traffic)."""
    df = log([(0, "", "GET", "/a", None), (1, " ", "GET", "/b", None), (2, "anonymous", "GET", "/c", None)])
    out, report = infer_sessions(df)
    assert values(out["session_id"]) == [None, None, "inf-anonymous-1"]
    assert report["filled"] == 1 and report["not_inferred"] == 2
    df = log([(0, None, "GET", "/a", None), (1, None, "GET", "/b", None)])
    df["client_ip"] = ["", "10.0.0.1"]
    out, report = infer_sessions(df)
    assert values(out["session_id"])[0] is None and report["filled"] == 1


def test_shared_user_warning_changes_nothing():
    # 20 users with a visit of 2 requests and user 99 with 40 requests in a row (a shared account)
    rows = [(m, u, "GET", "/a", None) for u in range(20) for m in (u * 100, u * 100 + 1)]
    rows += [(5000 + m / 10, 99, "GET", "/b", None) for m in range(40)]
    out, report = infer_sessions(log(rows))
    assert report["shared_keys"] == ["99"]
    assert "WARNING, possible shared user: the inferred sessions may merge concurrent visits" \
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
    """The reference log carries a session in everything except login and logout, which carry no user: nothing to infer."""
    args = ["--logs", REFERENCE_LOG, "--jar", JAR, "--session", "--session-users", "1,2,3"]
    on = generate(args + ["--inferir-sesiones"], tmp_path / "on" / "plan.jmx")
    off = generate(args + ["--no-inferir-sesiones"], tmp_path / "off" / "plan.jmx")
    assert sha256(on) == sha256(off)
    assert sha256(str(on) + ".ai.json") == sha256(str(off) + ".ai.json")


def test_end_to_end_v2_without_sessions(tmp_path):
    """The consultancy's v2 variant (the reference log without sessionId): with --inferir-sesiones the sessions
    come back; without the flag (off by default, D-8 Addenda 6), the plan is that of --no-inferir-sesiones."""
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
    assert "Logs: 12811 requests, 0 sessions." in default
    assert not any(line.startswith("Inferred sessions") for line in default)
    inferred = [line for line in on if line.startswith("Inferred sessions: ")]
    assert len(inferred) == 1 and inferred[0].startswith(
        "Inferred sessions: 6921 requests in 244 sessions (key user_id); "
        "5890 requests without a key are left without a session. WARNING, possible shared user")
    assert "Logs: 12811 requests, 244 sessions." in on
    assert "Logs: 12811 requests, 0 sessions." in off
    assert not any(line.startswith("Inferred sessions") for line in off)
    # With --sin-ia it stays off, and --inferir-sesiones turns it on all the same (an explicit improvement wins)
    team = main_output(args + ["--sin-ia"], tmp_path / "team" / "plan.jmx")
    assert "Logs: 12811 requests, 0 sessions." in team
    assert not any(line.startswith("Inferred sessions") for line in team)
    assert sha256(tmp_path / "team" / "plan.jmx") == sha256(
        generate(args + ["--sin-ia", "--no-inferir-sesiones"], tmp_path / "team2" / "plan.jmx"))
    team_on = main_output(args + ["--sin-ia", "--inferir-sesiones"], tmp_path / "team_on" / "plan.jmx")
    assert "Logs: 12811 requests, 244 sessions." in team_on
    # The hourly curve comes back (without sessions, habitual.py cannot compute it)
    side_on = json.loads((tmp_path / "on" / "plan.jmx.ai.json").read_text(encoding="utf-8"))
    side_off = json.loads((tmp_path / "off" / "plan.jmx.ai.json").read_text(encoding="utf-8"))
    assert side_off["curve"] is None and side_on["curve"] is not None
    assert sha256(tmp_path / "on" / "plan.jmx") != sha256(tmp_path / "off" / "plan.jmx")


# main.py with a parse_logs that adds client_ip and user_agent to every row (as the T-L readers will):
# synthetic IP 10.0.0.(userId % 250), the rule of the consultancy's v7 variant; without a user, 10.0.0.0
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
    """With client_ip in every row, a log that already has sessions gives the same plan with the flag and without it:
    in a log with some real session nothing is inferred."""
    script = tmp_path / "with_ip.py"
    script.write_text(WITH_IP, encoding="utf-8")
    on, out_on = generate_with_ip(script, args + ["--inferir-sesiones"], tmp_path / "on" / "plan.jmx")
    off, _ = generate_with_ip(script, args + ["--no-inferir-sesiones"], tmp_path / "off" / "plan.jmx")
    assert sha256(on) == sha256(off)
    assert sha256(str(on) + ".ai.json") == sha256(str(off) + ".ai.json")
    assert any(line.startswith("Inferred sessions: none") for line in out_on.splitlines())


def test_users_without_sessions_in_a_log_with_sessions_do_not_change(tmp_path):
    """The reference log plus 200 logins with userId (10000-10199) and without sessionId: users without any real
    session in a log that does have them. The plan is the same with the flag and without it (second pass of the verifier)."""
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
    assert "Logs: 13011 requests, 2945 sessions." in on
    assert any(line.startswith("Inferred sessions: none (the log already has sessions") for line in on)
