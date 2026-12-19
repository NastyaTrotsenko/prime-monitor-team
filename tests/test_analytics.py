from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

from prime.analytics import calculate_metrics, combine_daily, detect_anomalies, quality_checks
from prime.sql_source import QUERY_CONTRACTS


def make_batches(start: date, days: int = 35) -> dict[str, pd.DataFrame]:
    batches = {name: [] for name in QUERY_CONTRACTS}
    for offset in range(days):
        day = start + timedelta(days=offset)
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
    return {name: pd.DataFrame(rows) for name, rows in batches.items()}


def test_factor_decomposition_sums_to_weekly_revenue_change():
    start = date(2026, 1, 1)
    batches = make_batches(start)
    event_day = start + timedelta(days=34)
    payment_frame = batches["payments"]
    payment_frame.loc[payment_frame["day"] >= event_day - timedelta(days=6), "revenue"] = 85_000
    daily = combine_daily(batches, start, start + timedelta(days=35))
    _, factor = calculate_metrics(daily, event_day)
    assert round(sum(part["impact"] for part in factor["components"]), 6) == round(factor["change"], 6)


def test_missing_source_calendar_row_is_a_quality_error_and_suppresses_business_alerts():
    start = date(2026, 1, 1)
    batches = make_batches(start)
    event_day = start + timedelta(days=34)
    for source in ("payments", "transactions", "sessions"):
        batches[source] = batches[source][batches[source]["day"] != event_day]
    daily = combine_daily(batches, start, start + timedelta(days=35))
    checks = quality_checks(daily, event_day, 0.5)
    metrics, _ = calculate_metrics(daily, event_day)
    alerts = detect_anomalies(daily, event_day, checks, metrics, 6, 0.5)
    assert not next(check for check in checks if check["check"] == "calendar_coverage")["passed"]
    assert alerts == []


def test_price_change_is_visible_as_average_payment_factor():
    start = date(2026, 1, 1)
    batches = make_batches(start)
    event_day = start + timedelta(days=34)
    frame = batches["payments"]
    current_week = frame["day"] >= event_day - timedelta(days=6)
    frame.loc[current_week, "revenue"] = 81_250  # 250 successful payments × 325 RUB
    daily = combine_daily(batches, start, start + timedelta(days=35))
    metrics, factor = calculate_metrics(daily, event_day)
    assert metrics["average_payment"] == 325
    price_component = next(item for item in factor["components"] if item["factor"] == "Изменение среднего платежа")
    assert round(price_component["impact"], 2) == round(factor["change"], 2)


def test_cancellation_channel_breakdown_is_available_for_day_and_week():
    start = date(2026, 1, 1)
    batches = make_batches(start)
    event_day = start + timedelta(days=34)
    daily = combine_daily(batches, start, start + timedelta(days=35))

    metrics, _ = calculate_metrics(daily, event_day)

    assert metrics["cancellations_by_channel"] == {"partner_telecom": 20, "organic": 230}
    assert metrics["cancellations_by_channel_7d"] == {"partner_telecom": 140, "organic": 1_610}


def test_partial_payment_and_session_volume_is_flagged():
    start = date(2026, 1, 1)
    batches = make_batches(start)
    event_day = start + timedelta(days=34)
    batches["payments"].loc[batches["payments"]["day"] == event_day, "successful_payments"] = 50
    batches["payments"].loc[batches["payments"]["day"] == event_day, "revenue"] = 14_000
    batches["sessions"].loc[batches["sessions"]["day"] == event_day, "sessions"] = 0
    daily = combine_daily(batches, start, start + timedelta(days=35))
    checks = quality_checks(daily, event_day, 0.5)
    assert not next(check for check in checks if check["check"] == "payment_volume")["passed"]
    assert not next(check for check in checks if check["check"] == "session_volume")["passed"]


def test_mass_cancellations_trigger_an_alert_with_channel_context():
    start = date(2026, 1, 1)
    batches = make_batches(start)
    event_day = start + timedelta(days=34)
    subscriptions = batches["subscriptions"]
    subscriptions.loc[subscriptions["day"] == event_day, "cancellations"] = 14_000
    subscriptions.loc[subscriptions["day"] == event_day, "partner_telecom_cancellations"] = 13_000
    daily = combine_daily(batches, start, start + timedelta(days=35))
    checks = quality_checks(daily, event_day, 0.5)
    metrics, _ = calculate_metrics(daily, event_day)
    alerts = detect_anomalies(daily, event_day, checks, metrics, 6, 0.5)
    cancellation_alert = next(alert for alert in alerts if alert["rule_key"] == "cancellation_surge")
    assert cancellation_alert["dimension"] == "partner_telecom"
    assert cancellation_alert["threshold"] > 0
    assert cancellation_alert["baseline_count"] == 4
    assert "превышает порог" in cancellation_alert["details"]


def test_downward_changes_do_not_trigger_increase_alerts():
    start = date(2026, 1, 1)
    batches = make_batches(start)
    event_day = start + timedelta(days=34)
    subscriptions = batches["subscriptions"]
    subscriptions.loc[subscriptions["day"] == event_day, "cancellations"] = 0
    subscriptions.loc[subscriptions["day"] == event_day, "partner_telecom_cancellations"] = 0
    payments = batches["payments"]
    payments.loc[payments["day"] == event_day, "failed_payments"] = 0
    daily = combine_daily(batches, start, start + timedelta(days=35))
    checks = quality_checks(daily, event_day, 0.5)
    metrics, _ = calculate_metrics(daily, event_day)

    alerts = detect_anomalies(daily, event_day, checks, metrics, 6, 0.5)

    assert not {alert["rule_key"] for alert in alerts} & {"cancellation_surge", "failed_payment_rate"}


def test_zero_historical_median_does_not_create_startup_alerts():
    start = date(2026, 1, 1)
    batches = make_batches(start)
    event_day = start + timedelta(days=34)
    same_weekday_history = [event_day - timedelta(days=offset) for offset in (7, 14, 21, 28)]
    payments = batches["payments"]
    payments.loc[payments["day"].isin(same_weekday_history), "revenue"] = 0
    payments.loc[payments["day"].isin(same_weekday_history), "failed_payments"] = 0
    subscriptions = batches["subscriptions"]
    subscriptions.loc[subscriptions["day"].isin(same_weekday_history), "cancellations"] = 0
    daily = combine_daily(batches, start, start + timedelta(days=35))
    checks = quality_checks(daily, event_day, 0.5)
    metrics, _ = calculate_metrics(daily, event_day)

    alerts = detect_anomalies(daily, event_day, checks, metrics, 6, 0.5)

    assert alerts == []


def test_ordinary_day_has_no_business_alerts():
    start = date(2026, 1, 1)
    batches = make_batches(start)
    event_day = start + timedelta(days=34)
    daily = combine_daily(batches, start, start + timedelta(days=35))
    checks = quality_checks(daily, event_day, 0.5)
    metrics, _ = calculate_metrics(daily, event_day)
    assert detect_anomalies(daily, event_day, checks, metrics, 6, 0.5) == []


def test_small_background_quality_noise_does_not_fail_an_ordinary_day():
    start = date(2026, 1, 1)
    batches = make_batches(start)
    event_day = start + timedelta(days=34)
    batches["payments"].loc[batches["payments"]["day"] == event_day, "successful_payments"] = 6_209
    batches["payments"].loc[batches["payments"]["day"] == event_day, "duplicate_charges"] = 3
    batches["transactions"].loc[batches["transactions"]["day"] == event_day, "transactions"] = 13_256
    batches["transactions"].loc[batches["transactions"]["day"] == event_day, "invalid_transactions"] = 36
    batches["sessions"].loc[batches["sessions"]["day"] == event_day, "sessions"] = 16_221
    batches["sessions"].loc[batches["sessions"]["day"] == event_day, "invalid_sessions"] = 27
    daily = combine_daily(batches, start, start + timedelta(days=35))

    checks = quality_checks(daily, event_day, 0.5)

    assert all(check["passed"] for check in checks)


def test_material_invalid_quality_rates_fail():
    start = date(2026, 1, 1)
    batches = make_batches(start)
    event_day = start + timedelta(days=34)
    batches["payments"].loc[batches["payments"]["day"] == event_day, "successful_payments"] = 6_209
    batches["payments"].loc[batches["payments"]["day"] == event_day, "duplicate_charges"] = 50
    batches["transactions"].loc[batches["transactions"]["day"] == event_day, "transactions"] = 13_256
    batches["transactions"].loc[batches["transactions"]["day"] == event_day, "invalid_transactions"] = 200
    batches["sessions"].loc[batches["sessions"]["day"] == event_day, "sessions"] = 16_221
    batches["sessions"].loc[batches["sessions"]["day"] == event_day, "invalid_sessions"] = 200
    daily = combine_daily(batches, start, start + timedelta(days=35))

    checks = quality_checks(daily, event_day, 0.5)
    failed_checks = {check["check"] for check in checks if not check["passed"]}

    assert {"duplicate_charges", "transaction_values", "session_ranges"} <= failed_checks


def test_each_business_rule_can_trigger_independently():
    start = date(2026, 1, 1)
    day = start + timedelta(days=34)
    for source, field, value, rule in [
        ("subscriptions", "cancellations", 900, "cancellation_surge"),
        ("payments", "revenue", 25_000, "revenue_deviation"),
        ("payments", "revenue", 125_000, "revenue_deviation"),
        ("payments", "failed_payments", 80, "failed_payment_rate"),
    ]:
        batches = make_batches(start)
        batches[source].loc[34, field] = value
        daily = combine_daily(batches, start, day + timedelta(days=1))
        checks = quality_checks(daily, day, 0.5)
        metrics, _ = calculate_metrics(daily, day)
        assert [a["rule_key"] for a in detect_anomalies(daily, day, checks, metrics, 6, 0.5)] == [rule]


def test_revenue_threshold_is_strict_and_independent():
    start = date(2026, 1, 1)
    day = start + timedelta(days=34)
    batches = make_batches(start)
    batches["subscriptions"].loc[34, "cancellations"] = 310
    daily = combine_daily(batches, start, day + timedelta(days=1))

    def signals(value, minimum=0.15):
        daily.loc[daily.day == day, "revenue"] = value
        checks = quality_checks(daily, day, 0.5)
        metrics, _ = calculate_metrics(daily, day)
        return [a["rule_key"] for a in detect_anomalies(
            daily, day, checks, metrics, 6, 0.5, revenue_min_relative_change=minimum
        )]

    assert signals(80500) == signals(59500) == []
    assert signals(80501) == signals(59499) == []
    assert signals(81200) == signals(58800) == []
    assert signals(81201) == signals(58799) == ["revenue_deviation"]
    assert signals(81201, 0.20) == []
    yesterday = daily.day == day - timedelta(days=1)
    for previous in (91000, 110000, 0, float("nan")):
        daily.loc[yesterday, "revenue"] = previous
        assert signals(90000) == []
    daily.loc[yesterday, "revenue"] = 70000
    assert signals(80501, 0.20) == []
    for week, value in enumerate([60000, 65000, 75000, 80000], 1):
        daily.loc[daily.day == day - timedelta(weeks=week), "revenue"] = value
    assert signals(84000) == []


def test_failed_rate_requires_all_three_strict_limits():
    start = date(2026, 1, 1)
    day = start + timedelta(days=34)
    daily = combine_daily(make_batches(start), start, day + timedelta(days=1))

    def signals(previous, current, history=(0.03,) * 4):
        for week, rate in enumerate(history, 1):
            daily.loc[daily.day == day - timedelta(weeks=week), "failed_payment_rate"] = rate
        daily.loc[daily.day == day - timedelta(days=1), "failed_payment_rate"] = previous
        metrics = {"failed_payment_rate": current}
        return detect_anomalies(daily, day, [], metrics, 6, 0.5)

    assert signals(0.03, 0.04) == []  # Exactly one percentage point.
    assert signals(0.02, 0.039) == []  # Exactly 30% above the median.
    assert signals(0.02, 0.048, (0.027, 0.027, 0.033, 0.033)) == []  # Exactly six MAD.
    assert signals(float("nan"), 0.05) == []
    assert signals(0.07, 0.05) == []
    assert signals(0.0, 0.041)[0]["rule_key"] == "failed_payment_rate"
    assert signals(0.03, 0.041)[0]["daily_difference"] > 0.01
