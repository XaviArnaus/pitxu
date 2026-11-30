"""The turn methods of the Client microservice: what it sends to Main and what it does when things go wrong. No network."""
import base64
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

import requests

from pitxu.lib.microservice.client import Client

TOKEN = "pxt_secret-token-value"


class Config:
    def __init__(self, values=None): self.values = {"client.host": "main.local", "client.port": 5000, **(values or {})}
    def get(self, key, default=None): return self.values.get(key, default)


class Response:
    def __init__(self, body, status=200):
        self.content = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.status_code = status


def make_client(config=None, client_id="zero-a", token=TOKEN):
    client = Client.__new__(Client)
    client._xconfig = Config(config)
    client._client_id, client._token = client_id, token
    return client


class Case(unittest.TestCase):

    def call(self, method, response=None, side_effect=None, client=None):
        """ Runs `method(client)` with requests mocked. Returns (result, the mock of requests.post, the mock of requests.get). """
        client = client or make_client()
        with mock.patch("requests.post", return_value=response, side_effect=side_effect) as post, \
                mock.patch("requests.get", return_value=response, side_effect=side_effect) as get:
            return method(client), post, get


class CredentialsTests(Case):

    def test_without_credentials_nothing_is_sent(self):
        for client in (make_client(token=None), make_client(client_id=None), make_client(client_id=None, token=None)):
            for method in (lambda c: c.start_turn(), lambda c: c.send_audio("t", 0, b"x"), lambda c: c.end_turn("t", 0),
                           lambda c: c.answer("t"), lambda c: c.cancel("t")):
                result, post, get = self.call(method, Response({"status": "ok"}), client=client)
                self.assertEqual(result, {"status": "error", "error": "no_credentials"})
                post.assert_not_called()
                get.assert_not_called()

    def test_the_credentials_come_from_the_environment(self):
        with mock.patch.dict(os.environ, {"PITXU_CLIENT_ID": " zero-a ", "PITXU_SERVER_TOKEN": TOKEN}):
            client = Client.__new__(Client)
            client._client_id = (os.getenv("PITXU_CLIENT_ID") or "").strip() or None
            client._token = (os.getenv("PITXU_SERVER_TOKEN") or "").strip() or None
        self.assertTrue(client.has_credentials())
        self.assertEqual(client.client_id, "zero-a")

    def test_the_init_reads_the_environment(self):
        source = read_file(os.path.join(REPO, "pitxu/lib/microservice/client.py"))
        self.assertIn('os.getenv("PITXU_CLIENT_ID")', source)
        self.assertIn('os.getenv("PITXU_SERVER_TOKEN")', source)

    def test_the_token_is_never_logged(self):
        source = read_file(os.path.join(REPO, "pitxu/lib/microservice/client.py"))
        for line in source.splitlines():
            if "_token" in line and ("log" in line.lower() or "print" in line):
                self.fail(line)


class RequestTests(Case):

    def test_start(self):
        result, post, _ = self.call(lambda c: c.start_turn(), Response({"status": "ok", "turn_id": "t_1"}))
        self.assertEqual(result["turn_id"], "t_1")
        args, kwargs = post.call_args
        self.assertEqual(args[0], "http://main.local:5000/turn/start")
        self.assertEqual(kwargs["json"], {"kind": "voice"})
        self.assertEqual(kwargs["headers"], {"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(kwargs["timeout"], 10)

    def test_audio_is_base64(self):
        result, post, _ = self.call(lambda c: c.send_audio("t_1", 3, b"\x01\x02\x03"), Response({"status": "ok", "partial": "ho"}))
        self.assertEqual(result["partial"], "ho")
        args, kwargs = post.call_args
        self.assertEqual(args[0], "http://main.local:5000/turn/t_1/audio")
        self.assertEqual(kwargs["json"]["seq"], 3)
        self.assertEqual(base64.b64decode(kwargs["json"]["data_b64"]), b"\x01\x02\x03")

    def test_end_waits_longer_than_main(self):
        _, post, _ = self.call(lambda c: c.end_turn("t_1", 7), Response({"status": "ok", "transcription": "hi"}))
        args, kwargs = post.call_args
        self.assertEqual(args[0], "http://main.local:5000/turn/t_1/end")
        self.assertEqual(kwargs["json"], {"last_seq": 7})
        self.assertEqual(kwargs["timeout"], 30 + 15)

    def test_answer_is_a_get_and_waits_longer_than_main(self):
        result, post, get = self.call(lambda c: c.answer("t_1"), Response({"status": "ok", "text": "Hi"}))
        self.assertEqual(result["text"], "Hi")
        post.assert_not_called()
        args, kwargs = get.call_args
        self.assertEqual(args[0], "http://main.local:5000/turn/t_1/answer")
        self.assertEqual(kwargs["timeout"], 60 + 15)
        self.assertEqual(kwargs["headers"], {"Authorization": f"Bearer {TOKEN}"})

    def test_cancel_is_quick(self):
        _, post, _ = self.call(lambda c: c.cancel("t_1"), Response({"status": "ok", "cancelled": True}))
        args, kwargs = post.call_args
        self.assertEqual(args[0], "http://main.local:5000/turn/t_1/cancel")
        self.assertLessEqual(kwargs["timeout"], 5)

    def test_the_timeouts_come_from_the_config(self):
        client = make_client({"client.request_timeout_seconds": 3, "client.turn_wait_margin_seconds": 1,
                              "client.transcription_wait_seconds": 8, "client.answer_wait_seconds": 12})
        _, post, _ = self.call(lambda c: c.start_turn(), Response({"status": "ok"}), client=client)
        self.assertEqual(post.call_args[1]["timeout"], 3)
        _, post, _ = self.call(lambda c: c.end_turn("t", 0), Response({"status": "ok"}), client=client)
        self.assertEqual(post.call_args[1]["timeout"], 9)
        _, _, get = self.call(lambda c: c.answer("t"), Response({"status": "ok"}), client=client)
        self.assertEqual(get.call_args[1]["timeout"], 13)
        _, post, _ = self.call(lambda c: c.cancel("t"), Response({"status": "ok"}), client=client)
        self.assertEqual(post.call_args[1]["timeout"], 3)


class AnswersTests(Case):

    def test_what_the_server_says_comes_as_it_is(self):
        busy = {"status": "busy", "reason": "local_speech", "retry_after_seconds": 2}
        for status in (200, 409):
            result, _, _ = self.call(lambda c: c.start_turn(), Response(busy, status))
            self.assertEqual(result, busy)
        error = {"status": "error", "error": "unauthorized"}
        self.assertEqual(self.call(lambda c: c.start_turn(), Response(error, 401))[0], error)
        self.assertEqual(self.call(lambda c: c.end_turn("t", 0), Response({"status": "empty"}))[0], {"status": "empty"})

    def test_nothing_raises_when_the_transport_fails(self):
        cases = ((requests.exceptions.ConnectionError(), "unreachable"), (requests.exceptions.Timeout(), "timeout"),
                 (requests.exceptions.ConnectTimeout(), "timeout"), (requests.exceptions.RequestException(), "unreachable"))
        for exception, expected in cases:
            for method in (lambda c: c.start_turn(), lambda c: c.send_audio("t", 0, b"x"), lambda c: c.end_turn("t", 0),
                           lambda c: c.answer("t"), lambda c: c.cancel("t")):
                result, _, _ = self.call(method, side_effect=exception)
                self.assertEqual(result, {"status": "error", "error": expected})

    def test_an_answer_that_is_not_json_or_has_no_status(self):
        for content in (b"<html>502</html>", b"", b"[1, 2]", b'{"foo": 1}', b"null"):
            result, _, _ = self.call(lambda c: c.start_turn(), Response(content, 502))
            self.assertEqual(result, {"status": "error", "error": "bad_response", "http_status": 502}, content)


class BaseCompatibilityTests(Case):

    def test_the_old_calls_work_as_before_without_headers(self):
        client = make_client(token=None)
        with mock.patch("requests.get", return_value=Response({"status": "ok"})) as get:
            self.assertEqual(client._do_get_request(endpoint="status"), {"status": "ok"})
        self.assertEqual(get.call_args[1], {"headers": None, "timeout": None})
        with mock.patch("requests.post", return_value=Response({"status": "ok"})) as post:
            client._do_post_request(endpoint="ask_chatbot", data={"question": "hi"})
        self.assertEqual(post.call_args[1], {"json": {"question": "hi"}, "headers": None, "timeout": None})

    def test_synthesize_sends_the_token_when_there_is_one(self):
        audio = base64.b64encode(b"\x00\x00" * 4).decode()
        with mock.patch("requests.post", return_value=Response({"status": "ok", "audio_bytes": audio, "sample_rate": 22050})) as post:
            result = make_client().synthesize("hello")
        self.assertEqual(result["sample_rate"], 22050)
        self.assertEqual(post.call_args[1]["headers"], {"Authorization": f"Bearer {TOKEN}"})
        with mock.patch("requests.post", return_value=Response({"status": "ok", "audio_bytes": audio})) as post:
            make_client(token=None).synthesize("hello")
        self.assertIsNone(post.call_args[1]["headers"])


if __name__ == "__main__":
    unittest.main()
