"""Private Telegram subscriptions for the daily reports published by the main job."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import secrets
import sqlite3
import time
from datetime import date
from pathlib import Path

import requests

from prime.config import Settings, get_settings
from prime.storage import Storage
from prime.telegram import TelegramClient, TelegramDeliveryError, format_alert, summary_parts

log = logging.getLogger(__name__)


def open_state(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS members (
            name TEXT PRIMARY KEY, invite_hash TEXT NOT NULL UNIQUE,
            chat_id INTEGER UNIQUE, active INTEGER NOT NULL DEFAULT 0,
            last_report INTEGER NOT NULL DEFAULT 0, delivered_parts INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS polling (
            id INTEGER PRIMARY KEY CHECK(id=1), offset INTEGER NOT NULL, updated REAL NOT NULL
        );
    """)
    return conn


def invite(conn: sqlite3.Connection, name: str) -> str:
    token = secrets.token_urlsafe(24)
    digest = hashlib.sha256(token.encode()).hexdigest()
    with conn:
        conn.execute("INSERT INTO members(name, invite_hash) VALUES (?, ?)", (name, digest))
    return token


def handle_command(conn, store, chat_id: int, text: str, owner: str) -> str | None:
    words = text.split()
    if not words or words[0] not in ("/start", "/stop"):
        return None
    if str(chat_id) == owner:
        return "Твой ежедневный отчёт уже приходит в этот чат."
    member = conn.execute("SELECT * FROM members WHERE chat_id=?", (chat_id,)).fetchone()
    if words[0] == "/stop":
        if member:
            conn.execute("UPDATE members SET active=0 WHERE chat_id=?", (chat_id,))
            return "Рассылка выключена. Чтобы снова получать отчёты, нажми /start."
        return "В этом чате подписка выключена."
    if member and member["active"]:
        return "Подписка уже включена. Следующий ежедневный отчёт придёт сюда."
    if not member and len(words) == 2:
        digest = hashlib.sha256(words[1].encode()).hexdigest()
        member = conn.execute(
            "SELECT * FROM members WHERE invite_hash=? AND chat_id IS NULL", (digest,),
        ).fetchone()
    if not member:
        return "Для подписки открой личную ссылку от Насти и нажми «Старт»."
    with store.connect() as reports:
        latest = reports.execute(
            "SELECT MAX(rowid) FROM outbox WHERE kind='summary' AND sent_at IS NOT NULL"
        ).fetchone()[0]
    conn.execute(
        "UPDATE members SET chat_id=?, active=1, last_report=?, delivered_parts=0 WHERE name=?",
        (chat_id, max(0, (latest or 0) - 1), member["name"]),
    )
    return "Подписка включена ✅ Готовые отчёты и графики будут приходить сюда. Отписаться можно через /stop."


def deliver(conn, store, member, client, dashboard_url: str):
    with store.connect() as reports:
        rows = reports.execute(
            """SELECT rowid, report_date, kind, body FROM outbox
               WHERE kind IN ('summary','alert') AND sent_at IS NOT NULL AND rowid>? ORDER BY rowid""",
            (member["last_report"],),
        ).fetchall()
    delivered_parts = member["delivered_parts"]
    for row in rows:
        day = date.fromisoformat(row["report_date"])
        if row["kind"] == "alert":
            parts = [(format_alert(json.loads(row["body"]), row["report_date"], dashboard_url), None)]
        else:
            report = store.get_report(day)
            if report is None:
                raise ValueError(f"Нет сохранённого отчёта за {day}")
            parts = summary_parts(store, day, report, dashboard_url)
        for index, (text, image) in enumerate(parts):
            if index < delivered_parts:
                continue
            if image is None:
                client.send(text)
            else:
                client.send_photo(image, text)
            with conn:
                conn.execute("UPDATE members SET delivered_parts=? WHERE chat_id=?", (index + 1, member["chat_id"]))
        with conn:
            conn.execute(
                "UPDATE members SET last_report=?, delivered_parts=0 WHERE chat_id=?",
                (row["rowid"], member["chat_id"]),
            )
        delivered_parts = 0


def poll(conn, store, settings: Settings):
    state = conn.execute("SELECT offset, updated FROM polling WHERE id=1").fetchone()
    # Telegram may restart update numbering after a week without incoming updates.
    offset = state["offset"] if state and time.time() - state["updated"] < 6 * 86400 else 0
    response = requests.post(
        f"https://api.telegram.org/bot{settings.telegram_token}/getUpdates",
        json={"offset": offset, "timeout": 20, "allowed_updates": ["message"]},
        timeout=(10, 32), allow_redirects=False,
    )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError("Telegram отклонил запрос обновлений")
    for update in payload["result"]:
        message = update.get("message", {})
        chat = message.get("chat", {})
        with conn:
            reply = None
            if chat.get("type") == "private" and chat["id"] == message.get("from", {}).get("id"):
                reply = handle_command(conn, store, chat["id"], message.get("text", ""), settings.telegram_chat_id)
            conn.execute(
                "INSERT OR REPLACE INTO polling VALUES (1, ?, ?)", (update["update_id"] + 1, time.time()),
            )
        if reply:
            try:
                TelegramClient(settings.telegram_token, str(chat["id"])).send(reply)
            except TelegramDeliveryError as exc:
                log.warning("Ответ на команду не доставлен (%s)", exc.status)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--invite", metavar="NAME")
    args = parser.parse_args()
    os.umask(0o077)
    conn = open_state(args.state)
    if args.invite:
        print(invite(conn, args.invite))
        return
    settings = get_settings()
    if not settings.telegram_enabled:
        parser.error("Нужны TELEGRAM_BOT_TOKEN и TELEGRAM_CHAT_ID")
    store = Storage(settings.local_db_path)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    while True:
        try:
            poll(conn, store, settings)
        except (requests.RequestException, ValueError, RuntimeError) as exc:
            # URLs in requests exceptions can contain the bot token.
            log.warning("Не удалось получить команды (%s)", type(exc).__name__)
            time.sleep(10)
        members = conn.execute("SELECT * FROM members WHERE active=1").fetchall()
        for member in members:
            client = TelegramClient(settings.telegram_token, str(member["chat_id"]))
            try:
                deliver(conn, store, member, client, settings.dashboard_url)
            except TelegramDeliveryError as exc:
                if exc.status == 403:
                    with conn:
                        conn.execute("UPDATE members SET active=0 WHERE chat_id=?", (member["chat_id"],))
                else:
                    log.warning("Доставка ожидает повтора (%s)", exc.status)
            except (OSError, sqlite3.Error, ValueError) as exc:
                log.warning("Ошибка подготовки отчёта (%s)", type(exc).__name__)


if __name__ == "__main__":
    main()
