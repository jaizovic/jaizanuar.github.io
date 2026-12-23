import datetime as dt
import io
import pathlib
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest.mock import call, patch
from urllib.error import HTTPError

import update_reader_countries as updater


def http_error(status):
    return HTTPError("https://example.goatcounter.com/api/v0/stats/locations",
                     status, "Test error", None, io.BytesIO())


class ReaderCountryTests(unittest.TestCase):
    def test_404_then_success_retries_the_same_request(self):
        errors = [http_error(404) for _ in range(2)]
        with (
            patch.object(updater.urllib.request, "urlopen", side_effect=[
                *errors, io.BytesIO(b'{"stats": []}'),
            ]) as request,
            patch.object(updater.time, "sleep") as sleep,
            redirect_stderr(io.StringIO()) as stderr,
        ):
            self.assertEqual(updater.api_get("stats/locations", {"limit": 100}), {"stats": []})

        self.assertEqual(request.call_count, 3)
        self.assertTrue(all(attempt == request.call_args for attempt in request.call_args_list))
        self.assertEqual(sleep.call_args_list, [call(5), call(15)])
        self.assertEqual(stderr.getvalue().count("returned HTTP 404; retrying"), 2)

    def test_persistent_404_leaves_the_existing_feed_intact(self):
        now = dt.datetime(2026, 12, 24, 12, tzinfo=dt.timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            feed = pathlib.Path(directory) / "reader-countries.json"
            original = '{"countries": [{"code": "MY", "name": "Malaysia"}]}\n'
            feed.write_text(original, encoding="utf-8")
            errors = [http_error(404) for _ in range(4)]
            with (
                patch.object(updater, "API_TOKEN", "test-token"),
                patch.object(updater, "OUTPUT_PATH", feed),
                patch.object(updater, "FIRST_COUNT_DATE", now.date()),
                patch.object(updater.dt, "datetime", wraps=dt.datetime) as clock,
                patch.object(updater.urllib.request, "urlopen", side_effect=errors) as request,
                patch.object(updater.time, "sleep") as sleep,
                redirect_stderr(io.StringIO()) as stderr,
            ):
                clock.now.return_value = now
                self.assertEqual(updater.main(), 1)

            self.assertEqual(request.call_count, 4)
            self.assertEqual(sleep.call_args_list, [call(5), call(15), call(30)])
            self.assertIn("Could not read GoatCounter history: stats/locations returned HTTP 404", stderr.getvalue())
            self.assertEqual(feed.read_text(encoding="utf-8"), original)

    def test_authentication_errors_fail_without_retrying(self):
        for status in (401, 403):
            with (
                self.subTest(status=status),
                patch.object(updater.urllib.request, "urlopen", side_effect=http_error(status)) as request,
                patch.object(updater.time, "sleep") as sleep,
            ):
                with self.assertRaisesRegex(updater.GoatCounterAPIError, f"HTTP {status}"):
                    updater.api_get("stats/locations")
                request.assert_called_once()
                sleep.assert_not_called()

    def test_collects_at_most_50_distinct_codes_in_recency_order(self):
        now = dt.datetime(2026, 12, 24, 12, tzinfo=dt.timezone.utc)
        rows = [
            {"code": f"{first}{second}", "name": f"{first}{second}"}
            for first in "ABC" for second in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        ]
        with (
            patch.object(updater, "FIRST_COUNT_DATE", now.date() - dt.timedelta(days=3)),
            patch.object(updater, "day_locations", side_effect=[rows[:20], rows[15:]]) as locations,
            patch.object(updater.time, "sleep"),
        ):
            self.assertEqual(updater.collect_recent_countries(now), rows[:50])
        self.assertEqual(locations.call_args_list, [
            call(now.date(), now),
            call(now.date() - dt.timedelta(days=1), now),
        ])
