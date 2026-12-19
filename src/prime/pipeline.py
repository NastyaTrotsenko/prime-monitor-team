from __future__ import annotations

import json
import logging
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from prime.analytics import calculate_metrics, combine_daily, detect_anomalies, make_report_payload, quality_checks
from prime.config import Settings
from prime.errors import DataSourceError
from prime.external import fetch_cbr_usd
from prime.sql_source import SQLSource
from prime.storage import Storage
from prime.telegram import flush_outbox

logger = logging.getLogger(__name__)


def _serialize_json(payload: dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def _prepare_sources(settings: Settings, report_date: date, source: SQLSource, storage: Storage) -> tuple[dict[str, Any], date, date]:
    start, end = source.period_for_report(report_date)
    batches = source.fetch(start, end)
    storage.save_sources(batches)
    return batches, start, end


def _payment_issue(checks: list[dict[str, Any]]) -> bool:
    # Two independent streams below their volume floor suggest a truncated export.
    failed = {c["check"] for c in checks if not c["passed"] and c["severity"] == "error"}
    if {"transaction_volume", "session_volume"} <= failed:
        return True
    for check in checks:
        if check["passed"] or check["severity"] != "error":
            continue
        if check["check"] in {"payment_volume", "payment_values", "duplicate_charges", "revenue_reconciliation"}:
            return True
        if check["check"] == "calendar_coverage" and (
            check.get("value") is None or "payments" in check["value"]
        ):
            return True
    return False


def _build_report(
    settings: Settings,
    report_date: date,
    batches: dict[str, Any],
    start: date,
    end: date,
    offline: bool = False,
) -> dict[str, Any]:
    event_date = report_date - timedelta(days=1)
    daily = combine_daily(batches, start, end)
    checks = quality_checks(daily, event_date, settings.volume_drop_ratio)
    # Check before masking so one bad day cannot change another day's baseline.
    history = {
        day: quality_checks(daily, day, settings.volume_drop_ratio)
        for day in (event_date - timedelta(days=i) for i in range(1, 14))
    }
    gaps = [day for day, results in history.items() if _payment_issue(results)]
    daily.loc[daily["day"].isin(gaps), [
        "revenue", "successful_payments", "failed_payments", "failed_payment_rate",
    ]] = float("nan")
    session_gaps = [
        day for day, results in history.items()
        if any(not c["passed"] and c["check"] in ("session_volume", "session_ranges") for c in results)
    ]
    daily.loc[daily["day"].isin(session_gaps), "sessions"] = float("nan")
    metrics, factor = calculate_metrics(daily, event_date)
    previous_day = event_date - timedelta(days=1)
    previous = daily.loc[daily["day"] == previous_day, "revenue"].dropna()
    metrics["revenue_previous_day"] = None
    metrics["average_payment_previous_day"] = None
    if not previous.empty:
        metrics["revenue_previous_day"] = float(previous.iloc[0])
        paid = daily.loc[daily["day"] == previous_day, "successful_payments"].iloc[0]
        if paid > 0:
            metrics["average_payment_previous_day"] = float(previous.iloc[0] / paid)
    alerts = detect_anomalies(
        daily, event_date, checks, metrics,
        settings.anomaly_mad_multiplier, settings.anomaly_min_relative_change,
        settings.failed_rate_min_absolute_change,
        failed_rate_min_relative_change=settings.failed_rate_min_relative_change,
        revenue_min_relative_change=settings.revenue_min_relative_change,
        revenue_min_daily_change=settings.revenue_min_daily_change,
    )
    failed_checks = [check for check in checks if not check["passed"] and check["severity"] == "error"]
    if failed_checks:
        names = [check["check"] for check in failed_checks]
        details = "; ".join(
            f"{check['check']}: {check['details']} (значение={check.get('value')}, "
            f"медиана={check.get('baseline_median', 'н/д')}, порог={check.get('minimum_ratio', check.get('tolerance', 'н/д'))})"
            for check in failed_checks
        )
        alerts = [{
            "rule_key": "data_quality",
            "dimension": "data_quality",
            "title": "Проблема качества данных",
            "metric": "data_quality",
            "value": len(failed_checks),
            "failures": failed_checks,
            "payments_unreliable": _payment_issue(failed_checks),
            "details": "Не интерпретируйте затронутые метрики до проверки источника. " + details,
        }]
        payment_issue = _payment_issue(failed_checks)
        session_issue = any(name in names for name in ("session_volume", "session_ranges")) or any(
            check["check"] == "calendar_coverage" and "sessions" in check.get("value", [])
            for check in failed_checks
        )
        if payment_issue:
            gaps.append(event_date)
            for name in (
                "revenue", "successful_payments", "failed_payments", "average_payment",
                "paid_subscriptions", "failed_payment_rate", "revenue_7d",
                "successful_payments_7d", "failed_payments_7d", "average_payment_7d",
                "failed_payment_rate_7d", "revenue_previous_7d", "revenue_change_7d",
                "revenue_per_active_subscription", "revenue_per_active_subscription_7d",
            ):
                metrics[name] = None
            factor = {**factor, "reliable": False, "components": [], "note": "Факторный анализ за период затронут проблемой платежных данных."}
        if session_issue:
            for name in (
                "sessions", "sessions_7d", "sessions_per_active_subscription",
                "sessions_per_active_subscription_7d",
            ):
                metrics[name] = None
        if any(check["check"] == "calendar_coverage" and "subscriptions" in check.get("value", []) for check in failed_checks):
            for name in (
                "active_subscriptions", "active_subscriptions_7d_avg", "active_subscriptions_7d_end",
                "new_subscriptions", "new_subscriptions_7d", "cancellations", "cancellations_7d",
                "cancellations_by_channel", "cancellations_by_channel_7d",
                "churn_daily", "churn_7d", "revenue_per_active_subscription",
                "revenue_per_active_subscription_7d", "sessions_per_active_subscription",
                "sessions_per_active_subscription_7d",
            ):
                metrics[name] = None
            factor = {**factor, "reliable": False, "components": [], "note": "Факторный анализ за период затронут проблемой данных по подпискам."}
        if any(check["check"] == "calendar_coverage" and "support" in check.get("value", []) for check in failed_checks):
            metrics["support_tickets"] = None
            metrics["support_tickets_7d"] = None
    metrics["revenue_gaps"] = [day.isoformat() for day in sorted(gaps)]
    external = (
        {"available": False, "source": "Банк России", "requested_for": event_date.isoformat(),
         "note": "Офлайн-режим: использованы локальные снимки; внешнее API не вызывалось."}
        if offline
        else fetch_cbr_usd(event_date, settings.http_timeout_seconds, settings.http_retries)
    )
    status = "ok" if all(check["passed"] for check in checks) else "data_quality_error"
    payload = make_report_payload(report_date, event_date, metrics, checks, alerts, factor, external)
    payload["status"] = status
    return payload


def process_report(
    settings: Settings,
    report_date: date,
    *,
    send_telegram: bool = True,
    queue_notifications: bool | None = None,
    replay_checkpoint: bool = False,
    manual_request: bool = False,
    batches: dict[str, Any] | None = None,
    source_period: tuple[date, date] | None = None,
    backfill: bool = False,
    cache_sources: bool = True,
    offline: bool = False,
) -> dict[str, Any]:
    logger.info("Запуск report report_date=%s event_date=%s", report_date, report_date - timedelta(days=1))
    storage = Storage(settings.local_db_path)
    if offline:
        start, end = SQLSource.period_for_report(report_date)
        batches = storage.load_sources(start, end)
        expected = {start + timedelta(days=offset) for offset in range((end - start).days)}
        incomplete = []
        for source_name in ("payments", "subscriptions", "transactions", "sessions", "support"):
            frame = batches.get(source_name)
            actual = set(frame["day"]) if frame is not None and "day" in frame else set()
            if actual != expected:
                incomplete.append(source_name)
        if incomplete:
            raise DataSourceError(
                "Локальный кеш не покрывает весь период отчёта для: " + ", ".join(incomplete)
                + ". Сначала выполните обычную загрузку, пока база доступна."
            )
    elif batches is None:
        source = SQLSource(settings.database_url, settings.sql_queries_dir, schema=settings.database_schema)
        batches, start, end = _prepare_sources(settings, report_date, source, storage)
    else:
        if source_period is None:
            raise ValueError("source_period обязателен вместе с заранее загруженными batches")
        start, end = source_period
        if cache_sources:
            storage.save_sources(batches)
    payload = _build_report(settings, report_date, batches, start, end, offline=offline)
    storage.save_report(
        report_date=report_date,
        event_date=report_date - timedelta(days=1),
        status=payload["status"],
        metrics=payload["metrics"], checks=payload["checks"], alerts=payload["alerts"],
        factor=payload["factor"], external=payload["external"],
        replay_checkpoint=replay_checkpoint,
        manual_request=manual_request and send_telegram and not offline and not backfill,
        close_after_days=settings.alert_close_after_days,
        manage_incidents=not backfill and not offline and queue_notifications is not False,
        queue_notifications=(not backfill if queue_notifications is None else queue_notifications),
    )
    _serialize_json(payload, settings.report_dir / f"report_{report_date.isoformat()}.json")
    bad_count = sum(not check["passed"] for check in payload["checks"])
    logger.info("Проверки %s: %s", report_date, ", ".join(
        f"{c['check']}={'OK' if c['passed'] else 'FAIL'}" for c in payload["checks"]
    ))
    logger.info("report_date=%s status=%s quality_issues=%d alerts=%d", report_date, payload["status"], bad_count, len(payload["alerts"]))
    if send_telegram and not backfill:
        delivered = flush_outbox(
            storage, settings.telegram_token, settings.telegram_chat_id,
            settings.http_timeout_seconds, settings.dashboard_url, settings.http_retries,
        )
        logger.info("telegram_messages_sent=%d", delivered)
    return payload


def run_replay(settings: Settings, send_telegram: bool = True) -> dict[str, Any] | None:
    storage = Storage(settings.local_db_path)
    next_date = storage.next_replay_date(settings.replay_start_date)
    if next_date > settings.replay_end_date:
        logger.info("replay: история обработана до %s; новых дат нет", settings.replay_end_date)
        # Retry any pending notifications left by a previous network failure.
        if send_telegram:
            flush_outbox(
                storage, settings.telegram_token, settings.telegram_chat_id,
                settings.http_timeout_seconds, settings.dashboard_url, settings.http_retries,
            )
        return None
    try:
        report = process_report(settings, next_date, send_telegram=send_telegram, queue_notifications=send_telegram, replay_checkpoint=True)
        logger.info("replay: успешно обработана дата %s", next_date)
        return report
    except Exception as exc:
        logger.error("replay: ошибка обработки даты %s (%s)", next_date, type(exc).__name__)
        raise


def run_backfill(settings: Settings, start_date: date, end_date: date) -> list[dict[str, Any]]:
    if end_date < start_date:
        raise ValueError("--end не может быть раньше --start")
    # Each report D consumes event days [D-29, D): the event date plus 28 baseline days.
    start_event = start_date - timedelta(days=29)
    end_event_exclusive = end_date
    source = SQLSource(settings.database_url, settings.sql_queries_dir, schema=settings.database_schema)
    batches = source.fetch(start_event, end_event_exclusive)
    Storage(settings.local_db_path).save_sources(batches)
    results: list[dict[str, Any]] = []
    total_days = (end_date - start_date).days + 1
    for offset in range(total_days):
        report_date = start_date + timedelta(days=offset)
        results.append(process_report(
            settings, report_date, send_telegram=False, batches=batches,
            source_period=(start_event, end_event_exclusive), backfill=True, cache_sources=False,
        ))
    logger.info("backfill: обработано дат=%d range=[%s,%s] telegram=disabled", len(results), start_date, end_date)
    return results


def format_console_report(payload: dict[str, Any]) -> str:
    metrics = payload["metrics"]
    def display(name: str) -> str:
        value = metrics.get(name)
        return "н/д" if value is None else str(value)

    lines = [
        f"ПРАЙМ — отчёт за {payload['report_date']} (события {payload['event_date']} МСК)",
        f"Статус данных: {payload['status']}",
        f"Выручка: {metrics['revenue'] if metrics['revenue'] is not None else 'н/д'} ₽",
        f"Платежи: успешных {display('successful_payments')}, неуспешных {display('failed_payments')}",
        f"Средний платёж: {metrics['average_payment'] if metrics['average_payment'] is not None else 'н/д'} ₽",
        f"Подписки: активных {display('active_subscriptions')}, новых {display('new_subscriptions')}, отмен {display('cancellations')}",
        f"Сессии: {display('sessions')}; обращения в поддержку: {display('support_tickets')}",
        "Выручка за 7 дней: "
        + (f"{metrics['revenue_7d']:.2f} ₽; изменение к прошлой неделе: {metrics['revenue_change_7d']:+.2f} ₽"
           if metrics.get("revenue_7d") is not None and metrics.get("revenue_change_7d") is not None
           else "н/д (качество платежных данных не подтверждено)"),
    ]
    lines.extend(f"ПРОВЕРКА {'OK' if check['passed'] else 'ОШИБКА'} {check['check']}: {check['details']}" for check in payload["checks"])
    if payload["alerts"]:
        lines.extend(f"АЛЁРТ {alert['title']}: {alert['details']}" for alert in payload["alerts"])
    else:
        lines.append("Аномалий по заданным правилам нет.")
    ext = payload["external"]
    lines.append(f"USD/RUB: {ext['usd_rub']} ({ext['actual_date']})" if ext.get("available") else "Внешние данные недоступны.")
    if payload["factor"].get("reliable", True):
        lines.append("Факторный анализ (7 дней):")
        lines.extend(f"  {part['factor']}: {part['impact']:+.2f} ₽" for part in payload["factor"]["components"])
    else:
        lines.append("Факторный анализ недостоверен из-за проблем с данными.")
    return "\n".join(lines)
