from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from dotenv import load_dotenv


ROOT = Path(__file__).resolve().parents[2]


def _as_date(name: str, default: str) -> date:
    value = os.getenv(name, default).strip()
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{name} должен иметь формат YYYY-MM-DD") from exc


def _as_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError as exc:
        raise ValueError(f"{name} должен быть числом") from exc


def _as_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError as exc:
        raise ValueError(f"{name} должен быть целым числом") from exc


def _path(name: str, default: str) -> Path:
    value = Path(os.getenv(name, default)).expanduser()
    return value if value.is_absolute() else ROOT / value


@dataclass(frozen=True)
class Settings:
    database_url: str
    telegram_token: str
    telegram_chat_id: str
    dashboard_url: str
    local_db_path: Path
    sql_queries_dir: Path
    log_dir: Path
    report_dir: Path
    timezone: str
    replay_start_date: date
    replay_end_date: date
    volume_drop_ratio: float
    anomaly_mad_multiplier: float
    anomaly_min_relative_change: float
    failed_rate_min_absolute_change: float
    alert_close_after_days: int
    http_timeout_seconds: float
    http_retries: int
    database_schema: str = "prime"
    revenue_min_relative_change: float = 0.15
    revenue_min_daily_change: float = 0.16
    failed_rate_min_relative_change: float = 0.30

    @property
    def telegram_enabled(self) -> bool:
        return bool(self.telegram_token and self.telegram_chat_id)


def get_settings() -> Settings:
    load_dotenv(ROOT / ".env")
    settings = Settings(
        # The course bot issues PRIME_DSN; DATABASE_URL remains a compatibility alias.
        database_url=os.getenv("PRIME_DSN", os.getenv("DATABASE_URL", "")).strip(),
        database_schema=os.getenv("PRIME_SCHEMA", "prime").strip() or "prime",
        telegram_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
        telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", "").strip(),
        dashboard_url=os.getenv("DASHBOARD_URL", "").strip().rstrip("/"),
        local_db_path=_path("LOCAL_DB_PATH", "data/prime_monitor.sqlite"),
        sql_queries_dir=_path("SQL_QUERIES_DIR", "queries"),
        log_dir=_path("LOG_DIR", "logs"),
        report_dir=_path("REPORT_DIR", "reports"),
        timezone=os.getenv("TIMEZONE", "Europe/Moscow").strip(),
        replay_start_date=_as_date("REPLAY_START_DATE", "2025-01-07"),
        replay_end_date=_as_date("REPLAY_END_DATE", "2026-08-31"),
        volume_drop_ratio=_as_float("VOLUME_DROP_RATIO", 0.50),
        revenue_min_daily_change=_as_float("REVENUE_MIN_DAILY_CHANGE", 0.16),
        revenue_min_relative_change=_as_float("REVENUE_MIN_RELATIVE_CHANGE", 0.15),
        anomaly_mad_multiplier=_as_float("ANOMALY_MAD_MULTIPLIER", 6.0),
        anomaly_min_relative_change=_as_float("ANOMALY_MIN_RELATIVE_CHANGE", 0.50),
        failed_rate_min_absolute_change=_as_float("FAILED_RATE_MIN_ABSOLUTE_CHANGE", 0.01),
        failed_rate_min_relative_change=_as_float("FAILED_RATE_MIN_RELATIVE_CHANGE", 0.30),
        alert_close_after_days=_as_int("ALERT_CLOSE_AFTER_DAYS", 2),
        http_timeout_seconds=_as_float("HTTP_TIMEOUT_SECONDS", 10.0),
        http_retries=_as_int("HTTP_RETRIES", 3),
    )
    if settings.timezone != "Europe/Moscow":
        raise ValueError("Эта версия проекта считает дневные границы по Москве; задайте TIMEZONE=Europe/Moscow")
    if settings.dashboard_url:
        from urllib.parse import urlparse

        parsed_dashboard_url = urlparse(settings.dashboard_url)
        if parsed_dashboard_url.scheme not in {"http", "https"} or not parsed_dashboard_url.netloc:
            raise ValueError("DASHBOARD_URL должен быть полным адресом, начинающимся с http:// или https://")
    if settings.replay_start_date > settings.replay_end_date:
        raise ValueError("REPLAY_START_DATE не может быть позже REPLAY_END_DATE")
    if not 0 < settings.volume_drop_ratio < 1:
        raise ValueError("VOLUME_DROP_RATIO должен быть между 0 и 1")
    if settings.anomaly_mad_multiplier < 0 or settings.anomaly_min_relative_change < 0:
        raise ValueError("Пороги аномалий не могут быть отрицательными")
    if not 0 <= settings.revenue_min_daily_change <= 1:
        raise ValueError("REVENUE_MIN_DAILY_CHANGE должен быть от 0 до 1")
    if not 0 <= settings.revenue_min_relative_change <= 1:
        raise ValueError("REVENUE_MIN_RELATIVE_CHANGE должен быть от 0 до 1")
    if not 0 <= settings.failed_rate_min_absolute_change <= 1:
        raise ValueError("FAILED_RATE_MIN_ABSOLUTE_CHANGE должен быть от 0 до 1")
    if not 0 <= settings.failed_rate_min_relative_change < float("inf"):
        raise ValueError("FAILED_RATE_MIN_RELATIVE_CHANGE должен быть конечным и неотрицательным")
    if settings.http_timeout_seconds <= 0 or settings.http_retries < 1:
        raise ValueError("HTTP_TIMEOUT_SECONDS должен быть положительным, HTTP_RETRIES — не меньше 1")
    if settings.alert_close_after_days < 1:
        raise ValueError("ALERT_CLOSE_AFTER_DAYS должен быть не меньше 1")
    return settings
