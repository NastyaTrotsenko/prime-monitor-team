from types import SimpleNamespace

import pytest

from prime import subscriptions as sub
from prime.storage import Storage


@pytest.fixture
def setup(tmp_path):
    conn = sub.open_state(tmp_path / "members.sqlite")
    store = Storage(tmp_path / "reports.sqlite")
    for day in (20, 21, 22):
        with store.connect() as db:
            db.execute(
                "INSERT INTO outbox VALUES (?, ?, 'summary', '{}', ?, NULL)",
                (str(day), f"2026-08-{day}", "sent" if day < 22 else None),
            )
    return conn, store


def test_private_invite_stop_and_restart(setup):
    conn, store = setup
    token = sub.invite(conn, "Лиля")
    start = f"/start {token}"
    with conn:
        assert "личную ссылку" in sub.handle_command(conn, store, 2, "/start", "1")
        assert "уже приходит" in sub.handle_command(conn, store, 1, start, "1")
        assert "включена ✅" in sub.handle_command(conn, store, 2, start, "1")
        assert "личную ссылку" in sub.handle_command(conn, store, 3, start, "1")
        assert "уже включена" in sub.handle_command(conn, store, 2, "/start", "1")
        assert "выключена" in sub.handle_command(conn, store, 2, "/stop", "1")
        assert conn.execute("SELECT active FROM members").fetchone()[0] == 0
        assert "включена ✅" in sub.handle_command(conn, store, 2, "/start", "1")


def test_only_published_report_with_retry_and_independent_delivery(setup, monkeypatch):
    conn, store = setup
    calls = []
    def parts(storage, day, report, url):
        yield day.isoformat(), None
        yield "график", b"png"
    monkeypatch.setattr(sub, "summary_parts", parts)
    monkeypatch.setattr(store, "get_report", lambda day: {"report_date": day.isoformat()})
    for name, chat in (("Лиля", 2), ("Полина", 3)):
        token = sub.invite(conn, name)
        with conn:
            sub.handle_command(conn, store, chat, f"/start {token}", "1")
    member = lambda chat: conn.execute("SELECT * FROM members WHERE chat_id=?", (chat,)).fetchone()
    def fail(image, caption):
        raise RuntimeError("offline")
    client = SimpleNamespace(send=calls.append, send_photo=fail)
    with pytest.raises(RuntimeError):
        sub.deliver(conn, store, member(2), client, "")
    client.send_photo = lambda image, caption: calls.append(caption)
    sub.deliver(conn, store, member(2), client, "")
    sub.deliver(conn, store, member(2), client, "")
    sub.deliver(conn, store, member(3), client, "")
    assert calls == ["2026-08-21", "график", "2026-08-21", "график"]
    store.mark_message_sent("22")
    for chat in (2, 3):
        sub.deliver(conn, store, member(chat), client, "")
    assert calls[-4:] == ["2026-08-22", "график"] * 2


def test_group_cannot_claim_invite_and_poll_offset_survives_restart(setup, monkeypatch):
    conn, store = setup
    token = sub.invite(conn, "Полина")
    offsets = []
    sent = []
    def post(url, json, **kwargs):
        offsets.append(json["offset"])
        msg = {"chat": {"type": "group", "id": -4}, "from": {"id": 3}, "text": f"/start {token}"}
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {
            "ok": True, "result": [{"update_id": 41, "message": msg}] if not json["offset"] else []
        })
    monkeypatch.setattr(sub.requests, "post", post)
    monkeypatch.setattr(sub.TelegramClient, "send", lambda self, text: sent.append(text))
    cfg = SimpleNamespace(telegram_token="test", telegram_chat_id="1")
    sub.poll(conn, store, cfg)
    sub.poll(conn, store, cfg)
    assert offsets == [0, 42]
    assert sent == []
    assert conn.execute("SELECT chat_id FROM members").fetchone()[0] is None


def test_private_delivery_includes_only_published_alerts_once(setup):
    conn, store = setup
    token = sub.invite(conn, "Лиля")
    with conn:
        sub.handle_command(conn, store, 2, f"/start {token}", "1")
        conn.execute("UPDATE members SET last_report=3 WHERE chat_id=2")
    with store.connect() as db:
        db.execute("""INSERT INTO outbox VALUES
            ('issue', '2026-08-31', 'alert', '{"rule_key":"data_quality"}', NULL, NULL)""")
    calls = []
    client = SimpleNamespace(send=calls.append)

    def deliver():
        member = conn.execute("SELECT * FROM members WHERE chat_id=2").fetchone()
        sub.deliver(conn, store, member, client, "")

    deliver()
    assert not calls
    store.mark_message_sent("issue")
    deliver()
    deliver()
    assert len(calls) == 1
    assert "Проблема качества данных" in calls[0]
