from __future__ import annotations

from datetime import date, timedelta
from math import isclose
from statistics import median
from typing import Any

import pandas as pd

from prime.sql_source import QUERY_CONTRACTS

NUMERIC_FIELDS: dict[str, tuple[str, ...]] = {
    "payments": ("revenue", "successful_payments", "failed_payments", "paid_subscriptions", "nonpositive_amounts", "duplicate_charges", "revenue_reconciliation_delta"),
    "subscriptions": ("active_subscriptions", "new_subscriptions", "cancellations", "partner_telecom_cancellations"),
    "transactions": ("transactions", "invalid_transactions"),
    "sessions": ("sessions", "invalid_sessions"),
    "support": ("support_tickets",),
}


def combine_daily(batches: dict[str, pd.DataFrame], start_date: date, end_date: date) -> pd.DataFrame:
    """Join independent SQL aggregates on a calendar spine without hiding missing days."""
    calendar = pd.DataFrame({"day": pd.date_range(start_date, end_date - timedelta(days=1), freq="D").date})
    result = calendar
    for source, required in QUERY_CONTRACTS.items():
        frame = batches.get(source)
        if frame is None:
            frame = pd.DataFrame(columns=sorted(required))
        expected = QUERY_CONTRACTS[source]
        if not expected.issubset(frame.columns):
            raise ValueError(f"Источник {source} не соответствует SQL-контракту")
        selected = frame[["day", *NUMERIC_FIELDS[source]]].copy()
        if source == "subscriptions":
            selected["cancellations_by_channel"] = frame["cancellations_by_channel"].map(
                lambda value: value if isinstance(value, dict) else {}
            )
        selected[f"{source}_present"] = True
        result = result.merge(selected, on="day", how="left", validate="one_to_one")
        result[f"{source}_present"] = result[f"{source}_present"].fillna(False).astype(bool)
    for source, fields in NUMERIC_FIELDS.items():
        present = result[f"{source}_present"]
        for field in fields:
            result.loc[present, field] = result.loc[present, field].fillna(0)
    result["cancellations_by_channel"] = result["cancellations_by_channel"].map(
        lambda value: value if isinstance(value, dict) else {}
    )
    total_attempts = result["successful_payments"].fillna(0) + result["failed_payments"].fillna(0)
    result["failed_payment_rate"] = result["failed_payments"] / total_attempts.replace(0, pd.NA)
    return result


def _safe_number(value: Any) -> float | None:
    if pd.isna(value):
        return None
    return float(value)


def _weekday_baseline(daily: pd.DataFrame, event_day: date, field: str, weeks: int = 4) -> list[float]:
    history = daily[(daily["day"] < event_day) & (daily["day"].map(lambda d: d.weekday() == event_day.weekday()))]
    values = history[field].dropna().tail(weeks).astype(float).tolist()
    return values


def quality_checks(daily: pd.DataFrame, event_day: date, volume_drop_ratio: float) -> list[dict[str, Any]]:
    row = daily.loc[daily["day"] == event_day]
    if row.empty:
        return [{"check": "calendar_coverage", "passed": False, "severity": "error", "value": None,
                 "details": f"Нет строки за {event_day}; расчёт бизнес-алёртов заблокирован"}]
    current = row.iloc[0]
    checks: list[dict[str, Any]] = []

    missing = [source for source in QUERY_CONTRACTS if not bool(current[f"{source}_present"])]
    checks.append({
        "check": "calendar_coverage", "passed": not missing,
        "severity": "error" if missing else "info", "value": missing,
        "details": "Все источники вернули календарную строку" if not missing else "Нет календарной строки: " + ", ".join(missing),
    })

    for label, field in (
        ("payment_volume", "successful_payments"),
        ("transaction_volume", "transactions"),
        ("session_volume", "sessions"),
    ):
        baseline = _weekday_baseline(daily, event_day, field)
        value = _safe_number(current[field])
        expected = median(baseline) if baseline else None
        passed = value is not None and (expected is None or expected == 0 or value > expected * volume_drop_ratio)
        checks.append({
            "check": label, "passed": passed, "severity": "error" if not passed else "info",
            "value": value, "baseline_median": expected, "minimum_ratio": volume_drop_ratio,
            "details": "Объём сопоставим с тем же днём недели" if passed else "Объём заметно ниже медианы четырёх сопоставимых дней",
        })

    rate_checks = (
        # The source has a small, stable background of same-subscription retries.
        ("duplicate_charges", "duplicate_charges", "successful_payments", 0.002, 10.0),
        ("transaction_values", "invalid_transactions", "transactions", 0.01, 1.0),
        ("session_ranges", "invalid_sessions", "sessions", 0.01, 1.0),
    )
    value_checks = [("payment_values", "nonpositive_amounts")]
    for label, field in value_checks:
        value = _safe_number(current[field])
        passed = value is not None and value == 0
        checks.append({
            "check": label, "passed": passed, "severity": "error" if not passed else "info",
            "value": value, "threshold": 0,
            "details": "Ошибок не обнаружено" if passed else f"Найдено платежей с неположительной суммой: {value}",
        })

    for label, field, denominator_field, max_rate, absolute_floor in rate_checks:
        value = _safe_number(current[field])
        denominator = _safe_number(current[denominator_field])
        threshold = max(absolute_floor, (denominator or 0.0) * max_rate)
        passed = value is not None and value <= threshold
        ratio = value / denominator if value is not None and denominator else None
        checks.append({
            "check": label, "passed": passed, "severity": "error" if not passed else "info",
            "value": value, "denominator": denominator, "rate": ratio,
            "threshold": threshold, "maximum_rate": max_rate,
            "details": (
                f"Доля {ratio:.2%} в пределах допуска {max_rate:.2%}"
                if passed and ratio is not None
                else "Ошибок не обнаружено" if passed
                else f"Количество {value} выше допуска {threshold:.0f}"
            ),
        })

    delta = current.get("revenue_reconciliation_delta", 0)
    if pd.notna(delta):
        delta_num = float(delta)
        passed = abs(delta_num) <= max(1.0, abs(float(current["revenue"])) * 0.001)
    else:
        delta_num, passed = None, False
    checks.append({
        "check": "revenue_reconciliation", "passed": passed, "severity": "error" if not passed else "info",
        "value": delta_num, "tolerance": "max(1 RUB, 0.1% of revenue)",
        "details": "Сумма выручки совпадает с контрольной суммой источника" if passed else "Не сошлась выручка с контрольным агрегатом",
    })
    return checks


def calculate_metrics(daily: pd.DataFrame, event_day: date) -> tuple[dict[str, Any], dict[str, Any]]:
    row = daily.loc[daily["day"] == event_day]
    if row.empty:
        raise ValueError(f"Нет данных за event day {event_day}")
    current = row.iloc[0]
    period_start = event_day - timedelta(days=6)
    previous_start = event_day - timedelta(days=13)
    previous_end = event_day - timedelta(days=7)
    current_week = daily[(daily["day"] >= period_start) & (daily["day"] <= event_day)]
    previous_week = daily[(daily["day"] >= previous_start) & (daily["day"] <= previous_end)]

    def sum_field(frame: pd.DataFrame, field: str) -> float | None:
        if len(frame) != 7 or frame[field].isna().any():
            return None
        return float(frame[field].sum())

    def mean_field(frame: pd.DataFrame, field: str) -> float | None:
        if len(frame) != 7 or frame[field].isna().any():
            return None
        return float(frame[field].mean())

    def divide(numerator: float | None, denominator: float | None) -> float | None:
        if numerator is None or denominator is None or denominator <= 0:
            return None
        return numerator / denominator

    successful = _safe_number(current["successful_payments"])
    failed = _safe_number(current["failed_payments"])
    revenue = _safe_number(current["revenue"])
    active = _safe_number(current["active_subscriptions"])
    new_subscriptions = _safe_number(current["new_subscriptions"])
    cancellations = _safe_number(current["cancellations"])
    sessions = _safe_number(current["sessions"])
    support_tickets = _safe_number(current["support_tickets"])

    revenue_7d = sum_field(current_week, "revenue")
    successful_7d = sum_field(current_week, "successful_payments")
    failed_7d = sum_field(current_week, "failed_payments")
    active_7d_avg = mean_field(current_week, "active_subscriptions")
    new_subscriptions_7d = sum_field(current_week, "new_subscriptions")
    cancellations_7d = sum_field(current_week, "cancellations")
    current_channels = current.get("cancellations_by_channel", {})
    current_channels = current_channels if isinstance(current_channels, dict) else {}
    weekly_channels: dict[str, int] = {}
    if len(current_week) == 7 and current_week["subscriptions_present"].all():
        for channel_map in current_week["cancellations_by_channel"]:
            if isinstance(channel_map, dict):
                for channel, count in channel_map.items():
                    weekly_channels[str(channel)] = weekly_channels.get(str(channel), 0) + int(count)
    sessions_7d = sum_field(current_week, "sessions")
    support_tickets_7d = sum_field(current_week, "support_tickets")
    attempts_7d = (
        successful_7d + failed_7d
        if successful_7d is not None and failed_7d is not None else None
    )
    failed_payment_rate = divide(failed, successful + failed) if successful is not None and failed is not None and successful + failed else None
    failed_payment_rate_7d = divide(failed_7d, attempts_7d) if attempts_7d else None
    metrics: dict[str, Any] = {
        "revenue": revenue,
        "revenue_7d": revenue_7d,
        "successful_payments": int(successful) if successful is not None else None,
        "successful_payments_7d": successful_7d,
        "failed_payments": int(failed) if failed is not None else None,
        "failed_payments_7d": failed_7d,
        "average_payment": divide(revenue, successful),
        "average_payment_7d": divide(revenue_7d, successful_7d),
        "paid_subscriptions": int(_safe_number(current["paid_subscriptions"]) or 0),
        "active_subscriptions": int(active) if active is not None else None,
        "active_subscriptions_7d_avg": active_7d_avg,
        "active_subscriptions_7d_end": int(active) if active is not None else None,
        "new_subscriptions": int(new_subscriptions) if new_subscriptions is not None else None,
        "new_subscriptions_7d": new_subscriptions_7d,
        "cancellations": int(cancellations) if cancellations is not None else None,
        "cancellations_7d": cancellations_7d,
        "cancellations_by_channel": current_channels,
        "cancellations_by_channel_7d": weekly_channels if len(current_week) == 7 and current_week["subscriptions_present"].all() else None,
        "churn_daily": divide(cancellations, active),
        "churn_7d": divide(cancellations_7d, active_7d_avg),
        "sessions": int(sessions) if sessions is not None else None,
        "sessions_7d": sessions_7d,
        "support_tickets": int(support_tickets) if support_tickets is not None else None,
        "support_tickets_7d": support_tickets_7d,
        "failed_payment_rate": failed_payment_rate,
        "failed_payment_rate_7d": failed_payment_rate_7d,
        "revenue_per_active_subscription": divide(revenue, active),
        "revenue_per_active_subscription_7d": divide(revenue_7d, active_7d_avg),
        "sessions_per_active_subscription": divide(sessions, active),
        "sessions_per_active_subscription_7d": divide(sessions_7d, active_7d_avg),
    }
    factor = factor_analysis(current_week, previous_week)
    metrics["revenue_previous_7d"] = sum_field(previous_week, "revenue")
    metrics["revenue_change_7d"] = (
        revenue_7d - metrics["revenue_previous_7d"]
        if revenue_7d is not None and metrics["revenue_previous_7d"] is not None else None
    )
    return metrics, factor


def factor_analysis(current_week: pd.DataFrame, previous_week: pd.DataFrame) -> dict[str, Any]:
    """Exact three-factor decomposition of revenue = active subs × payments/sub × average payment."""
    model = "Средняя активная база × платежей на активную подписку × средний платёж"

    def unavailable(note: str) -> dict[str, Any]:
        return {"model": model, "reliable": False, "note": note, "components": []}

    required = ("revenue", "successful_payments", "active_subscriptions")
    if len(current_week) != 7 or len(previous_week) != 7:
        return unavailable("Для каскада нужны два полных семидневных периода.")
    if any(frame[field].isna().any() for frame in (current_week, previous_week) for field in required):
        return unavailable("В одном из недельных периодов есть неполные данные.")

    def totals(frame: pd.DataFrame) -> tuple[float, float, float] | None:
        revenue = float(frame["revenue"].sum())
        paid = float(frame["successful_payments"].sum())
        active = float(frame["active_subscriptions"].mean())
        if active <= 0 or paid <= 0:
            return None
        payment_per_active = paid / (active * len(frame))
        average_payment = revenue / paid
        return active, payment_per_active, average_payment

    old = totals(previous_week)
    new = totals(current_week)
    if old is None or new is None:
        return unavailable("Нужны положительные значения активной базы и успешных платежей в обоих периодах.")
    def revenue(parts: tuple[float, float, float]) -> float:
        active, ppa, avg = parts
        return active * ppa * avg * 7
    active_step = (new[0], old[1], old[2])
    ppa_step = (new[0], new[1], old[2])
    start_revenue, end_revenue = revenue(old), revenue(new)
    waterfall = [
        {"factor": "Изменение средней активной базы", "impact": revenue(active_step) - start_revenue},
        {"factor": "Изменение частоты платежей", "impact": revenue(ppa_step) - revenue(active_step)},
        {"factor": "Изменение среднего платежа", "impact": end_revenue - revenue(ppa_step)},
    ]
    actual_old = float(previous_week["revenue"].sum())
    actual_new = float(current_week["revenue"].sum())
    if not isclose(start_revenue, actual_old, rel_tol=1e-9, abs_tol=1.0) or not isclose(
        end_revenue, actual_new, rel_tol=1e-9, abs_tol=1.0
    ):
        return unavailable("Факторная модель не сходится с фактической недельной выручкой.")
    return {
        "model": model,
        "reliable": True,
        "previous_7d_revenue": actual_old,
        "current_7d_revenue": actual_new,
        "change": actual_new - actual_old,
        "components": waterfall,
        "previous_factors": {"active_subscriptions": old[0], "payments_per_active_subscription": old[1], "average_payment": old[2]},
        "current_factors": {"active_subscriptions": new[0], "payments_per_active_subscription": new[1], "average_payment": new[2]},
    }


def detect_anomalies(
    daily: pd.DataFrame,
    event_day: date,
    checks: list[dict[str, Any]],
    metrics: dict[str, Any],
    mad_multiplier: float,
    min_relative_change: float,
    failed_rate_min_absolute_change: float = 0.01,
    revenue_min_relative_change: float = 0.15,
    revenue_min_daily_change: float = 0.16,
    failed_rate_min_relative_change: float = 0.30,
) -> list[dict[str, Any]]:
    if any(not check["passed"] and check["severity"] == "error" for check in checks):
        return []
    row = daily.loc[daily["day"] == event_day].iloc[0]
    rules = [
        ("cancellation_surge", "cancellations", "Число отмен подписок резко выросло", row["cancellations"]),
        ("revenue_deviation", "revenue", "Резкое изменение выручки за сутки", row["revenue"]),
        ("failed_payment_rate", "failed_payment_rate", "Выросла доля неуспешных платежей", metrics["failed_payment_rate"]),
    ]
    alerts: list[dict[str, Any]] = []
    for rule_key, field, title, raw_value in rules:
        value = _safe_number(raw_value)
        baseline = _weekday_baseline(daily, event_day, field)
        if value is None or not baseline:
            continue
        center = median(baseline)
        # A zero center usually means there is no usable positive operating baseline yet.
        # Comparing a live value to zero would make the first days look anomalous.
        if center <= 0:
            continue
        deviations = [abs(x - center) for x in baseline]
        mad = median(deviations) if deviations else 0.0
        relative = revenue_min_relative_change if field == "revenue" else min_relative_change
        if field == "failed_payment_rate":
            relative = failed_rate_min_relative_change
        floor = max(center * relative, 1e-9)
        band = max(mad_multiplier * mad, floor)
        difference = value - center
        is_one_sided_increase = field in {"cancellations", "failed_payment_rate"}
        exceeds_band = difference > band if is_one_sided_increase else abs(difference) > band
        if not exceeds_band:
            continue
        if field == "failed_payment_rate":
            previous = daily.loc[daily["day"] == event_day - timedelta(days=1), field]
            prior = _safe_number(previous.iloc[0]) if not previous.empty else None
            if prior is None or isclose(difference, band, abs_tol=1e-12):
                continue
            delta = value - prior
            if delta <= failed_rate_min_absolute_change or isclose(delta, failed_rate_min_absolute_change, abs_tol=1e-12):
                continue
            alerts.append({
                "rule_key": rule_key, "dimension": "all", "title": title,
                "metric": field, "value": value, "previous_day": prior,
                "daily_difference": delta, "daily_threshold": failed_rate_min_absolute_change,
                "baseline_median": center, "difference": difference, "threshold": band,
                "baseline_mad": mad, "baseline_count": len(baseline),
                "details": (
                    f"Доля отказов выросла с {prior:.2%} до {value:.2%} за сутки "
                    f"({delta * 100:+.2f} п.п.), к медиане {center:.2%} рост {difference / center:.2%}"
                ),
            })
            continue
        if field == "revenue":
            # A persistent shift or a return to the usual level is not a new daily shock.
            previous = daily.loc[daily["day"] == event_day - timedelta(days=1), "revenue"]
            prior = _safe_number(previous.iloc[0]) if not previous.empty else None
            if prior is None or prior <= 0 or metrics.get("revenue_previous_day", prior) is None:
                continue
            delta = value - prior
            daily_limit = prior * revenue_min_daily_change
            if abs(delta) <= daily_limit or delta * difference <= 0:
                continue
            alerts.append({
                "rule_key": rule_key, "dimension": "all", "title": title,
                "metric": field, "value": value, "previous_day": prior,
                "difference": delta, "threshold": daily_limit, "baseline_median": center,
                "baseline_mad": mad, "baseline_count": len(baseline), "weekday_threshold": band,
                "details": (
                    f"За сутки {delta / prior:+.2%} (порог {revenue_min_daily_change:.2%}), "
                    f"к медиане этого дня недели {difference / center:+.2%}"
                ),
            })
            continue
        dimension = "partner_telecom" if rule_key == "cancellation_surge" and float(row["partner_telecom_cancellations"] or 0) >= value * 0.5 else "all"
        channel_context = (
            f"; канал partner_telecom: {float(row['partner_telecom_cancellations']):,.0f} отмен"
            if dimension == "partner_telecom" else ""
        )
        alerts.append({
            "rule_key": rule_key, "dimension": dimension, "title": title,
            "metric": field, "value": value, "baseline_median": center,
            "difference": difference, "threshold": band, "baseline_mad": mad,
            "baseline_count": len(baseline),
            "details": (
                f"{value:,.2f} против медианы {center:,.2f}; отклонение "
                f"{difference:+,.2f} превышает порог {band:,.2f} за "
                f"{len(baseline)} предыдущих таких же дней недели{channel_context}"
            ),
        })
    return alerts


def make_report_payload(report_date: date, event_date: date, metrics: dict[str, Any], checks: list[dict[str, Any]], alerts: list[dict[str, Any]], factor: dict[str, Any], external: dict[str, Any]) -> dict[str, Any]:
    return {
        "report_date": report_date.isoformat(), "event_date": event_date.isoformat(),
        "metrics": metrics, "checks": checks, "alerts": alerts, "factor": factor, "external": external,
    }
