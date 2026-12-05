"""Дневные показатели платежей в PostgreSQL и ClickHouse."""

import os
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import NamedTuple

from dotenv import find_dotenv, load_dotenv
from sqlalchemy import text

from prime.config import get_engine

POSTGRES_SQL = text("""
    SELECT (paid_at AT TIME ZONE 'UTC')::date AS day,
           count(*) AS attempts,
           count(*) FILTER (WHERE status = 'success') AS successful,
           (coalesce(sum(amount) FILTER (WHERE status = 'success'), 0) * 100)::bigint
               AS revenue_kopecks
    FROM prime.payments
    WHERE paid_at >= :start_at AND paid_at < :end_at
    GROUP BY 1
    ORDER BY 1
""")

CLICKHOUSE_SQL = """
    SELECT toDate(paid_at, 'UTC') AS day,
           count() AS attempts,
           countIf(status = 'success') AS successful,
           toInt64(coalesce(sumIf(amount, status = 'success'), 0) * 100) AS revenue_kopecks
    FROM prime.payments
    WHERE paid_at >= toDateTime({start_at:String}, 'UTC')
      AND paid_at < toDateTime({end_at:String}, 'UTC')
    GROUP BY day
    ORDER BY day
"""

DATABASES = ("postgresql", "clickhouse")


@dataclass(frozen=True)
class Week:
    start: date
    end: date  # Правая граница SQL, не входит в неделю.
    currency: str

    @classmethod
    def from_variant(cls, variant: int) -> "Week":
        if variant < 1:
            raise ValueError("Номер варианта должен быть положительным")
        start = date(2025, 4, 7) + timedelta(days=variant - 1)
        currency = ("USD", "CNY", "JPY")[(variant - 1) % 3]
        return cls(start, start + timedelta(days=7), currency)

    def days(self) -> list[date]:
        return [self.start + timedelta(days=offset) for offset in range(7)]


class DailyPayment(NamedTuple):
    day: date
    attempts: int
    successful: int
    revenue_kopecks: int


@contextmanager
def payment_query(database: str, week: Week):
    """Открыть соединение и вернуть функцию, выполняющую запрос за неделю."""
    start_at = datetime.combine(week.start, time.min, tzinfo=timezone.utc)
    end_at = datetime.combine(week.end, time.min, tzinfo=timezone.utc)
    if database == "postgresql":
        engine = get_engine()
        try:
            with engine.connect() as connection:
                params = {"start_at": start_at, "end_at": end_at}

                def fetch():
                    return connection.execute(POSTGRES_SQL, params).fetchall()

                yield fetch
        finally:
            engine.dispose()
        return

    if database != "clickhouse":
        raise ValueError(f"Неизвестная база: {database}")

    import clickhouse_connect

    load_dotenv(find_dotenv(usecwd=True))
    username = os.getenv("CH_USER") or os.getenv("CH_USERNAME") or ""
    settings = {name: os.getenv(name) for name in ("CH_HOST", "CH_PORT", "CH_PASSWORD")}
    missing = [name for name, value in settings.items() if not value]
    if not username:
        missing.append("CH_USER")
    if missing:
        raise KeyError(", ".join(missing))
    client = clickhouse_connect.get_client(
        host=settings["CH_HOST"],
        port=int(settings["CH_PORT"]),
        username=username,
        password=settings["CH_PASSWORD"],
        database=os.getenv("CH_DATABASE", "prime"),
        secure=True,
        query_retries=0,
    )
    try:
        params = {
            "start_at": start_at.strftime("%Y-%m-%d %H:%M:%S"),
            "end_at": end_at.strftime("%Y-%m-%d %H:%M:%S"),
        }

        def fetch():
            return client.query(CLICKHOUSE_SQL, parameters=params).result_rows

        yield fetch
    finally:
        client.close()


def fill_week(week: Week, rows) -> list[DailyPayment]:
    by_day = {row[0]: DailyPayment(*row) for row in rows}
    return [by_day.get(day, DailyPayment(day, 0, 0, 0)) for day in week.days()]
