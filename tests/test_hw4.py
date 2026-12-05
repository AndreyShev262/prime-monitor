"""Проверки работы с ЦБ на локальной базе курсов."""

import sqlite3
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from requests import Response

from prime.payments import Week, fill_week
from prime.weekly import format_week


class WeeklyReportTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.rates_db = Path(directory.name) / "rates.sqlite3"
        self.week = Week.from_variant(56)
        self.day = self.week.start
        self.payments = fill_week(self.week, [(self.day, 3, 2, 12500)])

    def run_report(self, status=None, retry_after=None):
        def fake_get(_url, *, params, timeout):
            requested = datetime.strptime(params["date_req"], "%d/%m/%Y").date()
            response = Response()
            response.status_code = status if status and requested == self.day else 200
            if response.status_code == 503 and retry_after is not None:
                response.headers["Retry-After"] = retry_after
            rate_date = "31.05.2025" if requested == self.day else requested.strftime("%d.%m.%Y")
            response._content = (
                f'<ValCurs Date="{rate_date}"><Valute><CharCode>CNY</CharCode>'
                '<VunitRate>10,8897</VunitRate></Valute></ValCurs>'
            ).encode()
            return response

        with patch("prime.fx.requests.get", side_effect=fake_get) as http, patch("prime.fx.time.sleep"):
            report = format_week(self.week, self.payments, self.rates_db)
        requested = [call.kwargs["params"]["date_req"] for call in http.call_args_list]
        return report, requested

    def count_rates(self):
        with closing(sqlite3.connect(self.rates_db)) as connection:
            return connection.execute("SELECT count(*) FROM fx_rates").fetchone()[0]

    def test_503_then_recovery_then_offline(self):
        day = self.day.strftime("%d/%m/%Y")
        incomplete, requested = self.run_report(503)
        self.assertEqual(len(incomplete.splitlines()[2:]), 7)
        self.assertIn(f"| {self.day} | 3 | 2 | 12500 | CNY |  |  |  | HTTP 503", incomplete)
        self.assertEqual(requested.count(day), 3)
        self.assertEqual(len(requested), 9)
        self.assertEqual(self.count_rates(), 6)

        complete, requested = self.run_report()
        self.assertEqual(requested, [day])
        self.assertIn(f"| {self.day} | 3 | 2 | 12500 | CNY | 2025-05-31 | 10.8897 | 11.48 |", complete)
        self.assertEqual(self.count_rates(), 7)

        cached, requested = self.run_report()
        self.assertEqual(requested, [])
        self.assertEqual(cached, complete)
        self.assertEqual(self.count_rates(), 7)

    def test_retry_after_above_limit_skips_rate(self):
        for retry_after in ("999999", "Wed, 01 Jan 2099 00:00:00 GMT"):
            with self.subTest(retry_after=retry_after):
                self.rates_db.unlink(missing_ok=True)
                report, requested = self.run_report(503, retry_after)

                self.assertEqual(len(report.splitlines()[2:]), 7)
                self.assertIn(
                    f"| {self.day} | 3 | 2 | 12500 | CNY |  |  |  | HTTP 503: "
                    "Retry-After превышает 30 с |",
                    report,
                )
                self.assertEqual(requested.count(self.day.strftime("%d/%m/%Y")), 1)
                self.assertEqual(len(requested), 7)
                self.assertEqual(self.count_rates(), 6)

    def test_403_is_not_retried(self):
        report, requested = self.run_report(403)
        self.assertEqual(requested.count(self.day.strftime("%d/%m/%Y")), 1)
        self.assertEqual(len(requested), 7)
        self.assertEqual(len(report.splitlines()[2:]), 7)
        self.assertIn(f"| {self.day} | 3 | 2 | 12500 | CNY |  |  |  | HTTP 403 |", report)
        self.assertEqual(self.count_rates(), 6)
