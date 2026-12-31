from contextlib import redirect_stderr
from datetime import datetime, timezone
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import requests

import product_link_checker as checker


class ProductCheckerTests(unittest.TestCase):
    class FakeClock:
        def __init__(self):
            self.value = 0.0
            self.waits = []

        def __call__(self):
            return self.value

        def sleep(self, seconds):
            self.waits.append(seconds)
            self.value += seconds

    @staticmethod
    def response(status, retry_after=None, url="https://shop.example/item", history=()):
        response = Mock(status_code=status, url=url, history=list(history))
        response.headers = (
            {"Retry-After": retry_after} if retry_after is not None else {}
        )
        return response

    def check_with_responses(self, responses, fake_clock=None, wall_clock=None):
        fake_clock = fake_clock or self.FakeClock()
        session = Mock(get=Mock(side_effect=responses))
        result = checker.check_product(
            "Org",
            "org",
            "Item",
            "https://shop.example/item",
            session,
            clock=fake_clock,
            sleeper=fake_clock.sleep,
            wall_clock=wall_clock
            or (lambda: datetime(2026, 12, 30, tzinfo=timezone.utc)),
        )
        return result, session, fake_clock

    def test_main_loads_yaml_checks_links_and_publishes_aggregate_issue(self):
        fixed_now = datetime(2026, 12, 30, 23, 0, tzinfo=timezone.utc)

        class FixedDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return (
                    fixed_now.astimezone(tz) if tz else fixed_now.replace(tzinfo=None)
                )

        response = Mock(status_code=404, url="https://shop.example/item", history=[])
        github_response = Mock(status_code=201)
        with tempfile.TemporaryDirectory() as directory:
            organization_dir = Path(directory) / "organizations"
            organization_dir.mkdir()
            fixture = organization_dir / "fixture.yaml"
            fixture.write_text(
                "nazwa: Test Org\n"
                "adres: test-org\n"
                "produkty:\n"
                "  - nazwa: Test Item\n"
                "    link: https://shop.example/item\n",
                encoding="utf-8",
            )
            with (
                patch.dict(
                    os.environ,
                    {
                        "GITHUB_REPOSITORY": "owner/repo",
                        "GITHUB_RUN_ID": "456",
                        "GITHUB_TOKEN": "test-token",
                    },
                    clear=True,
                ),
                patch.object(Path, "glob", return_value=[fixture]),
                patch.object(checker, "datetime", FixedDatetime),
                patch.object(checker.requests, "get", return_value=response) as get,
                patch.object(
                    checker.requests, "post", return_value=github_response
                ) as post,
            ):
                self.assertEqual(checker.main(), 0)

        get.assert_called_once_with(
            "https://shop.example/item",
            headers=checker.REQUEST_HEADERS,
            timeout=checker.REQUEST_TIMEOUT,
            allow_redirects=True,
            stream=True,
        )
        post.assert_called_once()
        args, kwargs = post.call_args
        self.assertEqual(args[0], "https://api.github.com/repos/owner/repo/issues")
        self.assertEqual(
            kwargs["json"]["title"],
            "Weryfikacja linków - 2026-12-30",
        )
        self.assertIn("Test Item", kwargs["json"]["body"])
        self.assertIn("HTTP 404", kwargs["json"]["body"])
        self.assertIn(
            "https://github.com/owner/repo/actions/runs/456",
            kwargs["json"]["body"],
        )
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer test-token")
        self.assertEqual(kwargs["timeout"], checker.REQUEST_TIMEOUT)

    def test_publish_without_findings_makes_no_api_call(self):
        session = Mock(get=Mock(side_effect=[self.response(200), self.response(200)]))
        published = checker.publish_results(
            [], "owner/repo", "123", "secret", session=session
        )
        self.assertFalse(published)
        session.post.assert_not_called()

    def test_publish_findings_makes_one_authenticated_aggregate_request(self):
        result = checker.CheckResult(
            "Org",
            "org",
            "Item",
            "https://shop.example/item",
            404,
            (),
            None,
            "not_found",
        )
        session = Mock()
        session.post.return_value.status_code = 201
        published = checker.publish_results(
            [result],
            "owner/repo",
            "123",
            "top-secret",
            session=session,
            run_date=datetime(2026, 12, 30, 23, 0, tzinfo=timezone.utc),
        )
        self.assertTrue(published)
        session.post.assert_called_once()
        args, kwargs = session.post.call_args
        self.assertEqual(args[0], "https://api.github.com/repos/owner/repo/issues")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer top-secret")
        self.assertNotIn("top-secret", args[0])
        self.assertEqual(kwargs["json"]["title"], "Weryfikacja linków - 2026-12-30")
        self.assertIn(
            "https://github.com/owner/repo/actions/runs/123", kwargs["json"]["body"]
        )
        self.assertIn("Item", kwargs["json"]["body"])
        self.assertNotIn("top-secret", kwargs["json"]["body"])

    def test_main_reports_api_failure_without_token(self):
        error = requests.ConnectionError("request failed")
        stderr = io.StringIO()
        result = checker.CheckResult(
            "Org",
            "org",
            "Item",
            "https://shop.example/item",
            404,
            (),
            None,
            "not_found",
        )
        with (
            patch.dict(
                os.environ,
                {
                    "GITHUB_REPOSITORY": "owner/repo",
                    "GITHUB_RUN_ID": "123",
                    "GITHUB_TOKEN": "top-secret",
                },
                clear=True,
            ),
            patch.object(checker, "load_organizations", return_value=[]),
            patch.object(checker, "check_records", return_value=[result]),
            patch.object(checker.requests, "post", side_effect=error),
            redirect_stderr(stderr),
        ):
            self.assertEqual(checker.main(), 1)
        self.assertIn(
            "GitHub issue creation request failed (ConnectionError)", stderr.getvalue()
        )
        self.assertNotIn("top-secret", stderr.getvalue())

    def test_publish_http_failure_is_not_retried(self):
        result = checker.CheckResult(
            "Org",
            "org",
            "Item",
            "https://shop.example/item",
            404,
            (),
            None,
            "not_found",
        )
        session = Mock()
        session.post.return_value.status_code = 403
        with self.assertRaisesRegex(RuntimeError, "HTTP 403"):
            checker.publish_results([result], "owner/repo", "123", "secret", session)
        session.post.assert_called_once()

    def test_main_requires_github_metadata_and_token(self):
        stderr = io.StringIO()
        with patch.dict(os.environ, {}, clear=True), redirect_stderr(stderr):
            self.assertEqual(checker.main(), 2)
        self.assertIn("GITHUB_REPOSITORY", stderr.getvalue())
        self.assertIn("GITHUB_RUN_ID", stderr.getvalue())
        self.assertIn("GITHUB_TOKEN", stderr.getvalue())

    def test_renders_grouped_reportable_results_with_run_and_diagnostics(self):
        results = [
            checker.CheckResult(
                "Żółty [Sklep]",
                "zolty-sklep",
                "A *product*",
                "https://shop.example/a?x=1&y=2",
                404,
                ((301, "https://shop.example/old"),),
                "https://shop.example/new",
                "not_found",
            ),
            checker.CheckResult(
                "Żółty [Sklep]",
                "zolty-sklep",
                "Server item",
                "https://shop.example/b",
                503,
                (),
                "https://shop.example/b",
                "server_error",
            ),
            checker.CheckResult(
                "Other",
                None,
                "No slug",
                "https://shop.example/c",
                404,
                (),
                None,
                "not_found",
            ),
            checker.CheckResult(
                "Żółty [Sklep]",
                "zolty-sklep",
                "Working",
                "https://shop.example/ok",
                200,
                (),
                None,
                "working",
            ),
            checker.CheckResult(
                "Żółty [Sklep]",
                "zolty-sklep",
                "Blocked",
                "https://shop.example/blocked",
                403,
                (),
                None,
                "inconclusive",
            ),
        ]
        body = checker.render_issue_body(results, "owner/repo", 12345)
        self.assertIn(
            "[View this Actions run](<https://github.com/owner/repo/actions/runs/12345>)",
            body,
        )
        self.assertIn(r"[Żółty \[Sklep\]](<https://wyslij.co/zolty-sklep/>)", body)
        self.assertIn(
            r"[A \*product\*](<https://shop.example/a?x=1&y=2>) — HTTP 404",
            body,
        )
        self.assertIn("## Other", body)
        self.assertNotIn("wyslij.co/Other", body)
        self.assertIn("Redirect (HTTP 301): <https://shop.example/old>", body)
        self.assertIn("Final URL:", body)
        self.assertIn("HTTP 503 — server error", body)
        self.assertIn(
            "does not establish that the listing is permanently unavailable", body
        )
        self.assertNotIn("Working", body)
        self.assertNotIn("Blocked", body)
        self.assertLess(body.index("## Other"), body.index("## [Ż"))

    def test_escapes_markdown_destination_characters(self):
        result = checker.CheckResult(
            "Org",
            "org",
            "Item",
            "https://shop.example/a b_(c)",
            404,
            (),
            None,
            "not_found",
        )
        body = checker.render_issue_body([result], "owner/repo", "42")
        self.assertIn("[Item](<https://shop.example/a%20b_%28c%29>)", body)

    def test_issue_body_links_organization_using_first_slug_alias(self):
        result = checker.CheckResult(
            "House of Cats",
            "hocowi",
            "Item",
            "https://shop.example/item",
            404,
            (),
            None,
            "not_found",
        )
        body = checker.render_issue_body([result], "owner/repo", "42")
        self.assertIn("## [House of Cats](<https://wyslij.co/hocowi/>)", body)

    def test_extracts_valid_records_and_skips_malformed_fields(self):
        records = [
            {
                "nazwa": "Org",
                "adres": "org",
                "produkty": [
                    {"nazwa": "Item", "link": "https://shop.example/item"},
                    {"nazwa": "Bad URL", "link": "javascript:alert(1)"},
                    {"link": "https://shop.example/unnamed"},
                    None,
                ],
            },
            {
                "nazwa": "No slug",
                "produkty": [{"nazwa": "Item", "link": "https://shop.example"}],
            },
            {
                "nazwa": "House of Cats",
                "adres": ["hocowi", "house-of-cats"],
                "produkty": [{"nazwa": "Item", "link": "https://shop.example/cats"}],
            },
        ]
        self.assertEqual(
            checker.extract_products(records),
            [
                ("Org", "org", "Item", "https://shop.example/item"),
                ("No slug", None, "Item", "https://shop.example"),
                ("House of Cats", "hocowi", "Item", "https://shop.example/cats"),
            ],
        )

    def test_redirect_history_final_url_and_cleanup(self):
        response = Mock(status_code=200, url="https://shop.example/new")
        response.history = [Mock(status_code=301, url="https://shop.example/old")]
        result = checker.check_product(
            "Org",
            "org",
            "Item",
            "https://shop.example/old",
            Mock(get=Mock(return_value=response)),
        )
        self.assertEqual(result.redirect_history, ((301, "https://shop.example/old"),))
        self.assertEqual(result.final_url, "https://shop.example/new")
        self.assertEqual(result.classification, "working")
        response.close.assert_called_once()

    def test_status_classes(self):
        expected = {
            200: "working",
            404: "not_found",
            500: "server_error",
            503: "server_error",
            403: "inconclusive",
            302: "inconclusive",
        }
        for status, classification in expected.items():
            self.assertEqual(checker.classify_status(status), classification)

    def test_http_403_response_is_inconclusive_and_not_reportable(self):
        response = Mock(status_code=403, url="https://shop.example/item", history=[])
        session = Mock(get=Mock(return_value=response))
        with self.assertLogs(checker.LOGGER, level="WARNING") as logs:
            result = checker.check_product("Org", "org", "Item", response.url, session)
        self.assertEqual(result.status_code, 403)
        self.assertEqual(result.classification, "inconclusive")
        self.assertFalse(result.reportable)
        self.assertIn("Org / Item", logs.output[0])
        self.assertIn(response.url, logs.output[0])
        self.assertIn("HTTP 403", logs.output[0])
        publisher = Mock()
        self.assertFalse(
            checker.publish_results(
                [result], "owner/repo", "123", "secret", session=publisher
            )
        )
        publisher.post.assert_not_called()
        session.get.assert_called_once()
        response.close.assert_called_once()

    def test_http_502_response_is_server_error_and_reportable(self):
        response = Mock(status_code=502, url="https://shop.example/item", history=[])
        result = checker.check_product(
            "Org", "org", "Item", response.url, Mock(get=Mock(return_value=response))
        )
        self.assertEqual(result.status_code, 502)
        self.assertEqual(result.classification, "server_error")
        self.assertTrue(result.reportable)
        response.close.assert_called_once()

    def test_404_is_not_retried(self):
        response = Mock(status_code=404, url="https://shop.example/item", history=[])
        session = Mock(get=Mock(return_value=response))
        result = checker.check_product("Org", "org", "Item", response.url, session)
        self.assertEqual(result.classification, "not_found")
        session.get.assert_called_once_with(
            response.url,
            headers=checker.REQUEST_HEADERS,
            timeout=checker.REQUEST_TIMEOUT,
            allow_redirects=True,
            stream=True,
        )

    def test_429_delta_seconds_retries_once_and_uses_final_response(self):
        first = self.response(429, "6", "https://shop.example/limited")
        final = self.response(404, url="https://shop.example/final")
        final.history = [Mock(status_code=302, url="https://shop.example/redirect")]
        result, session, fake_clock = self.check_with_responses([first, final])
        self.assertEqual(session.get.call_count, 2)
        self.assertGreaterEqual(fake_clock.value, 6)
        self.assertEqual(result.status_code, 404)
        self.assertEqual(result.classification, "not_found")
        self.assertEqual(result.final_url, "https://shop.example/final")
        self.assertEqual(
            result.redirect_history, ((302, "https://shop.example/redirect"),)
        )
        first.close.assert_called_once()
        final.close.assert_called_once()

    def test_429_http_date_is_honored(self):
        now = datetime(2026, 12, 30, tzinfo=timezone.utc)
        retry_at = "Wed, 30 Dec 2026 00:00:05 GMT"
        result, session, fake_clock = self.check_with_responses(
            [self.response(429, retry_at), self.response(200)],
            wall_clock=lambda: now,
        )
        self.assertEqual(session.get.call_count, 2)
        self.assertGreaterEqual(fake_clock.value, 5)
        self.assertEqual(result.classification, "working")

    def test_429_short_valid_retry_after_uses_five_second_minimum_and_logs_it(self):
        responses = [self.response(429, "1"), self.response(429)]
        session = Mock(get=Mock(side_effect=responses))
        fake_clock = self.FakeClock()
        with self.assertLogs(checker.LOGGER, level="WARNING") as logs:
            result = checker.check_product(
                "Org",
                "org",
                "Item",
                "https://shop.example/item",
                session,
                clock=fake_clock,
                sleeper=fake_clock.sleep,
            )
        self.assertEqual(session.get.call_count, 2)
        self.assertEqual(fake_clock.waits, [5])
        self.assertEqual(result.classification, "inconclusive")
        self.assertIn("Retry-After='1'; waiting 5.000 seconds", logs.output[0])

    def test_429_without_or_with_invalid_header_uses_fallback_retry(self):
        for retry_after in (None, "invalid"):
            with self.subTest(retry_after=retry_after):
                responses = [
                    self.response(429, retry_after),
                    self.response(429),
                ]
                session = Mock(get=Mock(side_effect=responses))
                fake_clock = self.FakeClock()
                with self.assertLogs(checker.LOGGER, level="WARNING") as logs:
                    result = checker.check_product(
                        "Org",
                        "org",
                        "Item",
                        "https://shop.example/item",
                        session,
                        clock=fake_clock,
                        sleeper=fake_clock.sleep,
                    )
                self.assertEqual(session.get.call_count, 2)
                self.assertEqual(fake_clock.waits, [10])
                self.assertEqual(result.classification, "inconclusive")
                self.assertFalse(result.reportable)
                self.assertEqual(len(logs.output), 2)
                self.assertIn("waiting 10.000 seconds", logs.output[0])
                self.assertIn("HTTP 429", logs.output[1])
                for response in responses:
                    response.close.assert_called_once()

    def test_429_retry_after_over_30_seconds_stops_checks_for_host(self):
        records = [
            {
                "nazwa": "Org",
                "adres": "org",
                "produkty": [
                    {"nazwa": "Limited", "link": "https://shop.example/limited"},
                    {"nazwa": "Also limited", "link": "https://shop.example/other"},
                    {"nazwa": "Other host", "link": "https://other.example/item"},
                ],
            }
        ]
        responses = [self.response(429, "300"), self.response(200)]
        session = Mock(get=Mock(side_effect=responses))
        fake_clock = self.FakeClock()
        with self.assertLogs(checker.LOGGER, level="WARNING") as logs:
            results = checker.check_records(
                records,
                session,
                clock=fake_clock,
                sleeper=fake_clock.sleep,
            )
        self.assertEqual(session.get.call_count, 2)
        self.assertEqual(fake_clock.waits, [])
        self.assertEqual(
            [result.classification for result in results],
            ["inconclusive", "inconclusive", "working"],
        )
        self.assertIn(
            "Retry-After='300' exceeds 30 seconds, stopping checks for host "
            "shop.example",
            logs.output[0],
        )
        responses[0].close.assert_called_once()
        responses[1].close.assert_called_once()

    def test_second_429_is_final_inconclusive_and_logged(self):
        responses = [self.response(429, "2"), self.response(429, "2")]
        session = Mock(get=Mock(side_effect=responses))
        fake_clock = self.FakeClock()
        with self.assertLogs(checker.LOGGER, level="WARNING") as logs:
            result = checker.check_product(
                "Org",
                "org",
                "Item",
                "https://shop.example/item",
                session,
                clock=fake_clock,
                sleeper=fake_clock.sleep,
            )
        self.assertEqual(session.get.call_count, 2)
        self.assertEqual(result.status_code, 429)
        self.assertEqual(result.classification, "inconclusive")
        self.assertIn("HTTP 429", logs.output[-1])
        for response in responses:
            response.close.assert_called_once()

    def test_per_host_spacing_skips_unrelated_hosts(self):
        records = [
            {
                "nazwa": "A",
                "adres": "a",
                "produkty": [
                    {"nazwa": "One", "link": "https://shop.example/one"},
                    {"nazwa": "Two", "link": "https://shop.example/two"},
                ],
            },
            {
                "nazwa": "B",
                "adres": "b",
                "produkty": [
                    {"nazwa": "Other", "link": "https://elsewhere.example/item"},
                ],
            },
        ]
        session = Mock(
            get=Mock(
                side_effect=[self.response(200), self.response(200), self.response(200)]
            )
        )
        fake_clock = self.FakeClock()
        results = checker.check_records(
            records, session, clock=fake_clock, sleeper=fake_clock.sleep
        )
        self.assertEqual(len(results), 3)
        self.assertEqual(fake_clock.waits, [1.0])

    def test_allegro_root_and_subdomains_are_skipped_only(self):
        urls = [
            "https://allegro.pl/oferta/item",
            "https://www.allegro.pl/oferta/item",
            "https://business.allegro.pl/oferta/item",
            "https://allegro.pl.evil.example/item",
            "https://notallegro.pl/item",
        ]
        session = Mock(get=Mock(side_effect=[self.response(200), self.response(200)]))
        results = [
            checker.check_product("Org", "org", "Item", url, session) for url in urls
        ]
        self.assertEqual(session.get.call_count, 2)
        self.assertEqual(
            [result.classification for result in results],
            ["skipped", "skipped", "skipped", "working", "working"],
        )
        self.assertFalse(any(result.reportable for result in results))

    def test_timeout_and_dns_are_inconclusive(self):
        for error in (
            requests.Timeout("slow"),
            requests.ConnectionError("DNS failure"),
        ):
            session = Mock(get=Mock(side_effect=error))
            result = checker.check_product(
                "Org", "org", "Item", "https://shop.example/item", session
            )
            self.assertEqual(result.classification, "inconclusive")
            self.assertFalse(result.reportable)


if __name__ == "__main__":
    unittest.main()
