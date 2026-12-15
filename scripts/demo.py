"""Локальная демонстрация без учётных данных, сети и настоящей истории."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd

from prime.config import get_settings
from prime.pipeline import format_console_report, process_report
from prime.sql_source import QUERY_CONTRACTS
from prime.storage import Storage


def generate() -> None:
    settings = get_settings()
    rows = {name: [] for name in QUERY_CONTRACTS}
    start = date(2026, 1, 1)
    for i in range(49):
        day = start + timedelta(days=i)
        count = 250 + i % 7 + i // 7
        price = 300 if i < 42 else 320
        rows["payments"].append(dict(day=day, revenue=count * price, successful_payments=count,
            failed_payments=6, paid_subscriptions=count, nonpositive_amounts=0,
            duplicate_charges=0, revenue_reconciliation_delta=0))
        cancellations = 120 if i == 45 else 15
        rows["subscriptions"].append(dict(day=day, active_subscriptions=10000 + 10*i - (105 if i >= 45 else 0),
            new_subscriptions=25, cancellations=cancellations, partner_telecom_cancellations=cancellations,
            cancellations_by_channel={"partner_telecom": cancellations}))
        rows["transactions"].append(dict(day=day, transactions=500+i, invalid_transactions=0))
        rows["sessions"].append(dict(day=day, sessions=5000+i, invalid_sessions=0))
        rows["support"].append(dict(day=day, support_tickets=30+i%7))
    Storage(settings.local_db_path).save_sources({k: pd.DataFrame(v) for k, v in rows.items()})
    for offset in range(29, 50):
        report = process_report(settings, start + timedelta(days=offset), send_telegram=False,
                                queue_notifications=False, offline=True)
    print("Искусственные данные • 21 отчёт", format_console_report(report), sep="\n", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--console", action="store_true", help="Завершить без открытия Streamlit")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="prime-demo-") as tmp:
        os.environ.update(PRIME_DEMO="1", PRIME_DSN="", TELEGRAM_BOT_TOKEN="", TELEGRAM_CHAT_ID="",
                          DASHBOARD_URL="", LOCAL_DB_PATH=str(Path(tmp) / "demo.sqlite"),
                          LOG_DIR=str(Path(tmp) / "logs"), REPORT_DIR=str(Path(tmp) / "reports"))
        generate()
        if not args.console:
            dashboard = Path(__file__).resolve().parents[1] / "src/prime/dashboard.py"
            subprocess.run([sys.executable, "-m", "streamlit", "run", str(dashboard),
                            "--server.address=127.0.0.1", "--browser.gatherUsageStats=false"], check=True)
