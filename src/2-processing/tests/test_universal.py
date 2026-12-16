"""The contract of log_parser/universal.py: parse_logs columns + client_ip and user_agent."""
import json

import pandas as pd

from log_parser.parser import COLUMNS, parse_logs
from log_parser.universal import CONTRACT_COLUMNS, ensure_contract, read_logs


def test_contract_columns_are_parse_logs_plus_two():
    assert CONTRACT_COLUMNS == list(COLUMNS.values()) + ["client_ip", "user_agent"]


def test_same_rows_and_values_as_parse_logs(log_file):
    base = parse_logs(log_file)
    df = read_logs(log_file)
    assert list(df.columns) == CONTRACT_COLUMNS
    assert len(df) == len(base) == 5
    pd.testing.assert_frame_equal(df[list(COLUMNS.values())], base)


def test_extra_columns_are_str_or_none(log_file):
    df = read_logs(log_file)
    for column in ("client_ip", "user_agent"):
        assert df[column].dtype == object
        assert all(value is None or (isinstance(value, str) and value) for value in df[column])
    # The team's JSON carries no IP: parse_logs does not keep it.
    assert all(value is None for value in df["client_ip"])


def test_user_agent_from_headers(tmp_path):
    line = {"timestamp": "2026-10-01T10:00:00Z", "sessionId": "s", "method": "GET",
            "endpoint": "/api/x", "path": "/api/x", "status": 200,
            "headers": {"User-Agent": ["Mozilla/5.0 prueba"]}}
    path = tmp_path / "ua.log"
    path.write_text(json.dumps(line) + "\n")
    df = read_logs(str(path))
    assert df["user_agent"].tolist() == ["Mozilla/5.0 prueba"]
    assert df["client_ip"].tolist() == [None]


def test_empty_log_keeps_contract_columns(tmp_path):
    path = tmp_path / "vacio.log"
    path.write_text("esto no es un log\n")
    df = read_logs(str(path))
    assert df.empty
    assert list(df.columns) == CONTRACT_COLUMNS


def test_ensure_contract_cleans_given_values():
    df = pd.DataFrame({"method": ["GET", "GET", "GET"], "client_ip": ["10.0.0.1", "", float("nan")],
                       "user_agent": [None, "  curl/8  ", ""]})
    out = ensure_contract(df)
    assert list(out.columns) == CONTRACT_COLUMNS
    assert out["client_ip"].tolist() == ["10.0.0.1", None, None]
    assert out["user_agent"].tolist() == [None, "curl/8", None]
