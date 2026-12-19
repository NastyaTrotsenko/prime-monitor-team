from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

import pandas as pd

logger = logging.getLogger(__name__)


def _json_default(value: Any) -> Any:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if hasattr(value, "item"):
        return value.item()
    raise TypeError(f"Cannot serialize {type(value).__name__}")


class Storage:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        return conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _initialize(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS source_daily (
                    source TEXT NOT NULL,
                    day TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (source, day)
                );
                CREATE TABLE IF NOT EXISTS reports (
                    report_date TEXT PRIMARY KEY,
                    event_date TEXT NOT NULL,
                    status TEXT NOT NULL,
                    metrics_json TEXT NOT NULL,
                    checks_json TEXT NOT NULL,
                    alerts_json TEXT NOT NULL,
                    factor_json TEXT NOT NULL,
                    external_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS incidents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    rule_key TEXT NOT NULL,
                    dimension TEXT NOT NULL,
                    opened_on TEXT NOT NULL,
                    last_seen TEXT NOT NULL,
                    closed_on TEXT,
                    payload TEXT NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_open_incident
                    ON incidents(rule_key, dimension) WHERE closed_on IS NULL;
                CREATE UNIQUE INDEX IF NOT EXISTS idx_incident_opening
                    ON incidents(rule_key, dimension, opened_on);
                CREATE TABLE IF NOT EXISTS outbox (
                    message_key TEXT PRIMARY KEY,
                    report_date TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    body TEXT NOT NULL,
                    sent_at TEXT,
                    last_error TEXT
                );
                CREATE TABLE IF NOT EXISTS replay_state (
                    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                    last_processed_date TEXT NOT NULL
                );
                """
            )

    def save_sources(self, batches: dict[str, pd.DataFrame]) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self.transaction() as conn:
            for source, frame in batches.items():
                for row in frame.to_dict(orient="records"):
                    day = row.pop("day").isoformat() if isinstance(row.get("day"), date) else str(row.pop("day"))
                    payload = json.dumps(row, default=_json_default, ensure_ascii=False, allow_nan=False)
                    conn.execute(
                        """INSERT INTO source_daily(source, day, payload, updated_at) VALUES (?, ?, ?, ?)
                           ON CONFLICT(source, day) DO UPDATE SET payload=excluded.payload, updated_at=excluded.updated_at""",
                        (source, day, payload, now),
                    )

    def load_sources(self, start_date: date, end_date: date) -> dict[str, pd.DataFrame]:
        batches: dict[str, list[dict[str, Any]]] = {}
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT source, day, payload FROM source_daily WHERE day >= ? AND day < ? ORDER BY day",
                (start_date.isoformat(), end_date.isoformat()),
            ).fetchall()
        for row in rows:
            payload = json.loads(row["payload"])
            payload["day"] = date.fromisoformat(row["day"])
            # Older local caches predate the optional channel-level cancellation breakdown.
            # Keep their daily subscription totals usable for offline reports.
            if row["source"] == "subscriptions":
                payload.setdefault("cancellations_by_channel", {})
            batches.setdefault(row["source"], []).append(payload)
        return {name: pd.DataFrame(records) for name, records in batches.items()}

    def get_last_processed(self) -> date | None:
        with self.connect() as conn:
            row = conn.execute("SELECT last_processed_date FROM replay_state WHERE singleton=1").fetchone()
        return date.fromisoformat(row[0]) if row else None

    def next_replay_date(self, start: date, end: date) -> date:
        """Skip only consecutive summaries already delivered by a manual report."""
        last = self.get_last_processed()
        day = max(start, last + timedelta(days=1)) if last else start
        with self.connect() as conn:
            while day <= end and conn.execute(
                "SELECT 1 FROM outbox WHERE message_key=? AND sent_at IS NOT NULL",
                (f"summary:{day.isoformat()}",),
            ).fetchone():
                day += timedelta(days=1)
        return day

    def save_report(
        self,
        *,
        report_date: date,
        event_date: date,
        status: str,
        metrics: dict[str, Any],
        checks: list[dict[str, Any]],
        alerts: list[dict[str, Any]],
        factor: dict[str, Any],
        external: dict[str, Any],
        replay_checkpoint: bool = False,
        close_after_days: int = 2,
        manage_incidents: bool = True,
        queue_notifications: bool = True,
        manual_request: bool = False,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self.transaction() as conn:
            # Replacing a report date is atomic: no partially written report survives a failure.
            conn.execute(
                """INSERT INTO reports VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(report_date) DO UPDATE SET event_date=excluded.event_date,
                   status=excluded.status, metrics_json=excluded.metrics_json,
                   checks_json=excluded.checks_json, alerts_json=excluded.alerts_json,
                   factor_json=excluded.factor_json, external_json=excluded.external_json,
                   created_at=excluded.created_at""",
                (
                    report_date.isoformat(), event_date.isoformat(), status,
                    json.dumps(metrics, default=_json_default, ensure_ascii=False, allow_nan=False),
                    json.dumps(checks, default=_json_default, ensure_ascii=False, allow_nan=False),
                    json.dumps(alerts, default=_json_default, ensure_ascii=False, allow_nan=False),
                    json.dumps(factor, default=_json_default, ensure_ascii=False, allow_nan=False),
                    json.dumps(external, default=_json_default, ensure_ascii=False, allow_nan=False), now,
                ),
            )

            if manage_incidents:
                active_keys = {(a["rule_key"], str(a.get("dimension", "all"))) for a in alerts}
                open_rows = conn.execute("SELECT id, rule_key, dimension, last_seen FROM incidents WHERE closed_on IS NULL").fetchall()
                open_lookup = {(row["rule_key"], row["dimension"]): row for row in open_rows}
                for rule_key, dimension in active_keys:
                    match = next((a for a in alerts if a["rule_key"] == rule_key and str(a.get("dimension", "all")) == dimension), {})
                    if (rule_key, dimension) in open_lookup:
                        last_seen = date.fromisoformat(open_lookup[(rule_key, dimension)]["last_seen"])
                        if event_date >= last_seen:
                            conn.execute(
                                "UPDATE incidents SET last_seen=?, payload=? WHERE id=?",
                                (event_date.isoformat(), json.dumps(match, ensure_ascii=False), open_lookup[(rule_key, dimension)]["id"]),
                            )
                    else:
                        conn.execute(
                            "INSERT OR IGNORE INTO incidents(rule_key, dimension, opened_on, last_seen, payload) VALUES (?, ?, ?, ?, ?)",
                            (rule_key, dimension, event_date.isoformat(), event_date.isoformat(), json.dumps(match, ensure_ascii=False)),
                        )
                        incident_id = conn.execute(
                            "SELECT id FROM incidents WHERE rule_key=? AND dimension=? AND opened_on=?",
                            (rule_key, dimension, event_date.isoformat()),
                        ).fetchone()[0]
                        if queue_notifications:
                            conn.execute(
                                "INSERT OR IGNORE INTO outbox(message_key, report_date, kind, body) VALUES (?, ?, 'alert', ?)",
                                (f"incident:{incident_id}", report_date.isoformat(), json.dumps(match, ensure_ascii=False)),
                            )

                # Keep an incident open through brief normal gaps; close after N valid dates.
                if status == "ok":
                    for key, row in open_lookup.items():
                        if key in active_keys:
                            continue
                        last_seen = date.fromisoformat(row["last_seen"])
                        if (event_date - last_seen).days >= close_after_days:
                            conn.execute("UPDATE incidents SET closed_on=? WHERE id=?", (event_date.isoformat(), row["id"]))

            if queue_notifications:
                day = report_date.isoformat()
                kind = "summary"
                key = f"summary:{day}"
                if manual_request and not replay_checkpoint and conn.execute(
                    "SELECT 1 FROM outbox WHERE message_key=? AND sent_at IS NOT NULL", (key,)
                ).fetchone():
                    last = conn.execute(
                        """SELECT report_date, sent_at FROM outbox
                           WHERE kind IN ('summary', 'manual_summary') AND sent_at IS NOT NULL
                           ORDER BY sent_at DESC, rowid DESC LIMIT 1"""
                    ).fetchone()
                    if last["report_date"] != day and not conn.execute(
                        "SELECT 1 FROM outbox WHERE kind='manual_summary' AND report_date=? AND sent_at IS NULL", (day,)
                    ).fetchone():
                        # Keep original delivery intact for replay and personal subscriptions.
                        kind = "manual_summary"
                        key = f"manual_summary:{day}:{last['sent_at']}"
                    elif last["report_date"] == day:
                        logger.info("Telegram: последняя отправленная сводка уже за %s, повтор пропущен", day)
                conn.execute(
                    "INSERT OR IGNORE INTO outbox(message_key, report_date, kind, body) VALUES (?, ?, ?, ?)",
                    (key, day, kind, json.dumps({"metrics": metrics, "status": status}, ensure_ascii=False)),
                )
            if replay_checkpoint:
                conn.execute(
                    """INSERT INTO replay_state(singleton, last_processed_date) VALUES (1, ?)
                       ON CONFLICT(singleton) DO UPDATE SET last_processed_date=excluded.last_processed_date""",
                    (report_date.isoformat(),),
                )

    def get_report(self, report_date: date) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM reports WHERE report_date=?", (report_date.isoformat(),)).fetchone()
        if not row:
            return None
        return {
            "report_date": row["report_date"], "event_date": row["event_date"], "status": row["status"],
            "metrics": json.loads(row["metrics_json"]), "checks": json.loads(row["checks_json"]),
            "alerts": json.loads(row["alerts_json"]), "factor": json.loads(row["factor_json"]),
            "external": json.loads(row["external_json"]), "created_at": row["created_at"],
        }

    def list_reports(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT report_date FROM reports ORDER BY report_date").fetchall()
        return [self.get_report(date.fromisoformat(row[0])) for row in rows if row]

    def pending_messages(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT message_key, report_date, kind, body FROM outbox WHERE sent_at IS NULL ORDER BY rowid"
            ).fetchall()
        return [dict(row) | {"body": json.loads(row["body"])} for row in rows]

    def mark_message_sent(self, message_key: str) -> None:
        with self.transaction() as conn:
            conn.execute(
                "UPDATE outbox SET sent_at=?, last_error=NULL WHERE message_key=?",
                (datetime.now(timezone.utc).isoformat(), message_key),
            )

    def mark_message_error(self, message_key: str, error_type: str) -> None:
        with self.transaction() as conn:
            conn.execute("UPDATE outbox SET last_error=? WHERE message_key=?", (error_type[:100], message_key))
