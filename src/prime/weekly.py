"""Недельный отчёт по платежам за вариант ДЗ‑4."""

import logging
import sqlite3
from contextlib import closing
from decimal import Decimal
from pathlib import Path

from prime.fx import RateError, fetch_xml, init_rates, load_rates, parse_rate, save_rate
from prime.payments import DailyPayment, Week, fill_week, payment_query

log = logging.getLogger(__name__)


def build_report(week: Week, rates_db: Path) -> str:
    with payment_query("postgresql", week) as fetch:
        payments = fill_week(week, fetch())
    return format_week(week, payments, rates_db)


def format_week(week: Week, payments: list[DailyPayment], rates_db: Path) -> str:
    lines = [
        "| День (UTC) | Попытки | Успешные | Выручка, коп. | Валюта | Дата курса | ₽ за единицу | Выручка в валюте | Примечание |",
        "|---|---:|---:|---:|---|---|---:|---:|---|",
    ]
    rates_db.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(rates_db)) as connection:
        init_rates(connection)
        rates = load_rates(connection, week.start, week.end, week.currency)
        for day, attempts, successful, revenue_kopecks in payments:
            rate = rates.get(day)
            note = rate_day = rub_per_unit = converted = ""
            if rate is None:
                try:
                    rate = parse_rate(fetch_xml(day), day, week.currency)
                except RateError as error:
                    note = str(error)
                    log.warning("ЦБ %s %s: %s", day, week.currency, note)
                else:
                    save_rate(connection, rate)
            if rate is not None:
                rate_day = rate.rate_day.isoformat()
                rub_per_unit = format(rate.rub_per_unit, "f")
                converted = f"{Decimal(revenue_kopecks) / 100 / rate.rub_per_unit:.2f}"
            lines.append(
                f"| {day} | {attempts} | {successful} | {revenue_kopecks} | "
                f"{week.currency} | {rate_day} | {rub_per_unit} | {converted} | {note} |"
            )
    return "\n".join(lines)
