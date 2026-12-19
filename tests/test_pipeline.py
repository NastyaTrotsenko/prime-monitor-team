from datetime import date, timedelta

import pandas as pd
import pytest

from prime.config import Settings
from prime.pipeline import process_report
from prime.sql_source import QUERY_CONTRACTS
from prime.storage import Storage


@pytest.mark.parametrize("errors, expected", [(0, 60_000), (1, None)])
def test_cached_report_runs_without_database_or_http(tmp_path, errors, expected):
    report_date = date(2026, 8, 24)
    event_date = report_date - timedelta(days=1)
    start_date = event_date - timedelta(days=28)
    batches = {name: [] for name in QUERY_CONTRACTS}
    for offset in range(29):
        day = start_date + timedelta(days=offset)
        batches["payments"].append({
            "day": day, "revenue": 70_000, "successful_payments": 250,
            "failed_payments": 10, "paid_subscriptions": 240,
            "nonpositive_amounts": 0, "duplicate_charges": 0,
            "revenue_reconciliation_delta": 0,
        })
        batches["subscriptions"].append({
            "day": day, "active_subscriptions": 10_000, "new_subscriptions": 50,
            "cancellations": 250, "partner_telecom_cancellations": 20,
            "cancellations_by_channel": {"partner_telecom": 20, "organic": 230},
        })
        batches["transactions"].append({"day": day, "transactions": 260, "invalid_transactions": 0})
        batches["sessions"].append({"day": day, "sessions": 5_000, "invalid_sessions": 0})
        batches["support"].append({"day": day, "support_tickets": 60})

    batches["payments"][-2].update(revenue=60_000, nonpositive_amounts=errors)
    settings = Settings(
        database_url="", telegram_token="", telegram_chat_id="", dashboard_url="",
        local_db_path=tmp_path / "data" / "monitor.sqlite",
        sql_queries_dir=tmp_path / "queries", log_dir=tmp_path / "logs",
        report_dir=tmp_path / "reports", timezone="Europe/Moscow",
        replay_start_date=date(2026, 8, 5), replay_end_date=date(2026, 8, 31),
        volume_drop_ratio=0.5, anomaly_mad_multiplier=6.0,
        anomaly_min_relative_change=0.5, failed_rate_min_absolute_change=0.03,
        alert_close_after_days=2, http_timeout_seconds=10.0, http_retries=3,
    )
    storage = Storage(settings.local_db_path)
    storage.save_sources({name: pd.DataFrame(rows) for name, rows in batches.items()})

    report = process_report(
        settings, report_date, send_telegram=False, queue_notifications=False, offline=True
    )

    assert report["event_date"] == event_date.isoformat()
    assert report["metrics"]["revenue_previous_day"] == expected
    assert report["metrics"]["revenue_7d"] == (None if errors else 480_000)
    assert report["factor"]["reliable"] is (not errors)
    gaps = [(event_date - timedelta(days=1)).isoformat()] if errors else []
    assert report["metrics"]["revenue_gaps"] == gaps
    assert report["status"] == "ok"
    assert report["external"]["available"] is False
    assert storage.get_report(report_date)["metrics"]["revenue"] == 70_000
    assert (settings.report_dir / f"report_{report_date.isoformat()}.json").exists()
    assert storage.pending_messages() == []
    with storage.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM incidents").fetchone()[0] == 0


def test_truncated_export_blocks_revenue_even_if_payments_above_floor():
    from prime.pipeline import _payment_issue
    failed = [{"check": name, "passed": False, "severity": "error"}
              for name in ("transaction_volume", "session_volume")]
    assert _payment_issue(failed)
    assert not _payment_issue(failed[:1])


def test_silent_replay_never_queues_later_delivery(monkeypatch, tmp_path):
    from dataclasses import replace
    from prime.config import get_settings
    from prime.pipeline import run_replay
    settings = replace(get_settings(), local_db_path=tmp_path / "demo.sqlite")
    monkeypatch.setattr("prime.pipeline.process_report", lambda *args, **kwargs: kwargs)
    result = run_replay(settings, send_telegram=False)
    assert result["queue_notifications"] is False
    assert result["replay_checkpoint"] is True


def test_replay_after_manual_delivery(monkeypatch, tmp_path):
    from dataclasses import replace
    from datetime import date
    from prime.config import get_settings
    from prime.pipeline import run_replay
    from prime.storage import Storage

    settings = replace(get_settings(), local_db_path=tmp_path / "demo.sqlite",
                       replay_start_date=date(2026, 8, 14), replay_end_date=date(2026, 8, 31))
    store = Storage(settings.local_db_path)
    def save(day, **kwargs):
        from datetime import timedelta
        store.save_report(
            report_date=day, event_date=day - timedelta(days=1), status="ok",
            metrics={}, checks=[], alerts=[], factor={}, external={}, **kwargs,
        )
        return day

    monkeypatch.setattr("prime.pipeline.process_report",
                        lambda settings, day, send_telegram, **kw: save(day, **kw))
    assert run_replay(settings, send_telegram=False) == date(2026, 8, 14)
    save(date(2026, 8, 26), replay_checkpoint=True)
    save(date(2025, 8, 9), manual_request=True)
    assert store.get_last_processed() == date(2025, 8, 9)
    assert run_replay(settings) == date(2025, 8, 10)
    assert run_replay(settings) == date(2025, 8, 11)
    assert store.get_report(date(2025, 8, 11))["event_date"] == "2025-08-10"
    save(settings.replay_end_date, manual_request=True)
    assert run_replay(settings, send_telegram=False) is None
