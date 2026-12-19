from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import date
from pathlib import Path

from prime.config import get_settings
from prime.errors import PrimeMonitorError
from prime.logging_config import configure_logging
from prime.pipeline import format_console_report, process_report, run_backfill, run_replay
from prime.storage import Storage
from prime.telegram import flush_outbox, send_failure_notice


def _date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Дата должна иметь формат YYYY-MM-DD") from exc


def _output_path(value: str) -> Path:
    path = Path(value)
    if path.suffix.lower() not in {".txt", ".json"}:
        raise argparse.ArgumentTypeError("Файл отчёта должен иметь расширение .txt или .json")
    return path


def _write_report_file(payload: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    content = (
        json.dumps(payload, ensure_ascii=False, indent=2, default=str)
        if path.suffix.lower() == ".json"
        else format_console_report(payload)
    )
    path.write_text(content + "\n", encoding="utf-8")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="prime", description="Система мониторинга подписки ПРАЙМ")
    sub = parser.add_subparsers(dest="command", required=True)
    report = sub.add_parser("report", help="Сформировать отчёт за дату; анализируются события предыдущего дня")
    report.add_argument("--date", type=_date, required=True, dest="report_date")
    report.add_argument("--no-telegram", action="store_true", help="Сохранить отчёт локально, не отправляя сообщения")
    report.add_argument("--cached", action="store_true", help="Использовать локальные снимки без базы и HTTP API")
    report.add_argument("--json", action="store_true", help="Вывести отчёт в JSON")
    report.add_argument(
        "--output", type=_output_path, metavar="FILE",
        help="Дополнительно сохранить отчёт в .txt (читаемый текст) или .json",
    )

    replay = sub.add_parser("replay", help="Обработать следующую историческую дату")
    replay.add_argument("--no-telegram", action="store_true", help="Обработать дату без отправки и постановки сообщений в очередь")

    backfill = sub.add_parser("backfill", help="Пересчитать диапазон без отправки в Telegram")
    backfill.add_argument("--start", type=_date, required=True)
    backfill.add_argument("--end", type=_date, required=True)

    sub.add_parser("flush", help="Отправить накопившиеся сообщения из очереди Telegram")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    settings = get_settings()
    configure_logging(settings.log_dir)
    log = logging.getLogger(__name__)
    current_date: date | None = getattr(args, "report_date", None)
    try:
        if args.command == "report":
            payload = process_report(
                settings, args.report_date,
                send_telegram=not args.no_telegram and not args.cached,
                queue_notifications=not args.no_telegram and not args.cached,
                offline=args.cached,
                manual_request=True,
            )
            if args.output:
                _write_report_file(payload, args.output)
                print(f"Файл отчёта сохранён: {args.output}")
            print(json.dumps(payload, ensure_ascii=False, indent=2, default=str) if args.json else format_console_report(payload))
        elif args.command == "replay":
            current_date = Storage(settings.local_db_path).next_replay_date(settings.replay_start_date, settings.replay_end_date)
            report = run_replay(settings, send_telegram=not args.no_telegram)
            if report is not None:
                print(format_console_report(report))
            else:
                print("До конца учебной истории новых дат нет.")
        elif args.command == "backfill":
            current_date = args.start
            result = run_backfill(settings, args.start, args.end)
            print(f"Пересчитано отчётов: {len(result)}. Результаты сохранены в {settings.report_dir}.")
        elif args.command == "flush":
            count = flush_outbox(
                Storage(settings.local_db_path), settings.telegram_token,
                settings.telegram_chat_id, settings.http_timeout_seconds,
                settings.dashboard_url, settings.http_retries,
            )
            print(f"Отправлено сообщений: {count}")
    except Exception as exc:
        log.error("Команда %s завершилась ошибкой (%s)", args.command, type(exc).__name__)
        if args.command in {"report", "replay"} and not args.no_telegram and not getattr(args, "cached", False):
            send_failure_notice(
                settings.telegram_token, settings.telegram_chat_id, current_date,
                exc, settings.http_timeout_seconds, settings.http_retries,
            )
        if isinstance(exc, PrimeMonitorError):
            print(f"Ошибка: {exc}", file=sys.stderr)
        else:
            print(f"Ошибка: {type(exc).__name__}", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
