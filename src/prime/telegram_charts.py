from __future__ import annotations

from datetime import date, timedelta
from io import BytesIO
from typing import Any

import pandas as pd
from PIL import Image, ImageDraw, ImageFont

from prime.storage import Storage

WIDTH, HEIGHT = 1200, 680
BG = "#0C1218"
CARD = "#18232D"
INK = "#E8EEF3"
MUTED = "#A0ADB8"
GRID = "#2C3945"
GREEN = "#41C978"
DARK_GREEN = "#27A85B"
RED = "#FF727A"
BLUE = "#73A9F5"


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        [
            "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "C:/Windows/Fonts/arialbd.ttf",
        ]
        if bold
        else [
            "/System/Library/Fonts/Supplemental/Arial.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "C:/Windows/Fonts/arial.ttf",
        ]
    )
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _canvas(title: str, subtitle: str) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    image = Image.new("RGB", (WIDTH, HEIGHT), BG)
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((24, 24, WIDTH - 24, HEIGHT - 24), radius=28, fill=CARD)
    draw.text((64, 54), title, font=_font(34, bold=True), fill=INK)
    draw.text((64, 105), subtitle, font=_font(19), fill=MUTED)
    return image, draw


def _png(image: Image.Image) -> bytes:
    buffer = BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def _money(value: float) -> str:
    return f"{value:,.0f} руб.".replace(",", " ")


def revenue_trend_png(storage: Storage, event_day: date, gaps: tuple[str, ...] = ()) -> bytes:
    """Render saved daily payment data as an inline Telegram chart."""
    start = event_day - timedelta(days=13)
    batches = storage.load_sources(start, event_day + timedelta(days=1))
    payments = batches.get("payments", pd.DataFrame())
    by_day: dict[date, float | None] = {}
    if not payments.empty and {"day", "revenue"}.issubset(payments.columns):
        for row in payments[["day", "revenue"]].to_dict(orient="records"):
            raw_day = row["day"]
            day = raw_day if isinstance(raw_day, date) else date.fromisoformat(str(raw_day))
            by_day[day] = None if pd.isna(row["revenue"]) else float(row["revenue"])

    days = [start + timedelta(days=index) for index in range(14)]
    values = [None if day.isoformat() in gaps else by_day.get(day) for day in days]
    valid = [value for value in values if value is not None]
    image, draw = _canvas("Динамика выручки", f"Дневная выручка · {start:%d.%m.%Y} — {event_day:%d.%m.%Y}")
    if not valid:
        draw.text((90, 300), "Нет данных для построения графика", font=_font(26), fill=MUTED)
        return _png(image)

    left, top, right, bottom = 105, 190, 1115, 550
    low, high = min(valid), max(valid)
    padding = max((high - low) * 0.2, abs(high) * 0.01, 1.0)
    low -= padding
    high += padding
    if high <= low:
        high = low + 1
    for step in range(5):
        fraction = step / 4
        y = round(bottom - fraction * (bottom - top))
        amount = low + fraction * (high - low)
        draw.line((left, y, right, y), fill=GRID, width=2)
        draw.text((left - 90, y - 12), _money(amount), font=_font(15), fill=MUTED)

    points: list[tuple[int, int, float]] = []
    if None in values:
        draw.text((left, 148), "н/д — нет надёжных данных", font=_font(18), fill=MUTED)
    for index, value in enumerate(values):
        x = round(left + index * (right - left) / 13)
        if value is None:
            draw.text((x - 14, bottom - 24), "н/д", font=_font(16), fill=MUTED)
            continue
        y = round(bottom - (value - low) * (bottom - top) / (high - low))
        if index and values[index - 1] is not None:
            draw.line((*points[-1][:2], x, y), fill=GREEN, width=6)
        points.append((x, y, value))
    for x, y, _ in points:
        draw.ellipse((x - 6, y - 6, x + 6, y + 6), fill=DARK_GREEN, outline=CARD, width=2)

    for index in (0, 3, 6, 9, 13):
        x = round(left + index * (right - left) / 13)
        label = days[index].strftime("%d.%m")
        box = draw.textbbox((0, 0), label, font=_font(16))
        draw.text((x - (box[2] - box[0]) / 2, bottom + 24), label, font=_font(16), fill=MUTED)

    if points and values[-1] is not None:
        latest_x, latest_y, latest_value = points[-1]
        label = _money(latest_value)
        label_font = _font(17, bold=True)
        label_box = draw.textbbox((0, 0), label, font=label_font)
        label_width = label_box[2] - label_box[0]
        box_width = label_width + 24
        box_left = latest_x + 14 if latest_x + box_width + 14 <= right else latest_x - box_width - 14
        box_left = max(left, min(box_left, right - box_width))
        box_top = max(top + 6, min(latest_y - 54, bottom - 46))
        draw.rounded_rectangle((box_left, box_top, box_left + box_width, box_top + 40), radius=14, fill="#23382D")
        draw.text((box_left + 12, box_top + 9), label, font=label_font, fill=GREEN)
    draw.text((left, 610), f"Точек данных: {len(valid)} из 14", font=_font(16), fill=MUTED)
    return _png(image)


def factor_waterfall_png(factor: dict[str, Any]) -> bytes:
    """Render the same three-factor revenue bridge as the dashboard waterfall."""
    components = factor.get("components", [])
    start_value = float(factor["previous_7d_revenue"])
    end_value = float(factor["current_7d_revenue"])
    change = float(factor["change"])
    impacts = [float(component["impact"]) for component in components]
    image, draw = _canvas("Почему изменилась выручка", "Вклад факторов в разницу между двумя соседними периодами по 7 дней")

    left, top, right, bottom = 125, 190, 1115, 535
    cumulative = [start_value]
    for impact in impacts:
        cumulative.append(cumulative[-1] + impact)
    low = min(cumulative)
    high = max(cumulative)
    spread = max(high - low, abs(change), 1.0)
    low -= spread * 0.22
    high += spread * 0.28
    if high <= low:
        high = low + 1

    def y_of(value: float) -> int:
        return round(bottom - (value - low) * (bottom - top) / (high - low))

    baseline_y = bottom
    draw.line((left, baseline_y, right, baseline_y), fill="#657583", width=3)
    for step in range(5):
        fraction = step / 4
        y = round(bottom - fraction * (bottom - top))
        value = low + fraction * (high - low)
        draw.line((left, y, right, y), fill=GRID, width=1)
        draw.text((left - 92, y - 11), _money(value), font=_font(14), fill=MUTED)

    labels = ["Прошлая\nнеделя", "Активная\nбаза", "Частота\nплатежей", "Средний\nплатёж", "Последняя\nнеделя"]
    bar_centers = [205, 405, 605, 805, 1035]
    bar_width = 112
    start_y, end_y = y_of(start_value), y_of(end_value)
    draw.rectangle((bar_centers[0] - bar_width // 2, start_y, bar_centers[0] + bar_width // 2, baseline_y), fill=BLUE)
    draw.text((bar_centers[0] - 65, start_y - 36), _money(start_value), font=_font(17, bold=True), fill=INK)

    previous_level = start_value
    for index, impact in enumerate(impacts):
        next_level = previous_level + impact
        x = bar_centers[index + 1]
        y1, y2 = y_of(previous_level), y_of(next_level)
        top_bar, bottom_bar = min(y1, y2), max(y1, y2)
        color = GREEN if impact >= 0 else RED
        draw.rectangle((x - bar_width // 2, top_bar, x + bar_width // 2, max(top_bar + 3, bottom_bar)), fill=color)
        draw.line((bar_centers[index] + bar_width // 2, y1, x - bar_width // 2, y1), fill="#657583", width=2)
        label = f"{impact:+,.0f} руб.".replace(",", " ")
        label_y = max(top + 2, top_bar - 31) if impact >= 0 else min(bottom - 25, bottom_bar + 6)
        draw.text((x - 54, label_y), label, font=_font(16, bold=True), fill=color)
        previous_level = next_level

    draw.line((bar_centers[3] + bar_width // 2, y_of(previous_level), bar_centers[4] - bar_width // 2, y_of(previous_level)), fill="#657583", width=2)
    draw.rectangle((bar_centers[4] - bar_width // 2, end_y, bar_centers[4] + bar_width // 2, baseline_y), fill=DARK_GREEN)
    draw.text((bar_centers[4] - 65, end_y - 36), _money(end_value), font=_font(17, bold=True), fill=INK)

    for center, label in zip(bar_centers, labels):
        for line_index, line in enumerate(label.split("\n")):
            box = draw.textbbox((0, 0), line, font=_font(15))
            draw.text((center - (box[2] - box[0]) / 2, bottom + 22 + line_index * 21), line, font=_font(15), fill=MUTED)
    draw.text((left, 610), f"Итого: {change:+,.0f} руб.".replace(",", " "), font=_font(18, bold=True), fill=INK)
    return _png(image)
