from __future__ import annotations

import logging
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from prime.errors import ConfigurationError, DataSourceError, SourceConfigurationError

logger = logging.getLogger(__name__)

QUERY_CONTRACTS: dict[str, set[str]] = {
    "payments": {
        "day", "revenue", "successful_payments", "failed_payments",
        "paid_subscriptions", "nonpositive_amounts", "duplicate_charges",
        "revenue_reconciliation_delta",
    },
    "subscriptions": {
        "day", "active_subscriptions", "new_subscriptions", "cancellations",
        "partner_telecom_cancellations", "cancellations_by_channel",
    },
    "transactions": {"day", "transactions", "invalid_transactions"},
    "sessions": {"day", "sessions", "invalid_sessions"},
    "support": {"day", "support_tickets"},
}


class SQLSource:
    """Loads daily aggregates from user-mapped SQL queries.

    Every query accepts :start_date and :end_date. The period is half-open:
    day >= start_date and day < end_date. Queries must return one row per Moscow day,
    including zero-activity days, with the aliases in QUERY_CONTRACTS.
    """

    def __init__(self, database_url: str, query_dir: Path, engine: Engine | None = None, *, schema: str = "prime"):
        if engine is None and not database_url:
            raise ConfigurationError("PRIME_DSN не задан. Получите строку через /db в боте курса и внесите в .env")
        self.schema = schema
        self.query_dir = query_dir
        if engine is None:
            url = database_url
            if url.startswith("postgresql://"):
                url = "postgresql+psycopg://" + url.removeprefix("postgresql://")
            try:
                engine = create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 10})
            except Exception as exc:
                raise ConfigurationError("Не удалось создать подключение к базе. Проверьте PRIME_DSN в .env") from exc
        self.engine = engine

    def _read_query(self, name: str) -> str:
        path = self.query_dir / f"{name}.sql"
        if not path.is_file():
            raise SourceConfigurationError(
                f"Нет {path}. Сначала настройте SQL-запрос по схеме учебной базы; см. queries/README.md"
            )
        query = path.read_text(encoding="utf-8").strip()
        if not query or not query.lstrip().lower().startswith(("select", "with")):
            raise SourceConfigurationError(f"{path} пуст или не начинается с SELECT/WITH")
        for parameter in (":start_date", ":end_date"):
            if parameter not in query:
                raise SourceConfigurationError(f"В {path} отсутствует параметр {parameter}")
        return query

    def fetch(self, start_date: date, end_date: date) -> dict[str, pd.DataFrame]:
        if end_date <= start_date:
            raise ValueError("end_date должен быть позже start_date")
        result: dict[str, pd.DataFrame] = {}
        params = {"start_date": start_date, "end_date": end_date}
        try:
            with self.engine.connect() as conn:
                conn.execute(text("SET TIME ZONE 'Europe/Moscow'"))
                # Keep the schema scoped to this transaction and quote it as one identifier.
                conn.execute(
                    text("SELECT set_config('search_path', 'pg_catalog,' || quote_ident(:schema), true)"),
                    {"schema": self.schema},
                )
                for name, required in QUERY_CONTRACTS.items():
                    query = self._read_query(name)
                    frame = pd.read_sql_query(text(query), conn, params=params)
                    missing = required - set(frame.columns)
                    if missing:
                        raise SourceConfigurationError(
                            f"SQL {name}.sql не вернул обязательные поля: {', '.join(sorted(missing))}"
                        )
                    frame["day"] = pd.to_datetime(frame["day"], utc=True, errors="coerce").dt.date
                    if frame["day"].isna().any():
                        raise SourceConfigurationError(f"SQL {name}.sql вернул некорректную дату")
                    if frame["day"].duplicated().any():
                        raise SourceConfigurationError(f"SQL {name}.sql должен возвращать одну строку на день")
                    if ((frame["day"] < start_date) | (frame["day"] >= end_date)).any():
                        raise SourceConfigurationError(f"SQL {name}.sql вернул строки за пределами запрошенного периода")
                    for col in required - {"day", "cancellations_by_channel"}:
                        frame[col] = pd.to_numeric(frame[col], errors="coerce")
                        if frame[col].isna().any():
                            raise SourceConfigurationError(
                                f"SQL {name}.sql вернул NULL или нечисловые значения в поле {col}; используйте COALESCE"
                            )
                    if name == "subscriptions":
                        frame["cancellations_by_channel"] = frame["cancellations_by_channel"].map(
                            lambda value: value if isinstance(value, dict) else {}
                        )
                    result[name] = frame.sort_values("day").reset_index(drop=True)
                    logger.info("source=%s rows=%d range=[%s,%s)", name, len(frame), start_date, end_date)
        except (SourceConfigurationError, ConfigurationError):
            raise
        except Exception as exc:
            # Do not log SQL parameters or driver exception text: connection errors may contain host/user details.
            logger.error("Учебная база недоступна: %s", type(exc).__name__)
            raise DataSourceError(f"Не удалось загрузить данные из учебной базы ({type(exc).__name__})") from exc
        return result

    @staticmethod
    def period_for_report(report_date: date) -> tuple[date, date]:
        event_day = report_date - timedelta(days=1)
        # Include event_day and four previous matching weekdays (event_day - 28 days).
        return event_day - timedelta(days=28), event_day + timedelta(days=1)
