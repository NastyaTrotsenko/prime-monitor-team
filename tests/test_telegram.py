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
