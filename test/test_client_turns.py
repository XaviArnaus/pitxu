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


class FakeTime:
    """ Time that only moves when someone sleeps (or when a request takes `cost` seconds): the retries run in no time. """

    def __init__(self): self.now, self.sleeps = 100.0, []
    def monotonic(self): return self.now
    def sleep(self, seconds): self.sleeps.append(seconds); self.now += seconds

    def patched(self):
        return mock.patch.multiple("time", monotonic=self.monotonic, sleep=self.sleep)


class Case(unittest.TestCase):

    def call(self, method, response=None, side_effect=None, client=None):
        """ Runs `method(client)` with requests mocked. Returns (result, the mock of requests.post, the mock of requests.get). """
        client = client or make_client()
        with mock.patch("requests.Session.post", return_value=response, side_effect=side_effect) as post, \
                mock.patch("requests.Session.get", return_value=response, side_effect=side_effect) as get, \
                FakeTime().patched():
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
        # (connect, read): a network that does not connect fails after 3 s, not after the whole wait.
        self.assertEqual(kwargs["timeout"], (3, 10))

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
        self.assertEqual(kwargs["timeout"], (3, 30 + 15))

    def test_answer_is_a_get_and_waits_longer_than_main(self):
        result, post, get = self.call(lambda c: c.answer("t_1"), Response({"status": "ok", "text": "Hi"}))
        self.assertEqual(result["text"], "Hi")
        post.assert_not_called()
        args, kwargs = get.call_args
        self.assertEqual(args[0], "http://main.local:5000/turn/t_1/answer")
        self.assertEqual(kwargs["timeout"], (3, 60 + 15))
        self.assertEqual(kwargs["headers"], {"Authorization": f"Bearer {TOKEN}"})

    def test_the_start_tells_the_tools_of_the_device_only_if_it_has_any(self):
        _, post, _ = self.call(lambda c: c.start_turn(tools=["get_battery_level"]), Response({"status": "ok"}))
        self.assertEqual(post.call_args[1]["json"], {"kind": "voice", "tools": ["get_battery_level"]})
        _, post, _ = self.call(lambda c: c.start_turn(tools=[]), Response({"status": "ok"}))
        self.assertEqual(post.call_args[1]["json"], {"kind": "voice"})

    def test_the_start_tells_the_name_of_the_device_if_it_has_one(self):
        client = make_client({"client.name": "  Peck-eh "})
        _, post, _ = self.call(lambda c: c.start_turn(), Response({"status": "ok"}), client=client)
        self.assertEqual(post.call_args[1]["json"], {"kind": "voice", "name": "Peck-eh"})
        for value in (None, "", "   ", 5):
            client = make_client({"client.name": value})
            _, post, _ = self.call(lambda c: c.start_turn(), Response({"status": "ok"}), client=client)
            self.assertEqual(post.call_args[1]["json"], {"kind": "voice"}, repr(value))

    def test_the_tool_result_waits_like_the_answer_and_goes_in_a_post(self):
        result, post, _ = self.call(lambda c: c.tool_result("t_1", "c1", True, 80), Response({"status": "ok", "text": "Hi"}))
        self.assertEqual(result["text"], "Hi")
        args, kwargs = post.call_args
        self.assertEqual(args[0], "http://main.local:5000/turn/t_1/tool_result")
        self.assertEqual(kwargs["json"], {"call_id": "c1", "ok": True, "result": 80})
        self.assertEqual(kwargs["timeout"], (3, 60 + 15))

    def test_a_failed_tool_sends_the_error_and_no_result(self):
        _, post, _ = self.call(lambda c: c.tool_result("t_1", "c1", False, None, "failed"), Response({"status": "ok"}))
        self.assertEqual(post.call_args[1]["json"], {"call_id": "c1", "ok": False, "error": "failed"})

    def test_cancel_is_quick(self):
        _, post, _ = self.call(lambda c: c.cancel("t_1"), Response({"status": "ok", "cancelled": True}))
        args, kwargs = post.call_args
        self.assertEqual(args[0], "http://main.local:5000/turn/t_1/cancel")
        self.assertLessEqual(kwargs["timeout"][1], 5)

    def test_the_timeouts_come_from_the_config(self):
        client = make_client({"client.request_timeout_seconds": 3, "client.turn_wait_margin_seconds": 1,
                              "client.transcription_wait_seconds": 8, "client.answer_wait_seconds": 12})
        _, post, _ = self.call(lambda c: c.start_turn(), Response({"status": "ok"}), client=client)
        self.assertEqual(post.call_args[1]["timeout"], (3, 3))
        _, post, _ = self.call(lambda c: c.end_turn("t", 0), Response({"status": "ok"}), client=client)
        self.assertEqual(post.call_args[1]["timeout"], (3, 9))
        _, _, get = self.call(lambda c: c.answer("t"), Response({"status": "ok"}), client=client)
        self.assertEqual(get.call_args[1]["timeout"], (3, 13))
        _, post, _ = self.call(lambda c: c.cancel("t"), Response({"status": "ok"}), client=client)
        self.assertEqual(post.call_args[1]["timeout"], (3, 3))

    def test_the_connect_timeout_comes_from_the_config_and_is_never_longer_than_the_wait(self):
        _, post, _ = self.call(lambda c: c.start_turn(), Response({"status": "ok"}),
                               client=make_client({"client.connect_timeout_seconds": 1}))
        self.assertEqual(post.call_args[1]["timeout"], (1, 10))
        _, post, _ = self.call(lambda c: c.start_turn(), Response({"status": "ok"}),
                               client=make_client({"client.request_timeout_seconds": 2}))
        self.assertEqual(post.call_args[1]["timeout"], (2, 2))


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
                self.assertEqual((result["status"], result["error"]), ("error", expected))
                # What really happened, so `unreachable` is not all that the log can say.
                self.assertTrue(result["detail"].startswith(type(exception).__name__), result)

    def test_an_answer_that_is_not_json_or_has_no_status(self):
        for content in (b"<html>502</html>", b"", b"[1, 2]", b'{"foo": 1}', b"null"):
            result, _, _ = self.call(lambda c: c.start_turn(), Response(content, 502))
            self.assertEqual(result, {"status": "error", "error": "bad_response", "http_status": 502}, content)


class FailingThenOk:
    """ Post/get mock: the transport fails `failures` times (each attempt takes `cost` seconds), then the reply. """

    def __init__(self, fake_time, failures, exception, reply, cost=0):
        self.fake_time, self.failures, self.exception, self.reply, self.cost, self.calls = fake_time, failures, exception, reply, cost, []

    def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        self.fake_time.now += self.cost
        if len(self.calls) <= self.failures:
            raise self.exception
        return Response(self.reply)


class RetryTests(Case):
    """ A call that failed in the transport is sent again with a growing wait, within a budget. Main takes them as repeats. """

    CALLS = (("audio", lambda c: c.send_audio("t_1", 4, b"\x01\x02"), "requests.Session.post"),
             ("end", lambda c: c.end_turn("t_1", 4), "requests.Session.post"),
             ("answer", lambda c: c.answer("t_1"), "requests.Session.get"),
             ("cancel", lambda c: c.cancel("t_1"), "requests.Session.post"))

    def run_call(self, method, patched, failures, exception=None, cost=0, config=None, reply=None):
        fake = FakeTime()
        mocked = FailingThenOk(fake, failures, exception or requests.exceptions.ConnectionError("reset"),
                               reply or {"status": "ok", "partial": "hi"}, cost)
        with mock.patch(patched, side_effect=mocked), fake.patched():
            result = method(make_client(config))
        return result, mocked.calls, fake.sleeps

    def test_every_call_of_a_turn_is_sent_again_after_a_transport_failure(self):
        for name, method, patched in self.CALLS:
            result, calls, sleeps = self.run_call(method, patched, failures=1)
            self.assertEqual(result["status"], "ok", name)
            self.assertEqual(len(calls), 2, name)
            self.assertEqual(calls[0][1].get("json"), calls[1][1].get("json"), name)   # the same request
            self.assertEqual(sleeps, [0.5], name)

    def test_the_wait_grows_and_the_last_one_repeats(self):
        result, calls, sleeps = self.run_call(self.CALLS[0][1], self.CALLS[0][2], failures=3, config={"client.retry_budget_seconds": 30})
        self.assertEqual(result["status"], "ok")
        self.assertEqual(sleeps, [0.5, 1, 2])
        _, _, sleeps = self.run_call(self.CALLS[0][1], self.CALLS[0][2], failures=99, config={"client.retry_budget_seconds": 9})
        self.assertEqual(sleeps, [0.5, 1, 2, 2, 2])

    def test_it_gives_up_when_the_budget_is_over(self):
        result, calls, sleeps = self.run_call(self.CALLS[0][1], self.CALLS[0][2], failures=99,
                                              exception=requests.exceptions.ConnectTimeout("slow"))
        self.assertEqual((result["status"], result["error"]), ("error", "timeout"))
        self.assertIn("ConnectTimeout", result["detail"])
        self.assertEqual(sleeps, [0.5, 1, 2, 2, 2])               # 7.5 s of waiting, and the next 2 would not fit in 8
        self.assertEqual(len(calls), 6)

    def test_the_time_of_the_attempts_counts_in_the_budget(self):
        # Each attempt takes 3 s (a connect timeout): 3, wait 0.5, 3, wait 1, 3 = 9.5 s; no other wait fits in 8.
        _, calls, sleeps = self.run_call(self.CALLS[0][1], self.CALLS[0][2], failures=99, cost=3)
        self.assertEqual((len(calls), sleeps), (3, [0.5, 1]))

    def test_a_call_that_used_the_whole_budget_is_not_repeated(self):
        for name, method, patched in self.CALLS[1:3]:
            _, calls, sleeps = self.run_call(method, patched, failures=99, exception=requests.exceptions.ReadTimeout("slow"), cost=45)
            self.assertEqual((len(calls), sleeps), (1, []), name)

    def test_cancel_does_not_make_the_user_wait_as_much(self):
        _, calls, sleeps = self.run_call(self.CALLS[3][1], self.CALLS[3][2], failures=99)
        self.assertEqual(sleeps, [0.5, 1])       # 3 s at most
        _, _, sleeps = self.run_call(self.CALLS[3][1], self.CALLS[3][2], failures=99, config={"client.retry_budget_seconds": 1})
        self.assertEqual(sleeps, [0.5])

    def test_the_budget_zero_turns_it_off(self):
        for name, method, patched in self.CALLS:
            _, calls, sleeps = self.run_call(method, patched, failures=99, config={"client.retry_budget_seconds": 0})
            self.assertEqual((len(calls), sleeps), (1, []), name)

    def test_what_main_says_is_final_and_is_not_retried(self):
        for body in ({"status": "error", "error": "wrong_phase"}, {"status": "error", "error": "unknown_turn"},
                     {"status": "busy"}, {"status": "empty"}, {"status": "ok", "partial": ""}):
            for name, method, patched in self.CALLS:
                result, calls, sleeps = self.run_call(method, patched, failures=0, reply=body)
                self.assertEqual((result, len(calls), sleeps), (body, 1, []), (name, body))

    def test_a_chunk_has_a_short_timeout_and_the_others_keep_theirs(self):
        with mock.patch("requests.Session.post", return_value=Response({"status": "ok", "partial": ""})) as post:
            make_client().send_audio("t_1", 0, b"x")
            make_client({"client.audio_request_timeout_seconds": 2}).send_audio("t_1", 0, b"x")
            make_client().start_turn()
        self.assertEqual(post.call_args_list[0][1]["timeout"], (3, 4))
        self.assertEqual(post.call_args_list[1][1]["timeout"], (2, 2))
        self.assertEqual(post.call_args_list[2][1]["timeout"], (3, 10))

    def test_start_is_never_retried(self):
        result, calls, sleeps = self.run_call(lambda c: c.start_turn(), "requests.Session.post", failures=99)
        self.assertEqual((result["error"], len(calls), sleeps), ("unreachable", 1, []))

    def test_without_credentials_there_is_nothing_to_retry(self):
        fake = FakeTime()
        with mock.patch("requests.Session.post") as post, fake.patched():
            result = make_client(token=None).send_audio("t_1", 0, b"x")
        self.assertEqual(result, {"status": "error", "error": "no_credentials"})
        post.assert_not_called()
        self.assertEqual(fake.sleeps, [])


class BaseCompatibilityTests(Case):

    def test_the_old_calls_work_as_before_without_headers(self):
        client = make_client(token=None)
        with mock.patch("requests.Session.get", return_value=Response({"status": "ok"})) as get:
            self.assertEqual(client._do_get_request(endpoint="status"), {"status": "ok"})
        self.assertEqual(get.call_args[1], {"headers": None, "timeout": None})
        with mock.patch("requests.Session.post", return_value=Response({"status": "ok"})) as post:
            client._do_post_request(endpoint="ask_chatbot", data={"question": "hi"})
        self.assertEqual(post.call_args[1], {"json": {"question": "hi"}, "headers": None, "timeout": None})

    def test_synthesize_sends_the_token_when_there_is_one(self):
        audio = base64.b64encode(b"\x00\x00" * 4).decode()
        with mock.patch("requests.Session.post", return_value=Response({"status": "ok", "audio_bytes": audio, "sample_rate": 22050})) as post:
            result = make_client().synthesize("hello")
        self.assertEqual(result["sample_rate"], 22050)
        self.assertEqual(post.call_args[1]["headers"], {"Authorization": f"Bearer {TOKEN}"})
        with mock.patch("requests.Session.post", return_value=Response({"status": "ok", "audio_bytes": audio})) as post:
            make_client(token=None).synthesize("hello")
        self.assertIsNone(post.call_args[1]["headers"])


class SynthesizeTests(Case):
    """ The voice has timeouts and retries like the other calls: a dead connection must not wait for the OS to give up. """

    AUDIO = base64.b64encode(b"\x00\x00" * 4).decode()

    def test_it_has_a_connect_and_a_read_timeout(self):
        with mock.patch("requests.Session.post", return_value=Response({"status": "ok", "audio_bytes": self.AUDIO})) as post:
            make_client().synthesize("hello")
            make_client({"client.tts_timeout_seconds": 12}).synthesize("hello")
        self.assertEqual(post.call_args_list[0][1]["timeout"], (3, 30))
        self.assertEqual(post.call_args_list[1][1]["timeout"], (3, 12))

    def test_a_transport_failure_is_retried_and_then_the_voice_arrives(self):
        replies = [requests.exceptions.ConnectTimeout("no"), requests.exceptions.ConnectTimeout("no"),
                   Response({"status": "ok", "audio_bytes": self.AUDIO})]
        fake = FakeTime()
        with mock.patch("requests.Session.post", side_effect=replies) as post, fake.patched():
            result = make_client().synthesize("hello")
        self.assertEqual((post.call_count, fake.sleeps), (3, [0.5, 1]))
        self.assertEqual(len(result["audio_bytes"]), 4)

    def test_without_a_voice_it_raises_after_the_budget_and_never_waits_for_ever(self):
        fake = FakeTime()
        with mock.patch("requests.Session.post", side_effect=requests.exceptions.ConnectTimeout("no")) as post, fake.patched():
            with self.assertRaises(Exception) as caught:
                make_client().synthesize("hello")
        self.assertIn("Error during synthesis: timeout", str(caught.exception))
        self.assertLessEqual(sum(fake.sleeps), 8)
        self.assertGreater(post.call_count, 1)

    def test_what_main_says_is_final(self):
        with mock.patch("requests.Session.post", return_value=Response({"status": "error", "error": "no voice"})) as post:
            with self.assertRaises(Exception):
                make_client().synthesize("hello")
        self.assertEqual(post.call_count, 1)


class ConnectionReuseTests(Case):
    """ The calls share one session while the connection is in use, and a failed or idle one is not trusted. """

    def test_the_calls_in_a_burst_use_the_same_session(self):
        client = make_client()
        first = client._session()
        self.assertIs(client._session(), first)
        self.assertIs(client._session(), first)

    def test_a_connection_that_rested_too_long_is_not_reused(self):
        client = make_client({"client.keepalive_idle_seconds": 20})
        first = client._session()
        client._http_last_used -= 21
        self.assertIsNot(client._session(), first)

    def test_zero_turns_the_reuse_off(self):
        client = make_client({"client.keepalive_idle_seconds": 0})
        first = client._session()
        with mock.patch("time.monotonic", return_value=client._http_last_used + 0.001):
            self.assertIsNot(client._session(), first)

    def test_a_transport_failure_drops_the_session(self):
        client = make_client()
        first = client._session()
        for error in (requests.exceptions.ConnectionError(), requests.exceptions.ConnectTimeout()):
            client._http_session = first
            with mock.patch("requests.Session.post", side_effect=error):
                client.start_turn()
            self.assertIsNot(client._session(), first)

    def test_an_answer_of_the_server_keeps_the_session(self):
        client = make_client()
        first = client._session()
        with mock.patch("requests.Session.post", return_value=Response({"status": "busy", "reason": "local_speech"})):
            client.start_turn()
        self.assertIs(client._session(), first)

    def test_a_transport_error_tells_how_long_it_took(self):
        client = make_client()
        for error, kind in ((requests.exceptions.ConnectTimeout("slow"), "timeout"), (requests.exceptions.ConnectionError("reset"), "unreachable")):
            with mock.patch("requests.Session.post", side_effect=error):
                reply = client.start_turn()
            self.assertEqual(reply["error"], kind)
            self.assertIsInstance(reply["elapsed"], float)


class StatusTimeoutTests(Case):
    """ `/status` never waits for the OS to give up: it has a connect and a read timeout. """

    def test_it_has_the_default_timeouts(self):
        with mock.patch("requests.Session.get", return_value=Response({"status": "ok"})) as get:
            self.assertEqual(make_client().status(), {"status": "ok"})
        self.assertEqual(get.call_args[1]["timeout"], (3.0, 5.0))

    def test_the_timeouts_are_configurable_and_the_connect_never_exceeds_the_read(self):
        with mock.patch("requests.Session.get", return_value=Response({"status": "ok"})) as get:
            make_client({"client.status_timeout_seconds": 2, "client.connect_timeout_seconds": 4}).status()
        self.assertEqual(get.call_args[1]["timeout"], (2.0, 2.0))

    def test_a_connection_that_gets_no_answer_still_raises_for_the_maintenance_to_log(self):
        with mock.patch("requests.Session.get", side_effect=requests.exceptions.ConnectTimeout("slow")):
            with self.assertRaises(requests.exceptions.ConnectTimeout):
                make_client().status()


if __name__ == "__main__":
    unittest.main()
