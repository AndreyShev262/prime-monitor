"""Замеры запросов к PostgreSQL и ClickHouse в отдельных процессах Python."""

import json
import logging
import subprocess
import sys
from dataclasses import dataclass
from datetime import date
from statistics import median
from time import perf_counter

from prime.payments import DATABASES, DailyPayment, Week, fill_week, payment_query

log = logging.getLogger(__name__)


class CompareError(Exception):
    """Замер или сверка не завершились."""


@dataclass(frozen=True)
class Measurement:
    times_ms: list[float]
    peak_mib: float
    payments: list[DailyPayment]


def peak_mib() -> float:
    """Пиковая резидентная память текущего процесса, МиБ."""
    if sys.platform == "win32":
        import psutil

        return psutil.Process().memory_info().peak_wset / 2**20

    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / (2**20 if sys.platform == "darwin" else 2**10)


def measure(database: str, week: Week, repeats: int) -> Measurement:
    with payment_query(database, week) as fetch:
        fetch()  # Прогрев соединения тем же запросом.
        times = []
        for _ in range(repeats):
            start = perf_counter()
            rows = fetch()
            times.append((perf_counter() - start) * 1000)
        peak = peak_mib()
    return Measurement(times, peak, fill_week(week, rows))


def measure_in_child(database: str, variant: int, repeats: int) -> Measurement:
    child = subprocess.run(
        [sys.executable, "-m", "prime.benchmark", database, str(variant), str(repeats)],
        capture_output=True,
        encoding="utf-8",
    )
    try:
        result = json.loads(child.stdout)
    except ValueError:
        raise CompareError(f"{database}: процесс замера завершился с кодом {child.returncode}") from None
    if child.returncode:
        raise CompareError(f"{database}: {result['error']}")
    payments = [
        DailyPayment(date.fromisoformat(day), attempts, successful, revenue)
        for day, attempts, successful, revenue in result["payments"]
    ]
    return Measurement(result["times_ms"], result["peak_mib"], payments)


def compare(variant: int, repeats: int) -> str:
    week = Week.from_variant(variant)
    pg, ch = (measure_in_child(db, variant, repeats) for db in DATABASES)
    for left, right in zip(pg.payments, ch.payments, strict=True):
        if left != right:
            message = (
                f"Расхождение на {left.day} (попытки, успешные, копейки): "
                f"PostgreSQL {tuple(left[1:])}, ClickHouse {tuple(right[1:])}"
            )
            raise CompareError(message)

    lines = [
        f"Период (UTC): {week.start} — {week.days()[-1]}. Показатели совпали за все семь дней.",
        "",
        "| База | Время повторов, мс | Медиана, мс | Пик памяти клиента, МиБ |",
        "|---|---|---:|---:|",
    ]
    for name, result in zip(("PostgreSQL", "ClickHouse"), (pg, ch)):
        times = ", ".join(f"{value:.2f}" for value in result.times_ms)
        lines.append(
            f"| {name} | {times} | {median(result.times_ms):.2f} | {result.peak_mib:.2f} |"
        )
    return "\n".join(lines)


def main() -> int:
    database, variant, repeats = sys.argv[1:]
    try:
        result = measure(database, Week.from_variant(int(variant)), int(repeats))
    except Exception as error:
        # Сообщения драйверов могут содержать настройки подключения.
        print(json.dumps({"error": type(error).__name__}))
        return 1
    print(json.dumps({
        "times_ms": result.times_ms,
        "peak_mib": result.peak_mib,
        "payments": result.payments,
    }, default=date.isoformat))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
