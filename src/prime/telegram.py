from __future__ import annotations

import logging
from collections.abc import Iterator
import html
import time
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO
from typing import Any

import requests

from prime.storage import Storage
from prime.telegram_charts import factor_waterfall_png, revenue_trend_png

logger = logging.getLogger(__name__)


def _daily_change(current: Any, previous: Any) -> str:
    if current is None or previous is None:
        return "к предыдущему дню: н/д"
    base = Decimal(str(previous))
    delta = (Decimal(str(current)) - base).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    amount = f"{delta:+,.2f}".replace(",", " ").replace(".", ",").removesuffix(",00") if delta else "0"
    if not base:
        return f"{amount} ₽, процент н/д к предыдущему дню"
    rate = (delta * 100 / base).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    percent = f"{rate:+.2f}".replace(".", ",") if rate else "0,00"
    return f"{amount} ₽, {percent} % к предыдущему дню"


def _quality_lines(alert: dict[str, Any]) -> list[str]:
    labels = {
        "payment_volume": "Успешные платежи", "transaction_volume": "Транзакции",
        "session_volume": "Сессии", "payment_values": "Некорректные суммы",
        "duplicate_charges": "Подозрительные повторы списаний",
        "transaction_values": "Ошибки операций", "session_ranges": "Ошибки времени сессий",
        "revenue_reconciliation": "Расхождение при сверке выручки",
    }
    sources = {"payments": "платежи", "sessions": "сессии", "transactions": "транзакции",
               "support": "поддержка", "subscriptions": "подписки"}
    lines = []
    if any(c["check"].endswith("_volume") or c["check"] == "calendar_coverage"
           for c in alert.get("failures", [])):
        lines.append("Возможна неполная выгрузка данных.")
    for check in alert.get("failures", []):
        key, value = check["check"], check.get("value")
        if key == "calendar_coverage":
            missing = ", ".join(sources.get(item, "источник") for item in value or [])
            lines.append("• Нет строк за день" + (f" — {missing}" if missing else ""))
        elif key.endswith("_volume"):
            usual = check.get("baseline_median")
            lines.append(f"• {labels[key]}: {_count(value)}" + (f" при обычном уровне {_count(usual)}" if usual else ""))
        else:
            lines.append(f"• {labels.get(key, 'Проверка данных')}: {_count(value)}")
    if alert.get("payments_unreliable"):
        lines.append("Выручка скрыта. По этим данным нельзя судить о падении продаж.")
    return lines


def _business_alerts(payload: dict[str, Any]) -> list[dict[str, Any]]:
    if payload.get("status") != "ok":
        return []
    return [a for a in payload.get("alerts", []) if a.get("rule_key") != "data_quality"]


def _revenue_title(alert: dict[str, Any]) -> str:
    baseline = alert.get("previous_day", alert.get("baseline_median"))
    value = alert.get("value")
    if not baseline or value is None or value == baseline:
        return "Изменилась выручка"
    label = "Рост выручки" if value > baseline else "Падение выручки"
    percent = f"{abs(value / baseline - 1) * 100:.2f}".replace(".", ",")
    period = "за сутки" if "previous_day" in alert else "относительно медианы"
    return f"{label} на {percent} % {period}"


def _daily_failure_line(alert: dict[str, Any]) -> str:
    return f"Днём ранее: {_rate(alert['previous_day'])} · за сутки: {_signed_rate(alert['daily_difference'])}"


def _anomaly_lines(alert: dict[str, Any], metrics: dict[str, Any]) -> list[str]:
    rule = alert.get("rule_key")
    label, render = {
        "cancellation_surge": ("Массовые отмены подписок", _count),
        "revenue_deviation": ("Изменилась выручка", _money),
        "failed_payment_rate": ("Выросла доля неуспешных платежей", _rate),
    }.get(rule, (str(alert.get("title", "Изменение показателя")), _count))
    if rule == "revenue_deviation":
        label = _revenue_title(alert)
    lines = [
        f"🔴 <b>{html.escape(label)}</b>",
        f"За день: <b>{render(alert.get('value'))}</b> · обычно: {render(alert.get('baseline_median'))}",
    ]
    if rule == "revenue_deviation" and "previous_day" in alert:
        lines[1] = f"Днём ранее: {_money(alert['previous_day'])} · за день: <b>{_money(alert['value'])}</b>"
    if rule == "failed_payment_rate" and "daily_difference" in alert:
        lines.append(_daily_failure_line(alert))
    if rule == "cancellation_surge" and alert.get("dimension") == "partner_telecom":
        count = (metrics.get("cancellations_by_channel") or {}).get("partner_telecom")
        if count is not None:
            lines.append(f"Из них через partner_telecom: <b>{_integer(count)}</b>")
    return lines


def format_summary(report_date: date, payload: dict[str, Any], dashboard_url: str = "") -> str:
    metrics = payload.get("metrics", {})
    external = payload.get("external", {})
    event_date = date.fromisoformat(payload["event_date"]) if payload.get("event_date") else None
    quality_issue = payload.get("status") != "ok"
    comparison = None if quality_issue else metrics.get("revenue_previous_day")
    average = metrics.get("average_payment")
    average_label = f"{_number(average, 2)} ₽" if average is not None else "н/д"
    prior = metrics.get("average_payment_previous_day")
    if average is not None and prior is not None:
        average_label += f" (днём ранее {_number(prior, 2)} ₽)"
    alerts = _business_alerts(payload)
    lines = [
        "🚨 <b>АНОМАЛИЯ · ПРАЙМ</b>" if alerts else "📊 <b>ПРАЙМ · дневной отчёт</b>",
        f"🗓 События: <b>{event_date:%d.%m.%Y} МСК</b>" if event_date else "🗓 События: <b>дата не указана</b>",
        f"🧾 Отчёт: {report_date:%d.%m.%Y}",
    ]
    for alert in alerts:
        lines.extend(["", *_anomaly_lines(alert, metrics)])
    if quality_issue:
        lines.extend(["", "⚠️ <b>Проверка данных не пройдена</b>"])
        for alert in payload.get("alerts", []):
            if alert.get("rule_key") == "data_quality":
                lines.extend(_quality_lines(alert))
        lines.append("Бизнес-сигналы за этот день отключены до проверки выгрузки.")
    lines.extend([
        "", "💰 <b>Выручка и платежи</b>",
        f"• Выручка: <b>{_money(metrics.get('revenue'))}</b> "
        f"({_daily_change(metrics.get('revenue'), comparison)})",
        f"• Успешные платежи: {_integer(metrics.get('successful_payments'))}",
        f"• Средний платёж: {average_label}",
        "", "👥 <b>Подписки</b>",
        f"• Активные: {_integer(metrics.get('active_subscriptions'))}",
        f"• Новые: {_integer(metrics.get('new_subscriptions'))} · отмены: {_integer(metrics.get('cancellations'))}",
        "", "📆 <b>За последние 7 дней</b>",
        f"• Выручка: <b>{_money(metrics.get('revenue_7d'))}</b> ({_signed_money(metrics.get('revenue_change_7d'))} к предыдущим 7 дням)",
        f"• Отмены: {_integer(metrics.get('cancellations_7d'))}",
        f"• Сессии: {_integer(metrics.get('sessions_7d'))} · обращения в поддержку: {_integer(metrics.get('support_tickets_7d'))}",
    ])
    gaps = metrics.get("revenue_gaps", [])
    if gaps:
        dates = ", ".join(date.fromisoformat(x).strftime("%d.%m") for x in gaps)
        lines.append(f"⚠️ Пропуски в данных о выручке за {dates}. Сравнение недель недоступно.")
    if external.get("available"):
        lines.extend(["", f"💱 USD/RUB на {html.escape(str(external.get('actual_date', '—')))}: {_number(external.get('usd_rub'), 2)}"])
    else:
        lines.append("💱 Курс Банка России недоступен.")
    if dashboard_url:
        safe_url = html.escape(dashboard_url, quote=True)
        lines.extend(["", f"🔗 <a href=\"{safe_url}\">Открыть дашборд</a>"])
    if payload.get("factor", {}).get("reliable", True):
        lines.extend(["", "🧩 Ниже — графики выручки и факторов её изменения."])
    else:
        lines.extend(["", "Факторный анализ недоступен. " + html.escape(payload["factor"].get("note", ""))])
    return "\n".join(lines)[:4000]


def format_alert(alert: dict[str, Any], report_date: str, dashboard_url: str = "") -> str:
    event_day = date.fromisoformat(report_date) - timedelta(days=1)
    rule_key = alert.get("rule_key")
    if rule_key == "data_quality":
        lines = [
            "⚠️ <b>ПРАЙМ · Проблема качества данных</b>",
            f"События за {event_day:%d.%m.%Y} МСК · отчёт {date.fromisoformat(report_date):%d.%m.%Y}",
            "", *_quality_lines(alert), "",
            "Проверьте полноту выгрузки и повторите расчёт после исправления данных.",
        ]
        if dashboard_url:
            lines.append(f'🔗 <a href="{html.escape(dashboard_url, quote=True)}">Открыть дашборд</a>')
        return "\n".join(lines)
    title = {
        "revenue_deviation": "Изменилась выручка",
        "cancellation_surge": "Выросло число отмен",
        "failed_payment_rate": "Выросла доля неуспешных платежей",
    }.get(rule_key, alert.get("title", "Изменение показателя"))
    if rule_key == "revenue_deviation":
        title = _revenue_title(alert)
    metric = alert.get("metric")
    is_rate = metric == "failed_payment_rate"
    is_money = metric == "revenue"
    render_value = _rate if is_rate else _money if is_money else _count
    value = render_value(alert.get("value"))
    baseline = render_value(alert.get("baseline_median"))
    difference = _signed_rate(alert.get("difference")) if is_rate else _signed_money(alert.get("difference")) if is_money else _signed_count(alert.get("difference"))
    threshold = _signed_rate(alert.get("threshold")).lstrip("+") if is_rate else _money(alert.get("threshold")) if is_money else _count(alert.get("threshold"))
    baseline_count = alert.get("baseline_count")
    baseline_label = f"медиана {baseline} за {baseline_count} предыдущих таких же дней недели" if baseline_count else f"медиана {baseline} за предыдущие такие же дни недели"
    lines = [
        f"⚠️ <b>ПРАЙМ · {html.escape(str(title))}</b>",
        f"🗓 События: <b>{event_day:%d.%m.%Y} МСК</b> · отчёт: {date.fromisoformat(report_date):%d.%m.%Y}",
        "", f"Сейчас: <b>{value}</b>", f"Обычно: {baseline_label}",
        f"Отклонение: <b>{difference}</b> · порог: {threshold}",
    ]
    if is_rate and "daily_difference" in alert:
        lines[-1] = f"К медиане: <b>{difference}</b> · порог: {threshold}"
        lines.append(_daily_failure_line(alert))
    if rule_key == "revenue_deviation" and "previous_day" in alert:
        lines[4] = f"Днём ранее: {_money(alert['previous_day'])}"
        lines.append(f"Медиана этого дня недели: {baseline}")
    details = str(alert.get("details", ""))
    if "канал partner_telecom:" in details:
        channel = details.split("канал partner_telecom:", 1)[1].split(" отмен", 1)[0].strip()
        lines.append(f"Канал partner_telecom: {channel.replace(',', ' ')} отмен")
    action = {
        "cancellation_surge": "Проверьте массовые отключения по каналам и изменения условий у партнёров.",
        "failed_payment_rate": "Проверьте причины отказов и доступность платёжного шлюза.",
        "revenue_deviation": "Сравните число оплат и средний платёж, проверьте изменения тарифов.",
    }
    lines.extend(["", action.get(rule_key, "Проверьте источник изменения показателя.")])
    if dashboard_url:
        lines.append(f"🔗 <a href=\"{html.escape(dashboard_url, quote=True)}\">Открыть дашборд</a>")
    return "\n".join(lines)[:4000]


def _money(value: Any) -> str:
    return "н/д" if value is None else f"{float(value):,.0f} ₽".replace(",", " ")


def _signed_money(value: Any) -> str:
    return "н/д" if value is None else f"{float(value):+,.0f} ₽".replace(",", " ")


def _integer(value: Any) -> str:
    return "н/д" if value is None else f"{int(value):,}".replace(",", " ")


def _count(value: Any) -> str:
    if value is None:
        return "н/д"
    number = float(value)
    return _integer(number) if number.is_integer() else _number(number, 1)


def _signed_integer(value: Any) -> str:
    return "н/д" if value is None else f"{int(value):+,}".replace(",", " ")


def _signed_count(value: Any) -> str:
    if value is None:
        return "н/д"
    number = float(value)
    return _signed_integer(number) if number.is_integer() else f"{number:+,.1f}".replace(",", " ")


def _number(value: Any, decimals: int = 2) -> str:
    return "н/д" if value is None else f"{float(value):,.{decimals}f}".replace(",", " ")


def _rate(value: Any) -> str:
    return "н/д" if value is None else f"{float(value) * 100:.2f}%"


def _signed_rate(value: Any) -> str:
    return "н/д" if value is None else f"{float(value) * 100:+.2f} п.п."


class TelegramDeliveryError(RuntimeError):
    def __init__(self, method: str, cause: Exception | None):
        super().__init__(f"Telegram {method} failed ({type(cause).__name__})")
        response = getattr(cause, "response", None)
        self.status = response.status_code if response is not None else None


class TelegramClient:
    RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}

    def __init__(self, token: str, chat_id: str, timeout_seconds: float = 10, retries: int = 3):
        self.token = token
        self.chat_id = chat_id
        self.timeout_seconds = timeout_seconds
        self.retries = max(1, retries)

    def _post(self, method: str, *, text: str | None = None, image: bytes | None = None) -> None:
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        last_error: Exception | None = None
        for attempt in range(1, self.retries + 1):
            try:
                kwargs: dict[str, Any] = {"timeout": self.timeout_seconds}
                if image is None:
                    kwargs["json"] = {"chat_id": self.chat_id, "text": text, "parse_mode": "HTML"}
                else:
                    kwargs["data"] = {"chat_id": self.chat_id, "caption": text or "", "parse_mode": "HTML"}
                    kwargs["files"] = {"photo": ("prime-chart.png", BytesIO(image), "image/png")}
                response = requests.post(url, **kwargs)
                if response.status_code in self.RETRYABLE_STATUS_CODES:
                    if attempt < self.retries:
                        retry_after = 0
                        try:
                            retry_after = int(response.json().get("parameters", {}).get("retry_after", 0))
                        except (TypeError, ValueError, AttributeError):
                            pass
                        delay = retry_after or min(2 ** (attempt - 1), 4)
                        logger.warning(
                            "Временный ответ Telegram API (%d), повтор %d/%d через %d с",
                            response.status_code, attempt, self.retries, delay,
                        )
                        time.sleep(delay)
                        continue
                response.raise_for_status()
                body = response.json()
                if not body.get("ok"):
                    raise RuntimeError("Telegram API returned ok=false")
                return
            except requests.RequestException as exc:
                last_error = exc
                status_code = exc.response.status_code if exc.response is not None else None
                retryable = status_code is None or status_code in self.RETRYABLE_STATUS_CODES
                if retryable and attempt < self.retries:
                    delay = min(2 ** (attempt - 1), 4)
                    logger.warning(
                        "Временная ошибка Telegram API (%s), повтор %d/%d через %d с",
                        type(exc).__name__, attempt, self.retries, delay,
                    )
                    time.sleep(delay)
                    continue
                break
            except Exception as exc:
                last_error = exc
                break
        logger.error("Ошибка Telegram API после %d попыток: %s", self.retries, type(last_error).__name__ if last_error else "UnknownError")
        raise TelegramDeliveryError(method, last_error) from None

    def send(self, text: str) -> None:
        self._post("sendMessage", text=text)

    def send_photo(self, image: bytes, caption: str) -> None:
        self._post("sendPhoto", text=caption, image=image)


def summary_parts(
    storage: Storage, report_date: date, report: dict[str, Any], dashboard_url: str,
) -> Iterator[tuple[str, bytes | None]]:
    event_day = date.fromisoformat(report["event_date"])
    # Old SQLite reports predate the comparison field. Never bypass an explicit quality veto.
    if "revenue_previous_day" not in report["metrics"]:
        previous = storage.get_report(report_date - timedelta(days=1))
        if previous and previous.get("status", "ok") == "ok" and previous.get("event_date") == (event_day - timedelta(days=1)).isoformat():
            metrics = {**report["metrics"], "revenue_previous_day": previous["metrics"].get("revenue")}
            report = {**report, "metrics": metrics}
    yield format_summary(report_date, report, dashboard_url), None
    gaps = tuple(report["metrics"].get("revenue_gaps", []))
    marker = "🚨 <b>В отчёте есть аномалия</b>\n" if _business_alerts(report) else ""
    yield f"{marker}📈 <b>Выручка за 14 дней</b> · до {event_day:%d.%m.%Y}", revenue_trend_png(storage, event_day, gaps)
    factor = report.get("factor", {})
    if factor.get("reliable") and factor.get("components"):
        largest = max(factor["components"], key=lambda part: abs(part["impact"]))
        caption = (
            f"🧩 <b>Почему изменилась выручка</b> · сравнение двух недель до {event_day:%d.%m.%Y}. "
            f"Разница {_signed_money(factor['change'])}.\n"
            f"Самый большой вклад по модулю — {html.escape(largest['factor'].lower())} "
            f"({_signed_money(largest['impact'])})."
        )
        yield marker + caption, factor_waterfall_png(factor)


def flush_outbox(
    storage: Storage, token: str, chat_id: str, timeout_seconds: float = 10,
    dashboard_url: str = "", retries: int = 3,
) -> int:
    if not token or not chat_id:
        logger.info("Telegram не настроен; сообщения остаются в локальной очереди")
        return 0
    client = TelegramClient(token, chat_id, timeout_seconds, retries)
    sent = 0
    for message in storage.pending_messages():
        try:
            report_date = date.fromisoformat(message["report_date"])
            report = storage.get_report(report_date)
            if report is None:
                logger.error("В очереди Telegram нет сохранённого отчёта: %s", report_date)
                continue
            if message["kind"] in ("summary", "manual_summary"):
                for text, image in summary_parts(storage, report_date, report, dashboard_url):
                    if image is None:
                        client.send(text)
                    else:
                        client.send_photo(image, text)
            else:
                client.send(format_alert(message["body"], message["report_date"], dashboard_url))
            storage.mark_message_sent(message["message_key"])
            sent += 1
        except RuntimeError as exc:
            storage.mark_message_error(message["message_key"], type(exc).__name__)
            break
    return sent


def send_failure_notice(
    token: str, chat_id: str, report_date: date | None, error: Exception,
    timeout_seconds: float = 10, retries: int = 3,
) -> None:
    if not token or not chat_id:
        return
    label = report_date.isoformat() if report_date else "не определена"
    message = (
        "🚨 <b>ПРАЙМ · не удалось сформировать отчёт</b>\n"
        f"🗓 Дата отчёта: <b>{html.escape(label)}</b>\n"
        f"Причина: <code>{html.escape(type(error).__name__)}</code>\n\n"
        "Проверьте журнал запуска и доступность источников данных."
    )
    try:
        TelegramClient(token, chat_id, timeout_seconds, retries).send(message)
    except RuntimeError:
        logger.error("Не удалось отправить уведомление о сбое в Telegram")
