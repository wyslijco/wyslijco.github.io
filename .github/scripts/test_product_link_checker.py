import unittest
from unittest.mock import Mock

import requests

import product_link_checker as checker


class ProductCheckerTests(unittest.TestCase):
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
        ]
        self.assertEqual(
            checker.extract_products(records),
            [
                ("Org", "org", "Item", "https://shop.example/item"),
                ("No slug", None, "Item", "https://shop.example"),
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
        result = checker.check_product(
            "Org", "org", "Item", response.url, Mock(get=Mock(return_value=response))
        )
        self.assertEqual(result.status_code, 403)
        self.assertEqual(result.classification, "inconclusive")
        self.assertFalse(result.reportable)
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
            timeout=checker.REQUEST_TIMEOUT,
            allow_redirects=True,
            stream=True,
        )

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
