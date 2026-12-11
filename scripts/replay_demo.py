"""Пошаговый запуск исторических отчётов для локальной демонстрации.

По умолчанию создаёт отдельную SQLite-базу и обрабатывает события
2025-09-29—2025-10-06 с паузой в сутки между отчётами.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import date
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def parse_date(value: str) -> str:
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise argparse.ArgumentTypeError("используйте формат YYYY-MM-DD") from exc


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Показывает ежедневную работу мониторинга на исторических данных."
    )
    parser.add_argument("--start", type=parse_date, default="2025-09-30", help="первая дата отчёта")
    parser.add_argument("--end", type=parse_date, default="2025-10-07", help="последняя дата отчёта")
    parser.add_argument(
        "--interval", type=int, default=86400,
        help="пауза между отчётами в секундах (по умолчанию 86400 — сутки)",
    )
    args = parser.parse_args()

    start_date = date.fromisoformat(args.start)
    end_date = date.fromisoformat(args.end)
    if end_date < start_date:
        parser.error("--end не может быть раньше --start")
    if args.interval < 60:
        parser.error("--interval должен быть не меньше 60 секунд по формату проекта")

    # Эти пути намеренно фиксированы: демонстрационный прогон не должен
    # менять основную локальную базу и основные отчёты проекта.
    os.environ.update({
        "LOCAL_DB_PATH": "data/prime_replay_demo.sqlite",
        "REPORT_DIR": "reports/replay_demo",
        "LOG_DIR": "logs/replay_demo",
        "REPLAY_START_DATE": start_date.isoformat(),
        "REPLAY_END_DATE": end_date.isoformat(),
    })

    from prime.config import get_settings
    from prime.logging_config import configure_logging
    from prime.pipeline import format_console_report, run_replay

    settings = get_settings()
    configure_logging(settings.log_dir)
    print(f"Демо-база: {settings.local_db_path}", flush=True)
    print(f"Отчёты: {settings.report_dir}", flush=True)
    print(
        f"Диапазон отчётов: {start_date}—{end_date}; пауза: {args.interval} сек. "
        "Остановка: Ctrl+C.",
        flush=True,
    )

    total_steps = (end_date - start_date).days + 1
    interval_label = (
        f"{args.interval // 86400} дн." if args.interval % 86400 == 0
        else f"{args.interval // 3600} ч." if args.interval % 3600 == 0
        else f"{args.interval // 60} мин." if args.interval % 60 == 0
        else f"{args.interval} сек."
    )
    for step in range(total_steps):
        try:
            payload = run_replay(settings, send_telegram=False)
        except KeyboardInterrupt:
            print("\nДемо остановлено. Уже сформированные отчёты сохранены.", flush=True)
            return 0
        except Exception as exc:
            print(
                f"Прогон остановлен: ошибка {type(exc).__name__}. "
                "Исправьте подключение к источнику данных и запустите команду снова.",
                flush=True,
            )
            return 1

        if payload is None:
            print("Все даты диапазона уже обработаны.", flush=True)
            return 0

        print("\n" + format_console_report(payload), flush=True)
        if step + 1 < total_steps:
            print(
                f"Следующий день будет обработан через {interval_label}. "
                "Дашборд перечитает данные автоматически.",
                flush=True,
            )
            try:
                time.sleep(args.interval)
            except KeyboardInterrupt:
                print("\nДемо остановлено. Уже сформированные отчёты сохранены.", flush=True)
                return 0

    print("Диапазон обработан полностью.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
