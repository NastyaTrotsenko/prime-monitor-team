from datetime import date
from io import BytesIO

import requests
from PIL import Image

import prime.telegram as telegram
from prime.telegram import format_alert, format_summary
from prime.telegram import TelegramClient
from prime.telegram_charts import BG, CARD, factor_waterfall_png


def test_summary_includes_configured_dashboard_link():
    payload = {
        "event_date": "2026-08-23",
        "status": "ok",
        "metrics": {},
        "external": {"available": False},
        "factor": {"reliable": True},
    }

    message = format_summary(
        date(2026, 8, 24), payload, "https://dashboard.example.com"
    )

    assert '<a href="https://dashboard.example.com">Открыть дашборд</a>' in message
    assert "<b>ПРАЙМ · дневной отчёт</b>" in message
    assert "За последние 7 дней" in message


def test_summary_omits_dashboard_link_when_not_configured():
    payload = {"metrics": {}, "external": {}, "factor": {}}

    message = format_summary(date(2026, 8, 24), payload)

    assert "Дашборд:" not in message


def test_alert_is_readable_and_explains_baseline_threshold_and_dashboard():
    message = format_alert(
        {
            "rule_key": "cancellation_surge", "metric": "cancellations",
            "value": 400, "baseline_median": 250.5, "difference": 149.5,
            "threshold": 125.25, "baseline_count": 4,
            "details": "400 против медианы 250.50; канал partner_telecom: 300 отмен",
        },
        "2026-08-24", "https://dashboard.example.com/?a=1&b=2",
    )

    assert "<b>ПРАЙМ · Выросло число отмен</b>" in message
    assert "События: <b>23.08.2026 МСК</b>" in message
    assert "Обычно: медиана 250.5 за 4 предыдущих таких же дней недели" in message
    assert "Отклонение: <b>+149.5</b> · порог: 125.2" in message
    assert "Канал partner_telecom: 300 отмен" in message
    assert "&amp;" in message


def test_factor_chart_uses_dark_theme():
    png = factor_waterfall_png({
        "previous_7d_revenue": 1000,
        "current_7d_revenue": 1200,
        "change": 200,
        "components": [
            {"impact": 100}, {"impact": 50}, {"impact": 50},
        ],
    })
    image = Image.open(BytesIO(png)).convert("RGB")

    assert image.getpixel((0, 0)) == tuple(bytes.fromhex(BG[1:]))
    assert image.getpixel((50, 50)) == tuple(bytes.fromhex(CARD[1:]))


def test_telegram_retries_timeout_and_keeps_request_timeout(monkeypatch):
    calls = []

    class Response:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"ok": True}

    def fake_post(url, **kwargs):
        calls.append(kwargs)
        if len(calls) < 3:
            raise requests.Timeout("temporary timeout")
        return Response()

    monkeypatch.setattr(telegram.requests, "post", fake_post)
    monkeypatch.setattr(telegram.time, "sleep", lambda _delay: None)

    TelegramClient("token", "chat", timeout_seconds=2, retries=3).send("report")

    assert len(calls) == 3
    assert all(call["timeout"] == 2 for call in calls)
    assert all(call["json"] == {"chat_id": "chat", "text": "report", "parse_mode": "HTML"} for call in calls)


def test_telegram_retries_rate_limit_response(monkeypatch):
    calls = 0
    delays = []

    class Response:
        def __init__(self, status_code):
            self.status_code = status_code

        def raise_for_status(self):
            if self.status_code >= 400:
                error = requests.HTTPError("rate limited")
                error.response = self
                raise error

        def json(self):
            return {"ok": True} if self.status_code == 200 else {"parameters": {"retry_after": 3}}

    def fake_post(_url, **_kwargs):
        nonlocal calls
        calls += 1
        return Response(429 if calls == 1 else 200)

    monkeypatch.setattr(telegram.requests, "post", fake_post)
    monkeypatch.setattr(telegram.time, "sleep", delays.append)

    TelegramClient("token", "chat", retries=2).send("report")

    assert calls == 2
    assert delays == [3]


def test_telegram_does_not_retry_permanent_client_error(monkeypatch):
    calls = 0

    class Response:
        status_code = 400

        def raise_for_status(self):
            error = requests.HTTPError("bad request")
            error.response = self
            raise error

    def fake_post(_url, **_kwargs):
        nonlocal calls
        calls += 1
        return Response()

    monkeypatch.setattr(telegram.requests, "post", fake_post)

    try:
        TelegramClient("token", "chat", retries=3).send("report")
    except RuntimeError as error:
        assert "sendMessage failed" in str(error)
    else:
        raise AssertionError("Expected a permanent Telegram API error")

    assert calls == 1


def test_daily_change_in_summary():
    for current, previous, expected in [
        (12500, 10000, "+2 500 ₽, +25,00 %"),
        (75, 100, "-25 ₽, -25,00 %"),
        (1, 3, "-2 ₽, -66,67 %"),
        (0, 100, "-100 ₽, -100,00 %"),
        (10, 10, "0 ₽, 0,00 %"),
        (10, 0, "+10 ₽, процент н/д"),
        (None, 20, "к предыдущему дню: н/д"),
        (20, None, "к предыдущему дню: н/д"),
    ]:
        metrics = {"revenue": current, "revenue_previous_day": previous, "revenue_7d": 999}
        text = format_summary(date(2026, 8, 24), {"metrics": metrics, "external": {}, "factor": {}, "status": "ok"})
        assert expected in next(line for line in text.splitlines() if "Выручка:" in line)
        assert "999 ₽" in text


def test_archived_summary_requires_adjacent_day_and_respects_invalid_base(tmp_path):
    from prime.storage import Storage
    store = Storage(tmp_path / "test.sqlite")
    day = date(2026, 8, 24)
    report = {"status": "ok", "event_date": "2026-08-23", "metrics": {"revenue": 125}, "external": {}, "factor": {}}
    def summary():
        return next(telegram.summary_parts(store, day, report, ""))[0]
    assert "к предыдущему дню: н/д" in summary()
    prior = {"event_date": "2026-08-21", "metrics": {"revenue": 100}}
    store.get_report = lambda d: prior if d == date(2026, 8, 23) else None
    assert "к предыдущему дню: н/д" in summary()
    prior["event_date"] = "2026-08-22"
    assert "+25 ₽, +25,00 %" in summary()
    assert "revenue_previous_day" not in report["metrics"]
    report["metrics"]["revenue_previous_day"] = None
    assert "к предыдущему дню: н/д" in summary()


def test_quality_alert_explains_which_streams_are_incomplete():
    alert = {
        "rule_key": "data_quality", "payments_unreliable": True,
        "failures": [{"check": "session_volume", "baseline_median": 1000, "value": 0},
                     {"check": "transaction_volume", "baseline_median": 800, "value": 5}],
    }
    text = telegram.format_alert(alert, "2026-08-31")
    assert "неполная выгрузка" in text
    assert "Сессии: 0" in text and "Транзакции: 5" in text
    assert "Выручка скрыта" in text and "медиана н/д" not in text
    assert "30.08.2026" in text


def test_revenue_chart_masks_bad_point_but_keeps_real_zero(tmp_path):
    import pandas as pd
    from prime.storage import Storage
    from prime.telegram_charts import revenue_trend_png

    store = Storage(tmp_path / "chart.sqlite")
    day = date(2026, 4, 15)

    def draw(value, gaps):
        store.save_sources({"payments": pd.DataFrame([
            {"day": date(2026, 4, 14), "revenue": 500},
            {"day": day, "revenue": value},
            {"day": date(2026, 4, 16), "revenue": 510},
        ])})
        return revenue_trend_png(store, date(2026, 4, 16), gaps)

    hidden = draw(0, (day.isoformat(),))
    assert hidden == draw(250, (day.isoformat(),))
    assert hidden != draw(0, ())


def test_summary_highlights_all_rules_but_quality_vetoes_them():
    payload = {
        "status": "ok", "event_date": "2026-08-23",
        "metrics": {"cancellations_by_channel": {"partner_telecom": 13720}},
        "alerts": [
            dict(rule_key="cancellation_surge", value=14230, baseline_median=252, dimension="partner_telecom"),
            dict(rule_key="failed_payment_rate", value=0.2, baseline_median=0.03),
            dict(rule_key="revenue_deviation", value=4000000, baseline_median=2000000),
        ],
    }
    text = format_summary(date(2026, 8, 24), payload)
    assert text.startswith("🚨 <b>АНОМАЛИЯ")
    assert "14 230" in text and "252" in text and "13 720" in text
    assert "20.00%" in text and "4 000 000 ₽" in text
    assert text.index("Массовые отмены") < text.index("Выручка и платежи")
    payload["status"] = "data_quality_error"
    assert "АНОМАЛИЯ" not in format_summary(date(2026, 8, 24), payload)


def test_revenue_alert_uses_weekday_median_for_direction():
    for value, label in [(120, "Рост выручки"), (80, "Падение выручки")]:
        result = format_summary(date(2026, 8, 27), {
            "status": "ok", "metrics": {"revenue": value, "revenue_previous_day": value},
            "alerts": [dict(rule_key="revenue_deviation", baseline_median=100, value=value)],
        })
        assert f"{label} на 20,00 % относительно медианы" in result


def test_revenue_notification_explains_deviation_and_followup():
    message = format_alert(dict(
        rule_key="revenue_deviation", metric="revenue", value=1766977,
        baseline_median=2093725.5, threshold=314058.825, difference=-326748.5,
    ), "2026-08-27")
    assert "Падение выручки на 15,61 % относительно медианы" in message
    assert "порог" in message and "средний платёж" in message


def test_daily_revenue_uses_yesterday_in_both_messages():
    alert = dict(rule_key="revenue_deviation", metric="revenue", previous_day=1560929,
                 value=1810925, baseline_median=1574395.5, threshold=249748.64, difference=249996)
    summary = format_summary(date(2026, 3, 2), {"alerts": [alert], "status": "ok", "metrics": {}})
    notification = format_alert(alert, "2026-03-02")
    for text in (summary, notification):
        assert "Рост выручки на 16,02 % за сутки" in text
        assert "Днём ранее: 1 560 929 ₽" in text
    assert "1 574 396 ₽" in notification


def test_failed_payment_notification_distinguishes_rate_and_points():
    alert = dict(rule_key="failed_payment_rate", metric="failed_payment_rate",
                 previous_day=0.0275, value=0.0441, daily_difference=0.0166,
                 baseline_median=0.0319, difference=0.0122, threshold=0.00957)
    message = format_alert(alert, "2025-08-08")
    assert "порог: 0.96 п.п." in message
    summary = format_summary(date(2025, 8, 8), {"status": "ok", "alerts": [alert]})
    for text in [message, summary]:
        assert "Днём ранее: 2.75% · за сутки: +1.66 п.п." in text
