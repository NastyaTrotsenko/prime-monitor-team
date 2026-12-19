from datetime import date

import pandas as pd
import pytest

from prime.storage import Storage


def test_reprocessing_is_idempotent_and_checkpoint_moves_atomically(tmp_path):
    storage = Storage(tmp_path / "monitor.sqlite")
    report_date = date(2026, 8, 24)
    alert = {"rule_key": "cancellation_surge", "dimension": "partner_telecom", "title": "Отмены"}
    args = dict(
        report_date=report_date, event_date=date(2026, 8, 23), status="ok",
        metrics={"revenue": 100}, checks=[], alerts=[alert], factor={"components": []}, external={"available": False},
        replay_checkpoint=True,
    )
    storage.save_report(**args)
    storage.save_report(**args)
    with storage.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM reports").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM incidents WHERE closed_on IS NULL").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 2
    assert storage.get_last_processed() == report_date


def test_open_incident_does_not_queue_daily_repeat_alerts(tmp_path):
    storage = Storage(tmp_path / "monitor.sqlite")
    alert = {"rule_key": "cancellation_surge", "dimension": "partner_telecom", "title": "Отмены"}
    common = dict(
        status="ok", metrics={}, checks=[], alerts=[alert], factor={}, external={},
    )
    storage.save_report(
        report_date=date(2026, 8, 23), event_date=date(2026, 8, 22), **common
    )
    storage.save_report(
        report_date=date(2026, 8, 24), event_date=date(2026, 8, 23), **common
    )

    with storage.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM incidents WHERE closed_on IS NULL").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM outbox WHERE kind='alert'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM outbox WHERE kind='summary'").fetchone()[0] == 2


def test_legacy_cached_subscriptions_load_without_channel_breakdown(tmp_path):
    storage = Storage(tmp_path / "monitor.sqlite")
    storage.save_sources({
        "subscriptions": pd.DataFrame([{
            "day": date(2026, 8, 23), "active_subscriptions": 100,
            "new_subscriptions": 4, "cancellations": 2,
            "partner_telecom_cancellations": 1,
        }]),
    })

    loaded = storage.load_sources(date(2026, 8, 23), date(2026, 8, 24))

    assert loaded["subscriptions"].iloc[0]["cancellations"] == 2
    assert loaded["subscriptions"].iloc[0]["cancellations_by_channel"] == {}


def test_backfill_does_not_enqueue_telegram_messages(tmp_path):
    storage = Storage(tmp_path / "monitor.sqlite")
    storage.save_report(
        report_date=date(2026, 8, 24), event_date=date(2026, 8, 23), status="ok",
        metrics={}, checks=[], alerts=[], factor={}, external={}, manage_incidents=False,
        queue_notifications=False,
    )
    assert storage.pending_messages() == []


def test_failed_transaction_rolls_back_all_writes(tmp_path):
    storage = Storage(tmp_path / "monitor.sqlite")
    with pytest.raises(RuntimeError):
        with storage.transaction() as conn:
            conn.execute(
                "INSERT INTO source_daily(source, day, payload, updated_at) VALUES (?, ?, ?, ?)",
                ("payments", "2026-08-23", "{}", "now"),
            )
            raise RuntimeError("simulated failure during day processing")
    with storage.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM source_daily").fetchone()[0] == 0


def test_manual_return_after_another_delivered_date(tmp_path, monkeypatch):
    from prime import telegram

    store = Storage(tmp_path / "demo.sqlite")
    sent = []
    monkeypatch.setattr(telegram, "summary_parts", lambda store, day, *args: [(str(day), None)])
    monkeypatch.setattr(telegram.TelegramClient, "send", lambda self, text: sent.append(text))

    def request(day, manual=True, notify=True):
        store.save_report(
            report_date=date(2026, 8, day), event_date=date(2026, 8, day - 1),
            status="ok", metrics={}, checks=[], alerts=[], factor={}, external={},
            manual_request=manual, queue_notifications=notify, replay_checkpoint=not manual,
        )

    def flush():
        return telegram.flush_outbox(store, "test", "test")

    request(23)
    assert flush() == 1
    request(3, notify=False)
    request(23)
    assert flush() == 0
    request(3)
    assert flush() == 1
    request(23)
    request(23)
    assert flush() == 1
    request(23)
    assert flush() == 0
    request(2)
    assert flush() == 1
    request(3, manual=False)
    assert flush() == 1
    request(3)
    assert flush() == 0
    assert sent == ["2026-08-23", "2026-08-03", "2026-08-23", "2026-08-02", "2026-08-03"]
    with store.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM reports").fetchone()[0] == 3
        assert conn.execute("SELECT COUNT(*) FROM outbox WHERE kind='summary'").fetchone()[0] == 3
