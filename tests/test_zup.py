"""Synthetic ZUP checks. No office host or production credentials are used."""
import base64
import contextlib
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, MagicMock
from urllib.parse import parse_qs, unquote, urlsplit

from app import zup


class ZupCheckTest(unittest.TestCase):
    def setUp(self):
        self.settings = {"base_url": "https://example.test/ZUP/", "user": "Тест", "password": "test-only"}
        ssl = patch.object(zup.http.client, "HTTPSConnection")
        http = patch.object(zup.http.client, "HTTPConnection")
        self.https = ssl.start()
        self.http = http.start()
        self.addCleanup(ssl.stop)
        self.addCleanup(http.stop)
        for connection in (self.https, self.http):
            response = connection.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"value":[]}'

    def run_cli(self, values, terminal=False):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "config.json"
            original = json.dumps(values, ensure_ascii=False).encode("utf-8")
            config.write_bytes(original)
            output = StringIO()
            with patch.object(zup, "ROOT", folder), contextlib.redirect_stdout(output), \
                    patch.object(zup.sys, "stdin", MagicMock()), \
                    patch.object(output, "isatty", return_value=terminal):
                zup.sys.stdin.isatty.return_value = terminal
                status = zup.main()
            self.assertEqual(config.read_bytes(), original)
            return status, output.getvalue()

    def test_base_and_interface_urls_have_one_odata_prefix(self):
        for suffix in ("", "/", "/odata", "/odata/standard.odata/", "/odata/standard.odata/$metadata"):
            self.assertEqual(zup.endpoint("https://example.test:8443/ZUP" + suffix),
                             ("https", "example.test", 8443, "/ZUP/odata/standard.odata/"))
        self.assertEqual(zup.endpoint("https://example.test/ЗУП/")[3],
                         "/%D0%97%D0%A3%D0%9F/odata/standard.odata/")

    def test_rejects_ambiguous_or_sensitive_addresses(self):
        for bad in (None, "", "ftp://example.test/ZUP", "https://user:pass@example.test/ZUP",
                    "https://example.test:bad/ZUP", "https://example.test/../UT",
                    "https://example.test/ZUP?secret=123", "https://example.test/ZUP#fragment",
                    "https://example.test/ZUP/odata/standard.odata/Catalog_Orders"):
            with self.subTest(bad=bad), self.assertRaises(zup.ZupError):
                zup.endpoint(bad)

    def test_does_not_fall_back_to_ut(self):
        for cfg in ({}, {"zup": {}}, {"zup": {**self.settings, "password": ""}}):
            status, report = self.run_cli({**cfg, "onec": {"user": "UT-user", "password": "UT-secret"}})
            self.assertEqual(status, 1)
            self.assertNotIn("UT-secret", report)
        self.https.assert_not_called()
        self.http.assert_not_called()

    def test_only_one_get_selects_no_rows(self):
        status, report = self.run_cli({"zup": self.settings, "onec": {"password": "UT-secret"}})
        self.assertEqual(status, 0)
        self.assertNotIn("test-only", report)
        self.https.assert_called_once_with("example.test", None, timeout=15)
        conn = self.https.return_value
        conn.request.assert_called_once()
        method, url = conn.request.call_args.args
        self.assertEqual(method, "GET")
        self.assertEqual(unquote(urlsplit(url).path), "/ZUP/odata/standard.odata/Catalog_Сотрудники")
        self.assertEqual(parse_qs(urlsplit(url).query), {"$top": ["0"], "$format": ["json"],
                         "$select": ["DeletionMark"], "$filter": ["DeletionMark eq true and DeletionMark eq false"]})
        auth = conn.request.call_args.kwargs["headers"]["Authorization"]
        self.assertEqual(base64.b64decode(auth.split(" ")[1]).decode(), "Тест:test-only")
        conn.close.assert_called_once()

    def test_http_requires_explicit_one_time_confirmation(self):
        settings = {**self.settings, "base_url": "http://example.test/ZUP/"}
        self.assertEqual(self.run_cli({"zup": settings})[0], 1)
        with patch("builtins.input", return_value=""):
            self.assertEqual(self.run_cli({"zup": settings}, True)[0], 1)
        self.http.assert_not_called()
        with patch("builtins.input", return_value="ДА"), patch.object(zup.getpass, "getpass", return_value="once"):
            code, report = self.run_cli({"zup": {**settings, "password": ""}}, True)
        self.assertEqual(code, 0)
        self.assertNotIn("once", report)
        self.http.return_value.request.assert_called_once()

    def test_no_retry_redirect_or_raw_service_error(self):
        for status in (301, 302, 307, 401, 403, 404, 500):
            with self.subTest(status=status):
                conn = self.https.return_value
                conn.reset_mock()
                response = conn.getresponse.return_value
                response.status = status
                response.read.return_value = b"private text"
                code, report = self.run_cli({"zup": self.settings})
                self.assertEqual(code, 1)
                self.assertIn(str(status), report)
                self.assertNotIn("private text", report)
                self.assertNotIn("test-only", report)
                conn.request.assert_called_once()
                response.read.assert_not_called()

    def test_only_empty_odata_results_are_successful(self):
        for content in [b"{}", b"html", b"x"*65537, b'{"value":[{"name":"private"}]}']:
            self.https.return_value.getresponse.return_value.read.return_value = content
            code, report = self.run_cli({"zup": self.settings})
            self.assertEqual(code, 1)
            self.assertNotIn("private", report)
