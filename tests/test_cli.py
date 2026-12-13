import argparse
import json

import pytest

from prime.cli import _output_path, _write_report_file, build_parser


def test_report_output_option_accepts_text_and_json(tmp_path):
    args = build_parser().parse_args([
        "report", "--date", "2026-08-24", "--cached",
        "--output", str(tmp_path / "defense.txt"),
    ])

    assert args.output == tmp_path / "defense.txt"
    assert args.cached is True


def test_output_file_writes_readable_text_and_json(tmp_path):
    payload = {
        "report_date": "2026-08-24", "event_date": "2026-08-23",
        "status": "ok", "metrics": {
            "revenue": 1234, "successful_payments": 10, "failed_payments": 1,
            "average_payment": 123.4, "active_subscriptions": 30,
            "new_subscriptions": 2, "cancellations": 1,
            "sessions": 100, "support_tickets": 4,
            "revenue_7d": 8000, "revenue_change_7d": 500,
        },
        "checks": [], "alerts": [], "external": {"available": False},
        "factor": {"reliable": True, "components": []},
    }

    text_path = tmp_path / "nested" / "defense.txt"
    json_path = tmp_path / "nested" / "defense.json"
    _write_report_file(payload, text_path)
    _write_report_file(payload, json_path)

    assert "ПРАЙМ — отчёт за 2026-08-24" in text_path.read_text(encoding="utf-8")
    assert json.loads(json_path.read_text(encoding="utf-8")) == payload


def test_output_path_rejects_unknown_extensions():
    with pytest.raises(argparse.ArgumentTypeError, match=r"\.txt или \.json"):
        _output_path("report.csv")


@pytest.mark.parametrize("command", [
    ["report", "--date", "2025-02-01", "--no-telegram"],
    ["replay", "--no-telegram"],
    ["backfill", "--start", "2025-01-07", "--end", "2025-02-01"],
])
def test_silent_command_does_not_notify_on_failure(monkeypatch, tmp_path, command):
    from unittest.mock import Mock
    from prime import cli

    monkeypatch.setattr("sys.argv", ["prime", *command])
    monkeypatch.setenv("LOCAL_DB_PATH", str(tmp_path / "test.sqlite"))
    monkeypatch.setattr(cli, "configure_logging", lambda path: None)
    notify = Mock()
    monkeypatch.setattr(cli, "send_failure_notice", notify)
    fail = Mock(side_effect=RuntimeError("test"))
    for name in ("process_report", "run_replay", "run_backfill"):
        monkeypatch.setattr(cli, name, fail)
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 1
    fail.assert_called_once()
    notify.assert_not_called()
