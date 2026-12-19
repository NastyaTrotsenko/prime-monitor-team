from __future__ import annotations

import json
import os
from datetime import date, timedelta
from html import escape
from typing import Any

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from prime.config import get_settings
from prime.pipeline import process_report
from prime.storage import Storage


GREEN = "#16834A"
DARK_GREEN = "#125C38"
TEXT = "#1D2B24"
MUTED = "#68776E"
GRID = "#E7ECE8"

METRICS = {
    "revenue": "Выручка, ₽",
    "successful_payments": "Успешные платежи",
    "failed_payments": "Неуспешные платежи",
    "average_payment": "Средний платёж, ₽",
    "active_subscriptions": "Активные подписки",
    "new_subscriptions": "Новые подписки",
    "cancellations": "Отмены подписки",
    "churn": "Отток подписок",
    "revenue_per_active_subscription": "Выручка на активную подписку, ₽",
    "sessions": "Сессии",
    "sessions_per_active_subscription": "Сессии на активную подписку",
    "support_tickets": "Обращения в поддержку",
    "failed_payment_rate": "Доля неуспешных платежей",
}

METRIC_FIELDS = {
    "revenue": ("revenue", "revenue_7d"),
    "successful_payments": ("successful_payments", "successful_payments_7d"),
    "failed_payments": ("failed_payments", "failed_payments_7d"),
    "average_payment": ("average_payment", "average_payment_7d"),
    "active_subscriptions": ("active_subscriptions", "active_subscriptions_7d_avg"),
    "new_subscriptions": ("new_subscriptions", "new_subscriptions_7d"),
    "cancellations": ("cancellations", "cancellations_7d"),
    "churn": ("churn_daily", "churn_7d"),
    "revenue_per_active_subscription": (
        "revenue_per_active_subscription", "revenue_per_active_subscription_7d",
    ),
    "sessions": ("sessions", "sessions_7d"),
    "sessions_per_active_subscription": (
        "sessions_per_active_subscription", "sessions_per_active_subscription_7d",
    ),
    "support_tickets": ("support_tickets", "support_tickets_7d"),
    "failed_payment_rate": ("failed_payment_rate", "failed_payment_rate_7d"),
}

MONEY_FIELDS = {
    "revenue", "revenue_7d", "average_payment", "average_payment_7d",
    "revenue_per_active_subscription", "revenue_per_active_subscription_7d",
}
RATE_FIELDS = {"churn_daily", "churn_7d", "failed_payment_rate", "failed_payment_rate_7d"}
INTENSITY_FIELDS = {"sessions_per_active_subscription", "sessions_per_active_subscription_7d"}


CHECK_NAMES = {
    "calendar_coverage": "Полнота данных по источникам",
    "payment_volume": "Объём успешных платежей",
    "transaction_volume": "Объём транзакций",
    "session_volume": "Объём сессий",
    "duplicate_charges": "Повторные списания",
    "transaction_values": "Корректность транзакций",
    "session_ranges": "Корректность сессий",
    "payment_values": "Корректность сумм платежей",
    "revenue_reconciliation": "Сверка выручки",
}

SOURCE_NAMES = {
    "payments": "платежи",
    "subscriptions": "подписки",
    "transactions": "транзакции",
    "sessions": "сессии",
    "support": "поддержка",
}


def format_value(value: Any) -> str:
    if value is None:
        return "н/д"
    if isinstance(value, list):
        return ", ".join(SOURCE_NAMES.get(str(item), str(item)) for item in value) or "нет замечаний"
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    if pd.isna(value):
        return "н/д"
    if isinstance(value, bool):
        return "да" if value else "нет"
    if isinstance(value, (int, float)):
        number = float(value)
        return f"{number:,.0f}".replace(",", " ") if number.is_integer() else f"{number:,.2f}".replace(",", " ")
    return str(value)


def format_money(value: Any) -> str:
    if value is None or pd.isna(value):
        return "н/д"
    return f"{float(value):,.0f} ₽".replace(",", " ")


def format_count(value: Any) -> str:
    if value is None or pd.isna(value):
        return "н/д"
    return f"{float(value):,.0f}".replace(",", " ")


st.set_page_config(page_title="Мониторинг СберПрайм", layout="wide", initial_sidebar_state="expanded")
st.markdown(
    """
    <style>
      .stApp { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Arial, sans-serif; }
      [data-testid="stAppViewContainer"] { background: #F5F7F5; color: #1D2B24; }
      [data-testid="stHeader"] { background: rgba(245, 247, 245, 0.96); }
      [data-testid="stSidebar"] {
        background: #FFFFFF; border-right: 1px solid #E2EAE4;
        box-shadow: 3px 0 18px rgba(27, 62, 39, 0.025);
      }
      .block-container { max-width: 1440px; padding-top: 3.4rem; padding-bottom: 3.5rem; }
      h1, h2, h3 { color: #1D2B24; letter-spacing: -0.025em; line-height: 1.2; }
      h1 { font-size: 2.15rem !important; font-weight: 700 !important; }
      h2 { font-size: 1.38rem !important; font-weight: 660 !important; }
      h3 { font-size: 1.06rem !important; font-weight: 620 !important; }
      p, label, [data-testid="stMarkdownContainer"] { color: #344139; }
      [data-testid="stMetric"] {
        background: #FFFFFF; border: 1px solid #E2EAE4; border-radius: 18px;
        padding: 1.15rem 1.2rem; min-height: 120px;
        box-shadow: 0 5px 18px rgba(27, 62, 39, 0.035);
      }
      [data-testid="stMetricLabel"] { color: #65736A; font-size: 0.9rem; }
      [data-testid="stMetricValue"] { color: #174B2A; font-weight: 680; }
      [data-testid="stVerticalBlockBorderWrapper"] {
        background: #FFFFFF; border-color: #E2EAE4; border-radius: 16px;
        box-shadow: 0 5px 18px rgba(27, 62, 39, 0.03);
      }
      [data-testid="stDataFrame"] { border: 1px solid #E2EAE4; border-radius: 12px; overflow: hidden; }
      [data-testid="stCaptionContainer"] { color: #65736A; }
      .metric-grid {
        display: grid; grid-template-columns: repeat(4, minmax(0, 1fr));
        gap: 1rem; margin: 0.2rem 0 1.5rem;
      }
      .metric-card {
        display: flex; flex-direction: column; justify-content: space-between; gap: 0.75rem;
        min-width: 0; min-height: 132px; padding: 1.2rem 1.3rem;
        background: linear-gradient(145deg, #FFFFFF 0%, #FBFCFB 100%);
        border: 1px solid #E2E9E4; border-radius: 16px;
        box-shadow: 0 4px 14px rgba(27, 62, 39, 0.035);
      }
      .metric-label { color: #68776E; font-size: 0.88rem; font-weight: 600; }
      .metric-value {
        color: #174B2A; font-size: 1.9rem; font-weight: 720; line-height: 1.12;
        letter-spacing: -0.025em; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
      }
      .metric-caption { color: #77837B; font-size: 0.8rem; line-height: 1.4; }
      div[data-baseweb="select"] > div, div[data-baseweb="input"] > div {
        border-color: #D8E1DA; border-radius: 10px; min-height: 44px;
      }
      .brand-bar {
        display: flex; align-items: center; gap: 0.75rem; padding: 0.28rem 0 0.95rem;
        margin-bottom: 1.35rem; background: transparent; color: #176B32;
        border-bottom: 1px solid #DCE6DF; font-size: 0.94rem; font-weight: 700;
      }
      .brand-bar::before {
        content: ""; display: inline-block; flex: 0 0 10px; width: 10px; height: 10px;
        border-radius: 50%; background: #21A038; box-shadow: 0 0 0 5px #E8F4EB;
        margin: 0 0.15rem 0 0.2rem;
      }
      .brand-bar span:last-child { color: #65736A; font-weight: 500; }
      .brand-bar span:last-child::before { content: "/"; color: #A7B6AB; margin-right: 0.75rem; }
      .page-hero {
        display: flex; justify-content: space-between; align-items: center; gap: 1.5rem;
        min-height: 146px; padding: 1.6rem 1.9rem; margin-bottom: 1.25rem;
        border: 1px solid #DFE8E1; border-radius: 18px; overflow: hidden;
        background: linear-gradient(115deg, #FFFFFF 0%, #F2F7F3 66%, #E8F2EB 100%);
        box-shadow: 0 6px 20px rgba(27, 62, 39, 0.035);
      }
      .hero-kicker { color: #176B32; font-size: 0.74rem; font-weight: 720; letter-spacing: 0.1em; }
      .hero-title { color: #1D2B24; font-size: 2.05rem; font-weight: 720; line-height: 1.14; margin: 0.35rem 0 0.5rem; }
      .hero-subtitle { color: #536259; font-size: 0.98rem; line-height: 1.5; }
      .hero-date {
        min-width: 205px; padding: 1rem 1.2rem; border: 1px solid rgba(255,255,255,.82);
        border-radius: 16px; background: rgba(255,255,255,.91); color: #536259;
        box-shadow: 0 6px 18px rgba(27, 62, 39, 0.04);
      }
      .hero-date strong { display: block; color: #176B32; font-size: 1.35rem; margin: 0.2rem 0; }
      .hero-date small { color: #65736A; }
      .section-intro { color: #68776E; font-size: 0.92rem; margin: -0.45rem 0 0.9rem; }
      .formula-card {
        display: flex; flex-direction: column; gap: 0.45rem; margin: 0.5rem 0 1rem;
        padding: 1rem 1.2rem; border: 1px solid #D7E8DC; border-left: 4px solid #16834A;
        border-radius: 12px; background: linear-gradient(110deg, #F0F7F2, #FAFCFA);
      }
      .formula-card span { color: #68776E; font-size: 0.82rem; font-weight: 600; }
      .formula-card strong { color: #174B2A; font-size: 1rem; line-height: 1.5; font-weight: 750; }
      [data-testid="stExpander"] { border: 1px solid #E1E8E3; border-radius: 12px; background: rgba(255,255,255,.65); }
      .sidebar-brand { color: #176B32; font-size: 1.05rem; font-weight: 700; }
      .status-good, .status-watch { padding: 1rem 1.1rem; border-radius: 12px; margin: 0.55rem 0 1.15rem; }
      .status-good { background: #EAF5EC; border-left: 4px solid #21A038; color: #174B2A; }
      .status-watch { background: #FFF5E5; border-left: 4px solid #B7791F; color: #694B16; }
      .status-good strong, .status-watch strong { display: block; color: inherit; margin-bottom: 0.28rem; }
      .status-good span, .status-watch span { color: inherit; }
      @media (max-width: 1100px) {
        .block-container { padding: 4.25rem 1rem 2rem; }
        h1 { font-size: 1.65rem !important; }
        .page-hero { display: block; padding: 1.25rem; }
        .hero-title { font-size: 1.7rem; }
        .hero-date { margin-top: 1rem; }
        .brand-bar { flex-wrap: wrap; }
        .metric-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0.85rem; }
      }
      @media (max-width: 620px) {
        .metric-grid { grid-template-columns: minmax(0, 1fr); }
      }
    </style>
    """,
    unsafe_allow_html=True,
)


@st.fragment(run_every=60)
def render_dashboard() -> None:
    settings = get_settings()
    storage = Storage(settings.local_db_path)
    reports = [report for report in storage.list_reports() if report]


    if os.getenv("PRIME_DEMO") == "1":
        st.info("Демонстрация на искусственных данных. Подключение к учебной базе и отправка сообщений отключены.")
    if not reports:
        st.markdown('<div class="brand-bar"><span>СберПрайм</span><span>Мониторинг подписки</span></div>', unsafe_allow_html=True)
        st.title("Мониторинг подписки")
        st.info("Сохранённых отчётов пока нет. Выполните в терминале uv run --locked prime report --date 2025-02-01 --no-telegram. Страница обновится автоматически.")
        st.stop()

    report_by_event = {report["event_date"]: report for report in reports}
    df = pd.DataFrame(
        [{
            "report_date": pd.to_datetime(report["report_date"]),
            "event_date": pd.to_datetime(report["event_date"]),
            **report["metrics"],
            "usd_rub": (report.get("external") or {}).get("usd_rub"),
            "usd_actual_date": (report.get("external") or {}).get("actual_date"),
            "status": report["status"],
            "alert_count": len(report["alerts"]),
        } for report in reports]
    ).sort_values("event_date")
    metric_fields = {field for fields in METRIC_FIELDS.values() for field in fields}
    for field in metric_fields:
        if field in df:
            df[field] = pd.to_numeric(df[field], errors="coerce")
    df["usd_rub"] = pd.to_numeric(df["usd_rub"], errors="coerce")

    min_event = df["event_date"].min().date()
    max_event = df["event_date"].max().date()
    preferred_start = date(2025, 1, 6)
    preferred_end = date(2025, 1, 31)
    if max_event < preferred_start or min_event > preferred_end:
        # If the requested sample period is outside the available history, show
        # the latest 26-day window instead of opening on an empty chart.
        default_end = max_event
        default_start = max(min_event, default_end - timedelta(days=25))
    else:
        default_start = max(min_event, preferred_start)
        default_end = min(max_event, preferred_end)

    with st.sidebar:
        st.markdown('<div class="sidebar-brand">СберПрайм</div>', unsafe_allow_html=True)
        st.divider()
        start_value = st.date_input(
            "События с", value=default_start, min_value=min_event, max_value=max_event,
            key="event_period_start_jan_2025",
        )
        end_value = st.date_input(
            "События по", value=default_end, min_value=min_event, max_value=max_event,
            key="event_period_end_jan_2025",
        )
        start, end = pd.Timestamp(start_value), pd.Timestamp(end_value)
        if start > end:
            st.warning("Дата начала периода позже даты окончания. Проверьте даты.")
            st.stop()

        view = df[(df["event_date"] >= start) & (df["event_date"] <= end)].copy()
        if view.empty:
            st.info("За выбранные даты отчётов нет.")
            st.stop()

        metric_key = st.selectbox("Показатель на графике", options=list(METRICS), format_func=lambda key: METRICS[key])
        period_label = st.selectbox("Период значений", options=("За день", "Последние 7 дней"))
        metric = METRIC_FIELDS[metric_key][0 if period_label == "За день" else 1]
        st.markdown("**Внешние источники**")
        show_usd = st.checkbox("Курс ЦБ USD/RUB", value=False)
        selected_event = view.sort_values("event_date", ascending=False).iloc[0]["event_date"].strftime("%Y-%m-%d")
        if os.getenv("PRIME_ALLOW_REFRESH") == "1" and os.getenv("PRIME_DEMO") != "1" and st.button("Сформировать отчёт", type="primary", use_container_width=True):
            selected_day = date.fromisoformat(selected_event)
            # report_date is the processing date; the report covers the selected event day.
            target_report_date = selected_day + timedelta(days=1)
            try:
                with st.spinner(f"Формирую отчёт за события {selected_day:%d.%m.%Y}…"):
                    process_report(
                        settings, target_report_date,
                        send_telegram=False, backfill=True,
                    )
            except Exception as exc:
                st.error(
                    f"Не удалось сформировать отчёт ({type(exc).__name__}). "
                    "Подробности смотрите в терминале, где запущен дашборд."
                )
            else:
                st.rerun()
        st.divider()

    selected = report_by_event[selected_event]
    event_date = date.fromisoformat(selected_event)
    st.markdown('<div class="brand-bar"><span>СберПрайм</span><span>Мониторинг подписки</span></div>', unsafe_allow_html=True)
    st.markdown(
        f'<section class="page-hero" role="region" aria-label="Сводка выбранной даты">'
        f'<div><div class="hero-kicker">СБЕРПРАЙМ · АНАЛИТИКА</div>'
        f'<div class="hero-title">Показатели подписки</div>'
        f'</div>'
        f'<div class="hero-date"><span>События за</span><strong>{event_date:%d.%m.%Y}</strong>'
        f'</div></section>',
        unsafe_allow_html=True,
    )
    st.subheader(f"Сводка за {event_date:%d.%m.%Y}")

    checks = selected["checks"]
    failed_checks = [check for check in checks if not check.get("passed", False)]
    metrics = selected["metrics"]
    if metrics.get("revenue_gaps"):
        gaps = ", ".join(date.fromisoformat(x).strftime("%d.%m") for x in metrics["revenue_gaps"])
        st.warning(f"Неполные данные о выручке за {gaps}. Сравнение двух недель недоступно.")
    st.subheader("Ключевые показатели за день")
    metric_cards = [
        ("Выручка", format_money(metrics.get("revenue")), "Сумма успешных платежей"),
        ("Успешные платежи", format_count(metrics.get("successful_payments")), "За выбранную дату событий"),
        ("Активные подписки", format_count(metrics.get("active_subscriptions")), "На конец выбранной даты"),
        ("Отмены подписки", format_count(metrics.get("cancellations")), "За выбранную дату событий"),
    ]
    cards_html = "".join(
        '<article class="metric-card">'
        f'<div class="metric-label">{escape(label)}</div>'
        f'<div class="metric-value">{escape(value)}</div>'
        f'<div class="metric-caption">{escape(caption)}</div>'
        '</article>'
        for label, value, caption in metric_cards
    )
    st.markdown(f'<div class="metric-grid">{cards_html}</div>', unsafe_allow_html=True)

    comparison_specs = [
        ("Выручка", "revenue", "revenue_7d", "Сумма успешных платежей"),
        ("Успешные платежи", "successful_payments", "successful_payments_7d", "Сумма дневных количеств"),
        ("Неуспешные платежи", "failed_payments", "failed_payments_7d", "Сумма дневных количеств"),
        ("Средний платёж", "average_payment", "average_payment_7d", "Выручка / успешные платежи недели"),
        ("Активные подписки", "active_subscriptions", "active_subscriptions_7d_avg", "Среднее дневное число за 7 дней"),
        ("Новые подписки", "new_subscriptions", "new_subscriptions_7d", "Сумма дневных количеств"),
        ("Отмены подписки", "cancellations", "cancellations_7d", "Сумма дневных количеств"),
        ("Отток подписок", "churn_daily", "churn_7d", "Отмены недели / средняя активная база"),
        ("Выручка на активную подписку", "revenue_per_active_subscription", "revenue_per_active_subscription_7d", "Выручка периода / активная база"),
        ("Сессии", "sessions", "sessions_7d", "Сумма дневных количеств"),
        ("Сессии на активную подписку", "sessions_per_active_subscription", "sessions_per_active_subscription_7d", "Сессии периода / активная база"),
        ("Обращения в поддержку", "support_tickets", "support_tickets_7d", "Сумма дневных количеств"),
        ("Доля неуспешных платежей", "failed_payment_rate", "failed_payment_rate_7d", "Неуспешные / все попытки недели"),
    ]

    def display_metric(value: Any, field: str) -> str:
        if field in MONEY_FIELDS:
            return format_money(value)
        if field in RATE_FIELDS:
            return "н/д" if value is None or pd.isna(value) else f"{float(value):.2%}"
        if field in INTENSITY_FIELDS:
            return "н/д" if value is None or pd.isna(value) else f"{float(value):.2f}"
        return format_count(value)

    week_start = event_date - timedelta(days=6)
    comparison = pd.DataFrame([
        {
            "Метрика": label,
            f"День · {event_date:%d.%m.%Y}": display_metric(metrics.get(day_field), day_field),
            f"7 дней · {week_start:%d.%m}–{event_date:%d.%m.%Y}": display_metric(metrics.get(week_field), week_field),
            "Зерно за 7 дней": grain,
        }
        for label, day_field, week_field, grain in comparison_specs
    ])
    with st.expander("Подробные метрики: день и неделя", expanded=False):
        st.dataframe(comparison, width="stretch", hide_index=True)
        st.download_button(
            "Скачать таблицу метрик (CSV)",
            data=comparison.to_csv(index=False).encode("utf-8-sig"),
            file_name=f"prime_metrics_{event_date.isoformat()}.csv",
            mime="text/csv",
        )

    st.subheader("Движение подписок")
    st.markdown('<div class="section-intro">Новые подписки и отмены за день · активная база на конец дня</div>', unsafe_allow_html=True)
    subscription_data = view.dropna(
        subset=["new_subscriptions", "cancellations", "active_subscriptions"]
    ).sort_values("event_date").copy()
    if subscription_data.empty:
        st.info("Нет сохранённых данных о движении подписок за выбранный период.")
    else:
        single_day = len(subscription_data) == 1
        bar_width = 16 * 60 * 60 * 1000 if single_day else None
        subscription_data["cancellations_negative"] = -subscription_data["cancellations"]
        subscription_chart = go.Figure()
        subscription_chart.add_bar(
            x=subscription_data["event_date"], y=subscription_data["new_subscriptions"],
            name="Новые", marker_color=GREEN,
            width=bar_width,
            hovertemplate="%{x|%d.%m.%Y}<br>Новые: %{y:,.0f}<extra></extra>",
        )
        subscription_chart.add_bar(
            x=subscription_data["event_date"], y=subscription_data["cancellations_negative"],
            name="Отмены", marker_color="#C84C4C",
            customdata=subscription_data["cancellations"],
            width=bar_width,
            hovertemplate="%{x|%d.%m.%Y}<br>Отмены: %{customdata:,.0f}<extra></extra>",
        )
        subscription_chart.add_trace(go.Scatter(
            x=subscription_data["event_date"], y=subscription_data["active_subscriptions"],
            name="Активная база", mode="lines+markers",
            line={"color": "#315F9B", "width": 2.5}, marker={"size": 5},
            yaxis="y2", hovertemplate="%{x|%d.%m.%Y}<br>Активная база: %{y:,.0f}<extra></extra>",
        ))
        base_start = float(
            subscription_data["active_subscriptions"].iloc[0]
            - subscription_data["new_subscriptions"].iloc[0]
            + subscription_data["cancellations"].iloc[0]
        )
        base_end = float(subscription_data["active_subscriptions"].iloc[-1])
        base_change = base_end - base_start
        base_change_pct = base_change / base_start * 100 if base_start else 0
        subscription_chart.update_layout(
            template="plotly_white", height=330 if single_day else 410, barmode="relative",
            margin={"l": 12, "r": 20, "t": 58, "b": 8},
            paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
            font={"color": TEXT, "family": "Arial, sans-serif", "size": 12},
            legend={"orientation": "h", "y": 1.04, "x": 0, "xanchor": "left", "yanchor": "bottom"},
            xaxis={"title": "Дата события", "gridcolor": GRID},
            yaxis={"title": "Новые подписки / отмены", "zerolinecolor": "#839188", "gridcolor": GRID},
            yaxis2={
                "title": "Активная база", "overlaying": "y", "side": "right", "showgrid": False,
                "range": [
                    min(float(subscription_data["active_subscriptions"].min()), base_start) * 0.985,
                    max(float(subscription_data["active_subscriptions"].max()), base_start) * 1.015,
                ],
            },
        )
        if single_day:
            event_timestamp = subscription_data["event_date"].iloc[0]
            subscription_chart.update_xaxes(
                range=[event_timestamp - pd.Timedelta(hours=12), event_timestamp + pd.Timedelta(hours=36)],
                dtick=86_400_000, tickformat="%d.%m.%Y",
            )
            chart_columns = st.columns([1, 3, 1])
            with chart_columns[1]:
                st.plotly_chart(subscription_chart, width="stretch", config={"displayModeBar": False})
        else:
            st.plotly_chart(subscription_chart, width="stretch", config={"displayModeBar": False})
        change_tone = "рост" if base_change > 0 else "снижение" if base_change < 0 else "без изменения"
        st.caption(
            f"Активная база за период: {format_count(base_start)} → {format_count(base_end)} "
            f"· {change_tone} {base_change:+,.0f} ({base_change_pct:+.2f}%).".replace(",", " ")
        )
        movement = pd.DataFrame({
            "Дата": subscription_data["event_date"].dt.strftime("%d.%m.%Y"),
            "База на начало": (
                subscription_data["active_subscriptions"]
                - subscription_data["new_subscriptions"]
                + subscription_data["cancellations"]
            ).map(format_count),
            "Новые": subscription_data["new_subscriptions"].map(format_count),
            "Отмены": subscription_data["cancellations"].map(format_count),
            "Чистое изменение": (
                subscription_data["new_subscriptions"] - subscription_data["cancellations"]
            ).map(lambda value: f"{value:+,.0f}".replace(",", " ")),
            "База на конец": subscription_data["active_subscriptions"].map(format_count),
        })
        with st.expander("Посмотреть расчёт базы по дням"):
            st.dataframe(movement, width="stretch", hide_index=True)
            st.caption("База на начало + новые подписки − отмены = база на конец дня.")

    st.subheader(f"{METRICS[metric_key]} · динамика за выбранный период")
    calendar_days = (end.date() - start.date()).days + 1
    report_days = int(view["event_date"].nunique())
    missing_days = max(0, calendar_days - report_days)
    metric_label = METRICS[metric_key]
    st.caption(
        f"{metric_label} · Период: {start:%d.%m.%Y}—{end:%d.%m.%Y}."
    )
    chart_days = pd.date_range(start=start, end=end, freq="D")

    if missing_days:
        st.info(
            f"Нет сохранённых отчётов за {missing_days} дат; на графике эти даты оставлены пустыми."
        )
    external_lines = 0
    if metric in view and view[metric].notna().any():
        show_markers = calendar_days <= 60
        chart_columns = [metric]
        if show_usd:
            chart_columns.extend(("usd_rub", "usd_actual_date"))
        chart_data = (
            view.set_index("event_date")[list(dict.fromkeys(chart_columns))]
            .reindex(chart_days)
            .rename_axis("event_date")
            .reset_index()
        )
        valid_points = view.dropna(subset=[metric]).sort_values("event_date")
        if calendar_days == 1:
            single_value = chart_data[metric].iloc[0]
            hover_format = ".2%" if metric in RATE_FIELDS else ",.2f" if metric in INTENSITY_FIELDS else ",.0f"
            chart = go.Figure(go.Bar(
                x=chart_data["event_date"], y=chart_data[metric],
                width=16 * 60 * 60 * 1000, marker_color=GREEN,
                text=[display_metric(single_value, metric)]
                if pd.notna(single_value) else [""],
                textposition="outside", textfont={"color": TEXT, "size": 12},
                hovertemplate=f"%{{x|%d.%m.%Y}}<br>{metric_label}: %{{y:{hover_format}}}<extra></extra>",
            ))
        else:
            chart = px.line(
                chart_data, x="event_date", y=metric, markers=show_markers,
                labels={"event_date": "Дата события", metric: metric_label},
            )
            chart.update_traces(
                line={"color": GREEN, "width": 3 if show_markers else 2.5},
                marker={"color": DARK_GREEN, "size": 6},
                connectgaps=False,
            )
        if len(valid_points) <= 4 and calendar_days > 1:
            chart_data["point_label"] = chart_data[metric].map(
                lambda value: "" if pd.isna(value) else format_money(value) if metric in MONEY_FIELDS else f"{float(value):.1%}" if metric in RATE_FIELDS else format_value(value)
            )
            label_positions = []
            for index, value in enumerate(chart_data[metric]):
                if pd.isna(value):
                    label_positions.append("top center")
                elif index >= len(chart_data) - 2:
                    label_positions.append("middle left")
                elif index <= 1:
                    label_positions.append("middle right")
                else:
                    label_positions.append("top center" if index % 2 == 0 else "bottom center")
            chart = px.line(
                chart_data, x="event_date", y=metric, text="point_label", markers=show_markers,
                labels={"event_date": "Дата события", metric: metric_label},
            )
            chart.update_traces(
                line={"color": GREEN, "width": 3 if show_markers else 2.5},
                marker={"color": DARK_GREEN, "size": 6},
                textposition=label_positions,
                textfont={"color": TEXT, "size": 12},
                connectgaps=False,
            )
        if not show_markers and len(valid_points):
            latest_point = valid_points.iloc[-1]
            chart.add_trace(go.Scatter(
                x=[latest_point["event_date"]], y=[latest_point[metric]], mode="markers",
                marker={"color": DARK_GREEN, "size": 9, "line": {"color": "#FFFFFF", "width": 2}},
                hoverinfo="skip", showlegend=False,
            ))
        for trace in chart.data:
            trace.name = metric_label

        indicator_specs = []
        if show_usd:
            indicator_specs.append(("USD/RUB", "usd_rub", "usd_actual_date", "#087E8B", ",.4f", "dash"))
        for label, value_field, date_field, color, value_format, dash in indicator_specs:
            if value_field not in chart_data:
                continue
            raw_values = pd.to_numeric(chart_data[value_field], errors="coerce")
            available_values = raw_values.dropna()
            if available_values.empty or float(available_values.iloc[0]) == 0:
                continue
            base_value = float(available_values.iloc[0])
            relative_change = (raw_values / base_value - 1) * 100
            actual_dates = (
                chart_data[date_field].astype("string").fillna("н/д").tolist()
                if date_field in chart_data else ["н/д"] * len(chart_data)
            )
            customdata = [
                [None if pd.isna(value) else float(value), actual_date]
                for value, actual_date in zip(raw_values, actual_dates)
            ]
            chart.add_trace(go.Scatter(
                x=chart_data["event_date"], y=relative_change,
                customdata=customdata, name=label,
                mode="lines+markers" if show_markers else "lines",
                line={"color": color, "width": 2.2, "dash": dash, "shape": "hv"},
                marker={"color": color, "size": 5},
                connectgaps=False, yaxis="y2",
                hovertemplate=(
                    f"{label}: %{{customdata[0]:{value_format}}}<br>"
                    "Дата значения: %{customdata[1]}<br>"
                    "Изменение от начала периода: %{y:+.2f}%<extra></extra>"
                ),
            ))
            external_lines += 1
        chart.update_layout(
            template="plotly_white", height=390 if calendar_days > 180 else 340,
            margin={"l": 12, "r": 12, "t": 12, "b": 8},
            paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
            font={"color": TEXT, "family": "Arial, sans-serif", "size": 12},
            hovermode="x unified", showlegend=external_lines > 0,
            xaxis={"title": "Дата события", "showgrid": False, "tickformat": "%d.%m.%Y", "tickfont": {"color": TEXT}},
            yaxis={
                "title": {"text": metric_label, "font": {"color": TEXT}},
                "gridcolor": GRID, "zerolinecolor": GRID,
                "tickfont": {"color": TEXT}, "rangemode": "tozero",
            },
        )
        if metric in RATE_FIELDS:
            chart.update_yaxes(tickformat=".1%")
        elif metric in INTENSITY_FIELDS:
            chart.update_yaxes(tickformat=",.1f")
        else:
            chart.update_yaxes(tickformat=",.0f")
        if external_lines:
            chart.update_layout(yaxis2={
                "title": "Изменение внешнего показателя от начала периода, %",
                "overlaying": "y", "side": "right", "showgrid": False,
                "zerolinecolor": GRID, "tickformat": ".1f", "ticksuffix": "%",
            })
        if calendar_days == 1:
            chart.update_xaxes(
                range=[chart_days[0] - pd.Timedelta(hours=12), chart_days[0] + pd.Timedelta(hours=36)],
                dtick=86_400_000, tickformat="%d.%m.%Y",
            )
            chart.update_layout(height=280)
            chart_columns = st.columns([1, 3, 1])
            with chart_columns[1]:
                st.plotly_chart(chart, width="stretch", config={"displayModeBar": False})
        else:
            st.plotly_chart(chart, width="stretch", config={"displayModeBar": False})
    else:
        st.info("Для этого показателя нет сохранённых значений за выбранный период.")

    market_cards = []
    if show_usd:
        external = selected.get("external") or {}
        usd_value = format_value(external.get("usd_rub")) if external.get("available") else "н/д"
        actual_date = external.get("actual_date") or "значение недоступно"
        market_cards.append(("USD/RUB · курс ЦБ", usd_value, f"Дата курса: {actual_date}"))
    if market_cards:
        st.subheader(f"Рыночные показатели на {event_date:%d.%m.%Y}")
        columns = st.columns(len(market_cards))
        for column, (label, value, caption) in zip(columns, market_cards):
            column.metric(label, value)
            column.caption(caption)

    history_rows = [
        {
            "Дата событий": day.strftime("%d.%m.%Y"),
            "Тип": "Качество данных" if alert.get("rule_key") == "data_quality" else "Бизнес",
            "Сигнал": alert.get("title", "Отклонение"),
            "Пояснение": alert.get("details", ""),
        }
        for day in view["event_date"].sort_values(ascending=False)
        for alert in report_by_event[day.date().isoformat()]["alerts"]
    ]
    with st.expander(f"История аномалий за выбранный период · {len(history_rows)}"):
        if history_rows:
            st.dataframe(pd.DataFrame(history_rows), width="stretch", hide_index=True)
        else:
            st.caption("За выбранный период сигналов нет.")

    alerts = selected["alerts"]
    if alerts:
        st.subheader("Сигналы системы")
        alert_rows = [{
            "Сигнал": alert.get("title", "Отклонение"),
            "Показатель": ("Проверок с ошибками" if alert.get("rule_key") == "data_quality"
                           else METRICS.get(alert.get("metric", ""), alert.get("metric", "—"))),
            "Значение": format_value(alert.get("value")),
            "Обычный уровень": format_value(alert.get("baseline_median")),
            "Пояснение": str(alert.get("details", "")),
        } for alert in alerts]
        st.dataframe(pd.DataFrame(alert_rows), width="stretch", hide_index=True)

    with st.expander(f"Проверки качества данных · {len(checks) - len(failed_checks)} пройдено из {len(checks)}"):
        if failed_checks:
            st.markdown(
                '<div class="status-watch" role="status"><strong>Нужна проверка данных</strong>'
                f'<span>{len(failed_checks)} из {len(checks)} проверок с замечаниями. '
                'Затронутые показатели могут быть недоступны.</span></div>',
                unsafe_allow_html=True,
            )
        else:
            st.markdown(
                '<div class="status-good" role="status"><strong>Качество данных подтверждено</strong>'
                f'<span>Все {len(checks)} проверок пройдены.</span></div>',
                unsafe_allow_html=True,
            )
        quality_rows = [{
            "Проверка": CHECK_NAMES.get(check.get("check", ""), check.get("check", "Проверка")),
            "Результат": "Пройдена" if check.get("passed") else "Проверить",
            "Значение": format_value(check.get("value")),
            "Пояснение": str(check.get("details", "")),
        } for check in checks]
        st.dataframe(pd.DataFrame(quality_rows), width="stretch", hide_index=True)

    factor = selected["factor"]
    components = factor.get("components", [])
    factor_period_note = (
        "Факторный анализ сравнивает две полные недели. "
        "Выберите период не короче 14 дней."
    )
    factor_note = factor.get("note", "Для каскада нужны две полные недели данных.")
    if calendar_days < 14 or factor_note.startswith("Нужны положительные значения"):
        st.subheader("Факторный анализ выручки за неделю")
        st.info(factor_period_note)
    elif not factor.get("reliable", False):
        st.subheader("Факторный анализ выручки за неделю")
        st.info(factor_note)
    elif components:
        st.subheader("Факторный анализ выручки за неделю")
        st.markdown(
            '<div class="formula-card"><span>Факторная модель выручки</span>'
            '<strong>Выручка за 7 дней = средняя активная база × частота успешных платежей '
            'на подписку в день × средний платёж × 7</strong></div>',
            unsafe_allow_html=True,
        )
        previous_start = event_date - timedelta(days=13)
        previous_end = event_date - timedelta(days=7)
        current_start = event_date - timedelta(days=6)
        summary_columns = st.columns(3)
        summary_columns[0].metric(
            "Выручка · предыдущие 7 дней", format_money(factor["previous_7d_revenue"]),
            help=f"{previous_start:%d.%m.%Y}–{previous_end:%d.%m.%Y}",
        )
        summary_columns[0].caption(f"{previous_start:%d.%m.%Y}–{previous_end:%d.%m.%Y}")
        summary_columns[1].metric(
            "Изменение", format_money(factor["change"]),
            help="Сумма вкладов трёх факторов в каскаде.",
        )
        summary_columns[1].caption("Сумма вкладов трёх факторов")
        summary_columns[2].metric(
            "Выручка · последние 7 дней", format_money(factor["current_7d_revenue"]),
            help=f"{current_start:%d.%m.%Y}–{event_date:%d.%m.%Y}",
        )
        summary_columns[2].caption(f"{current_start:%d.%m.%Y}–{event_date:%d.%m.%Y}")
        impacts = [float(item["impact"]) for item in components]
        cumulative = [0.0]
        for impact in impacts:
            cumulative.append(cumulative[-1] + impact)
        magnitude = max(max(cumulative) - min(cumulative), 1.0)
        padding = magnitude * 0.2
        y_min = min(0.0, min(cumulative) - padding)
        y_max = max(0.0, max(cumulative) + padding)
        signed_values = [*impacts, float(factor["change"])]
        labels = [f"{value:+,.0f} ₽".replace(",", " ") for value in signed_values]
        waterfall = go.Figure(go.Waterfall(
            name="Вклад в изменение", orientation="v",
            measure=[*("relative" for _ in components), "total"],
            x=["Активная база", "Частота платежей", "Средний платёж", "Общее изменение"],
            y=signed_values, text=labels, textposition="outside", textfont={"color": TEXT, "size": 12},
            customdata=signed_values,
            hovertemplate="%{x}<br>Вклад: %{customdata:,.0f} ₽<extra></extra>",
            connector={"line": {"color": "#B8C5BC"}},
            increasing={"marker": {"color": GREEN}},
            decreasing={"marker": {"color": "#C84C4C"}},
            totals={"marker": {"color": DARK_GREEN}},
        ))
        waterfall.update_layout(
            template="plotly_white", height=390, margin={"l": 12, "r": 12, "t": 24, "b": 8},
            paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
            font={"color": TEXT, "family": "Arial, sans-serif", "size": 12},
            showlegend=False,
            yaxis={
                "title": "Вклад в изменение, ₽", "gridcolor": GRID,
                "zerolinecolor": "#839188", "tickformat": ",.0f",
                "range": [y_min, y_max],
            },
        )
        st.plotly_chart(waterfall, width="stretch", config={"displayModeBar": False})
        previous_factors = factor["previous_factors"]
        current_factors = factor["current_factors"]
        factor_rows = [
            {
                "Фактор": "Активная база, подписок",
                "Предыдущая неделя": f"{previous_factors['active_subscriptions']:,.2f}".replace(",", " "),
                "Последняя неделя": f"{current_factors['active_subscriptions']:,.2f}".replace(",", " "),
                "Вклад в выручку": f"{impacts[0]:+,.0f} ₽".replace(",", " "),
            },
            {
                "Фактор": "Частота, успешных платежей на подписку в день",
                "Предыдущая неделя": f"{previous_factors['payments_per_active_subscription']:.6f}",
                "Последняя неделя": f"{current_factors['payments_per_active_subscription']:.6f}",
                "Вклад в выручку": f"{impacts[1]:+,.0f} ₽".replace(",", " "),
            },
            {
                "Фактор": "Средний платёж, ₽",
                "Предыдущая неделя": f"{previous_factors['average_payment']:,.2f}".replace(",", " "),
                "Последняя неделя": f"{current_factors['average_payment']:,.2f}".replace(",", " "),
                "Вклад в выручку": f"{impacts[2]:+,.0f} ₽".replace(",", " "),
            },
        ]
        st.dataframe(pd.DataFrame(factor_rows), width="stretch", hide_index=True)
        st.markdown(
            "- **Активная база** — среднее количество действующих подписок за неделю. Это размер аудитории, которая может приносить выручку.\n"
            "- **Частота платежей** — сколько успешных оплат в среднем приходится на одну подписку за день.\n"
            "- **Средний платёж** — сколько рублей приносит одна успешная оплата."
        )

    st.subheader("Отмены по каналам")

    def channel_table(channel_counts: Any) -> pd.DataFrame:
        if not isinstance(channel_counts, dict) or not channel_counts:
            return pd.DataFrame(columns=["Канал", "Отмены", "Доля"])
        rows = sorted(
            ((str(channel), int(count)) for channel, count in channel_counts.items()),
            key=lambda item: item[1], reverse=True,
        )
        total = sum(count for _, count in rows)
        return pd.DataFrame([{
            "Канал": channel,
            "Отмены": format_count(count),
            "Доля": f"{count / total:.1%}" if total else "н/д",
        } for channel, count in rows])

    channel_day, channel_week = st.columns(2)
    day_channels = channel_table(metrics.get("cancellations_by_channel"))
    week_channels = channel_table(metrics.get("cancellations_by_channel_7d"))
    with channel_day:
        st.markdown(f"**Выбранный день · {event_date:%d.%m.%Y}**")
        if day_channels.empty:
            st.caption("За эту дату отмен нет или разбивка ещё не сохранена.")
        else:
            st.dataframe(day_channels, width="stretch", hide_index=True)
    with channel_week:
        week_start = event_date - timedelta(days=6)
        st.markdown(f"**Последние 7 дней · {week_start:%d.%m}–{event_date:%d.%m.%Y}**")
        if week_channels.empty:
            st.caption("Полная недельная разбивка пока недоступна.")
        else:
            st.dataframe(week_channels, width="stretch", hide_index=True)

    with st.expander("Последние отчёты за выбранный период"):
        history = view.sort_values("event_date", ascending=False).head(14).copy()
        history_table = pd.DataFrame({
            "Дата событий": history["event_date"].dt.strftime("%d.%m.%Y"),
            "Дата отчёта": history["report_date"].dt.strftime("%d.%m.%Y"),
            "Выручка": history["revenue"].map(format_money),
            "Платежи": history["successful_payments"].map(format_count),
            "Активные подписки": history["active_subscriptions"].map(format_count),
            "Отмены": history["cancellations"].map(format_count),
            "Замечания": history["status"].map(lambda value: "Нет" if value == "ok" else "Есть"),
        })
        st.dataframe(history_table, width="stretch", hide_index=True)


render_dashboard()
