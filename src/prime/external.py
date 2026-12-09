from __future__ import annotations

import logging
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

import requests

logger = logging.getLogger(__name__)
CBR_URL = "https://www.cbr.ru/scripts/XML_daily.asp"


def fetch_cbr_usd(event_date: date, timeout_seconds: float = 10, retries: int = 3) -> dict[str, object]:
    """Return the Central Bank USD rate available for the requested historical date."""
    params = {"date_req": event_date.strftime("%d/%m/%Y")}
    last_error: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            response = requests.get(CBR_URL, params=params, timeout=timeout_seconds)
            response.raise_for_status()
            root = ET.fromstring(response.content)
            actual_date = datetime.strptime(root.attrib["Date"], "%d.%m.%Y").date()
            usd = next((node for node in root.findall("Valute") if node.findtext("CharCode") == "USD"), None)
            if usd is None:
                raise ValueError("В ответе Банка России нет USD")
            value = Decimal(usd.findtext("Value", "").replace(",", "."))
            nominal = Decimal(usd.findtext("Nominal", "1").replace(",", "."))
            rate = value / nominal
            return {
                "available": True,
                "source": "Банк России, официальный курс USD",
                "requested_for": event_date.isoformat(),
                "actual_date": actual_date.isoformat(),
                "usd_rub": float(rate),
                "note": "Банк России может вернуть курс последнего рабочего дня перед выходным.",
            }
        except (requests.RequestException, ET.ParseError, KeyError, ValueError, InvalidOperation) as exc:
            last_error = exc
            logger.warning("Ошибка внешнего API Банка России, попытка %d/%d: %s", attempt, retries, type(exc).__name__)
            if attempt < retries:
                time.sleep(min(2 ** (attempt - 1), 4))
    return {
        "available": False,
        "source": "Банк России",
        "requested_for": event_date.isoformat(),
        "error_type": type(last_error).__name__ if last_error else "UnknownError",
        "note": "Основной отчёт сформирован без внешнего показателя.",
    }


