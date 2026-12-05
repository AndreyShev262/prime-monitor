"""Курс ЦБ за единицу валюты и локальное хранилище курсов."""

import logging
import sqlite3
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, DecimalException
from email.utils import parsedate_to_datetime
from math import ceil

import requests

URL = "https://www.cbr.ru/scripts/XML_daily.asp"
ATTEMPTS = 3
TIMEOUT = (3, 10)
MAX_RETRY_WAIT = 30
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Rate:
    requested_day: date
    currency: str
    rate_day: date
    rub_per_unit: Decimal


class RateError(Exception):
    """Курс за день получить не удалось."""


def retry_after_seconds(header: str) -> int | None:
    header = header.strip()
    if not header:
        return None
    if header.isascii() and header.isdecimal():
        digits = header.lstrip("0")
        if len(digits) > len(str(MAX_RETRY_WAIT)):
            return MAX_RETRY_WAIT + 1
        return int(digits or "0")

    try:
        retry_at = parsedate_to_datetime(header)
    except ValueError:
        return None
    if retry_at.tzinfo is None:
        retry_at = retry_at.replace(tzinfo=timezone.utc)
    return max(0, ceil((retry_at - datetime.now(timezone.utc)).total_seconds()))


def fetch_xml(day: date) -> bytes:
    for attempt in range(1, ATTEMPTS + 1):
        wait = 2 ** (attempt - 1)
        try:
            response = requests.get(
                URL, params={"date_req": day.strftime("%d/%m/%Y")}, timeout=TIMEOUT
            )
        except (
            requests.Timeout, requests.ConnectionError, requests.exceptions.ChunkedEncodingError
        ) as error:
            reason = type(error).__name__
        except requests.RequestException as error:
            raise RateError(type(error).__name__) from None
        else:
            status = response.status_code
            if status == 200:
                return response.content
            reason = f"HTTP {status}"
            if status != 429 and not 500 <= status < 600:
                raise RateError(reason)
            if attempt < ATTEMPTS:
                retry_after = retry_after_seconds(response.headers.get("Retry-After", ""))
                if retry_after is not None:
                    wait = retry_after

        if attempt == ATTEMPTS:
            raise RateError(f"{reason}, попыток: {attempt}")
        if wait > MAX_RETRY_WAIT:
            raise RateError(f"{reason}: Retry-After превышает {MAX_RETRY_WAIT} с")
        log.warning("ЦБ %s: попытка %d, %s. Повтор через %d с", day, attempt, reason, wait)
        time.sleep(wait)


def _decimal(value: str) -> Decimal:
    return Decimal(value.strip().replace(",", "."))


def parse_rate(xml: bytes, day: date, currency: str) -> Rate:
    try:
        root = ET.fromstring(xml)
        rate_day = datetime.strptime(root.attrib["Date"], "%d.%m.%Y").date()
        for valute in root.iter("Valute"):
            if valute.findtext("CharCode") != currency:
                continue
            unit_rate = valute.findtext("VunitRate")
            if unit_rate and unit_rate.strip():
                rate = _decimal(unit_rate)
            else:
                rate = _decimal(valute.findtext("Value", "")) / _decimal(
                    valute.findtext("Nominal", "")
                )
            if rate.is_finite() and rate > 0:
                return Rate(day, currency, rate_day, rate)
            break
    except (ET.ParseError, KeyError, ValueError, DecimalException):
        raise RateError("Некорректный XML или курс") from None
    raise RateError(f"В ответе нет корректного курса {currency}")


def init_rates(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE IF NOT EXISTS fx_rates (
            requested_day TEXT NOT NULL,
            currency TEXT NOT NULL,
            rate_day TEXT NOT NULL,
            rub_per_unit TEXT NOT NULL,
            PRIMARY KEY (requested_day, currency)
        )
    """)


def load_rates(
    connection: sqlite3.Connection, first: date, end: date, currency: str
) -> dict[date, Rate]:
    rows = connection.execute("""
        SELECT requested_day, rate_day, rub_per_unit
        FROM fx_rates
        WHERE currency = ? AND requested_day >= ? AND requested_day < ?
    """, (currency, first.isoformat(), end.isoformat()))
    rates = {}
    for requested_day, rate_day, value in rows:
        day = date.fromisoformat(requested_day)
        rates[day] = Rate(day, currency, date.fromisoformat(rate_day), Decimal(value))
    return rates


def save_rate(connection: sqlite3.Connection, rate: Rate) -> None:
    with connection:
        connection.execute("""
            INSERT INTO fx_rates (requested_day, currency, rate_day, rub_per_unit)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (requested_day, currency) DO UPDATE SET
                rate_day = excluded.rate_day,
                rub_per_unit = excluded.rub_per_unit
        """, (rate.requested_day.isoformat(), rate.currency, rate.rate_day.isoformat(),
              str(rate.rub_per_unit)))
