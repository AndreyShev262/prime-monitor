"""Команды ДЗ‑4 для недельного отчёта и сравнения баз."""

import argparse
import logging
from pathlib import Path

from prime.benchmark import CompareError, compare
from prime.payments import Week

log = logging.getLogger("prime")


def setup_logging() -> None:
    log_path = Path("logs/hw4.log")
    log_path.parent.mkdir(exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[logging.FileHandler(log_path, encoding="utf-8"), logging.StreamHandler()],
    )


def main() -> int:
    parser = argparse.ArgumentParser(prog="prime", description="Утренняя выручка ПРАЙМ")
    commands = parser.add_subparsers(dest="command", required=True)
    report = commands.add_parser("weekly-report", help="недельный отчёт с курсами ЦБ")
    report.add_argument("--variant", type=int, required=True, help="номер варианта ДЗ‑4")
    report.add_argument("--rates-db", type=Path, default=Path("data/hw4-rates.sqlite3"))
    benchmark = commands.add_parser("compare-databases", help="сверка и замеры двух баз")
    benchmark.add_argument("--variant", type=int, required=True, help="номер варианта ДЗ‑4")
    benchmark.add_argument("--repeats", type=int, default=3, help="число замеров на базу")
    args = parser.parse_args()

    try:
        week = Week.from_variant(args.variant)
    except (ValueError, OverflowError):
        parser.error("--variant должен быть положительным номером с допустимой датой")
    if args.command == "compare-databases" and args.repeats < 3:
        parser.error("--repeats должен быть не меньше трёх")

    setup_logging()
    log.info("%s: вариант %d, период %s — %s UTC",
             args.command, args.variant, week.start, week.days()[-1])
    try:
        if args.command == "weekly-report":
            from prime.weekly import build_report

            print(build_report(week, args.rates_db))
        else:
            print(compare(args.variant, args.repeats))
    except CompareError as error:
        log.error("%s", error)
        return 1
    except Exception as error:
        # В тексте исключения от драйвера может быть строка подключения.
        log.error("%s: %s", args.command, type(error).__name__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
