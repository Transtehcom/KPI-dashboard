"""Sellbird gateway checks using only synthetic inputs."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app import sellbird_codex_bridge as relay
from app import sellbird_writer as writer


class OperatorTest(unittest.TestCase):
    def test_only_required_openai_hosts_can_use_the_bridge(self):
        for host in ("auth.openai.com", "api.openai.com", "chatgpt.com"):
            self.assertEqual(relay.destination(("CONNECT "+host+":443 HTTP/1.1\r\n").encode()),host)
        for host in ("chatgpt.com.invalid","localhost","127.0.0.1","example.test","chatgpt.com@outside.test"):
            self.assertIsNone(relay.destination(("CONNECT "+host+":443 HTTP/1.1\r\n").encode()))
        self.assertIsNone(relay.destination(b"CONNECT auth.openai.com:80 HTTP/1.1\r\n"))
        self.assertIsNone(relay.destination(b"GET https://chatgpt.com/ HTTP/1.1\r\n"))

    def test_only_explicit_text_is_part_of_a_request(self):
        for data in ({}, {"brief":""}, {"brief":"x"*3001},{"brief":5}, {"brief":"тест","to":"to@example.test"},
                     {"brief":"Напиши example@example.test"}, {"brief":"Секрет: api_key=example-test-key"}):
            with self.assertRaises(ValueError):
                writer.prompt(data)
        self.assertIn("Короткое письмо",writer.prompt({"brief":"Короткое письмо"}))

    def test_response_must_be_only_draft_fields(self):
        self.assertEqual(writer.parse('{"subject":"Вопрос","body":"Добрый день"}')["subject"],"Вопрос")
        for value in ('hi','[]','{"subject":"a\\nb","body":"test"}','{"subject":"s","body":"","email":"test"}',
                      '{"subject":"s","body":"test","send":true}'):
            with self.assertRaises(ValueError):
                writer.parse(value)

    def test_model_only_returns_preview(self):
        client=SimpleNamespace(run=AsyncMock(return_value=SimpleNamespace(
            text='{"subject":"Поставка","body":"Подскажите, когда удобно обсудить поставку?"}')))
        preview=asyncio.run(writer.make(client,{"brief":"Сроки поставки"}))
        self.assertEqual(set(preview),{"subject","body"})
        self.assertEqual(preview["subject"],"Поставка")
        client.run.assert_awaited_once()

    def test_browser_only_accepts_codex_https_and_local_callback(self):
        from app.sellbird_operator import valid_browser_login
        from urllib.parse import urlencode

        def auth(callback):
            return "https://auth.openai.com/oauth/authorize?" + urlencode({"redirect_uri": callback})

        for hostname in ("localhost", "127.0.0.1"):
            self.assertTrue(valid_browser_login(auth("http://" + hostname + ":1455/auth/callback")))
        for callback in ("https://example.test/", "http://127.0.0.1:8081/auth/callback",
                         "http://localhost:1455/unrelated", "http://localhost:1455@outside.test/auth/callback"):
            self.assertFalse(valid_browser_login(auth(callback)))
        valid = auth("http://127.0.0.1:1455/auth/callback")
        for bad in (None, " ", valid.replace("https:", "http:"),
                    valid.replace("auth.openai.com", "auth.openai.com.example.test"),
                    valid + "&redirect_uri=http://outside.test", valid + "\n"):
            self.assertFalse(valid_browser_login(bad))
