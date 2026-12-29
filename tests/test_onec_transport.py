"""Network boundary for the office UT reader. No live requests."""
import http.client
import io
import os
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch, Mock

from app.onec import OneC
from app.onec_operations import _error


UT = {"base_url": "http://192.168.10.20/UT/", "user": "test", "password": "do-not-log"}


class OfficeUTTransport(unittest.TestCase):
    def test_office_metadata_and_document_pages_do_not_use_system_proxy(self):
        routes = []
        def capture(handler, request):
            routes.append((request.get_method(), request.host, request.has_proxy()))
            response=urllib.response.addinfourl(io.BytesIO(b'{"value":[]}'),{},request.full_url,200)
            response.msg="OK"
            return response
        with patch.dict(os.environ, {"http_proxy":"http://127.0.0.1:10809","no_proxy":""},clear=True), \
                patch.object(urllib.request.HTTPHandler,"http_open",capture), \
                patch("urllib.request.urlopen",side_effect=AssertionError("system opener")):
            client=OneC(UT)
            client.metadata()
            self.assertEqual(client._odata("Document_Test",{"$format":"json"}),[])
        self.assertEqual(routes,[("GET","192.168.10.20",False)]*2)

    def test_other_sources_and_explicit_transport_keep_existing_route(self):
        with patch("urllib.request.urlopen",side_effect=lambda *a,**kw:io.BytesIO(b"ok")) as normal:
            for url in ("https://example.test/UT","http://192.168.10.20.example/UT","http://192.168.10.20/Other"):
                self.assertEqual(OneC({"base_url":url}).metadata(),b"ok")
            office=Mock()
            office.open.return_value=io.BytesIO(b"custom")
            self.assertEqual(OneC(UT,opener=office).metadata(),b"custom")
        self.assertEqual(normal.call_count,3)
        office.open.assert_called_once()

    def test_connection_reset_retries_once_but_does_not_change_the_route(self):
        client=OneC(UT)
        reset=urllib.error.URLError(ConnectionResetError(10054,"private"))
        with patch.object(client.opener,"open",side_effect=[reset,io.BytesIO(b"good")]) as request, \
                patch("urllib.request.urlopen",side_effect=AssertionError("proxy fallback")):
            self.assertEqual(client.metadata(),b"good")
            self.assertEqual(request.call_count,2)
        with patch.object(client.opener,"open",side_effect=reset) as request:
            with self.assertRaises(urllib.error.URLError):
                client.metadata()
            self.assertEqual(request.call_count,2)

    def test_interrupted_page_is_replaced_and_timeouts_are_not_doubled(self):
        client=OneC(UT)
        partial=io.BytesIO()
        partial.read=Mock(side_effect=http.client.IncompleteRead(b"truncated"))
        with patch.object(client.opener,"open",side_effect=[partial,io.BytesIO(b"complete")]) as request, \
                patch("app.onec.time.sleep"):
            self.assertEqual(client.metadata(),b"complete")
            self.assertTrue(partial.closed)
            self.assertEqual(request.call_count,2)
        with patch.object(client.opener,"open",side_effect=TimeoutError()) as request:
            with self.assertRaises(TimeoutError):
                client.metadata()
            request.assert_called_once()

    def test_office_credentials_stay_at_the_configured_destination(self):
        client=OneC(UT)
        with patch.object(client.opener,"open") as request:
            for url in ("http://other.example/UT/", "http://192.168.10.20/UT2/"):
                with self.assertRaises(ValueError):
                    client._read(url)
            request.assert_not_called()

    def test_bad_credentials_or_redirect_are_not_retried_or_forwarded(self):
        client=OneC(UT)
        for code in (301,302,307,401,403):
            with self.subTest(code=code):
                failure=urllib.error.HTTPError("http://private",code,"confidential",{},io.BytesIO())
                self.addCleanup(failure.close)
                with patch.object(client.opener,"open",side_effect=failure) as request:
                    with self.assertRaises(urllib.error.HTTPError):
                        client.metadata()
                    request.assert_called_once()
                    self.assertEqual(_error(failure),"HTTPError HTTP "+str(code))
        for handler in client.opener.handlers:
            if isinstance(handler,urllib.request.HTTPRedirectHandler):
                self.assertIsNone(handler.redirect_request(urllib.request.Request(UT["base_url"]),None,302,
                                                            "Found",{},"http://other.test/"))

    def test_network_diagnostic_has_reason_and_numeric_code_without_private_text(self):
        failure=ConnectionRefusedError(10061,"private http://test:do-not-log@office.example/")
        failure.winerror=10061
        message=_error(urllib.error.URLError(failure))
        self.assertIn("10061",message)
        self.assertIn("отклон",message)
        self.assertNotIn("do-not-log",message)
        self.assertNotIn("office.example",message)
        self.assertIn("время",_error(urllib.error.URLError(TimeoutError("secret"))).lower())
        self.assertEqual(_error(urllib.error.URLError("private")),"URLError")
