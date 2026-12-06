"""The endpoints of the turns (/turn/*): the token, the answers and the whole flow, without a web server."""
import asyncio
import base64
import os
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

from pitxu.lib.core.client_registry import ClientRegistry
from pitxu.lib.core.remote_turns import RemoteTurnController
from pitxu.lib.core.turn_lock import BusyReason, TurnLock
from pitxu.lib.microservice.turn_endpoints import STATUS_BY_ERROR, TurnEndpoints
from pitxu.lib.speech_to_text.state_machine import SttMarker
from pitxu.lib.tooling.remote_tools import RemoteToolBroker, ToolAnswer, route_tool

AUDIO = base64.b64encode(b"\x01\x00" * 100).decode()


class Queue:
    def __init__(self): self.items = []
    def put(self, item): self.items.append(item)


class Host:
    def __init__(self): self.calls, self.fail_chatbot = [], False
    def begin_remote_turn(self, turn): self.calls.append(("begin", turn.client_id))
    def end_remote_turn(self, turn, outcome): self.calls.append(("end", outcome))
    def partial_transcription(self): return "wha"

    async def ask_chatbot(self, text, client_id):
        if self.fail_chatbot:
            raise RuntimeError("quota")
        return {"text": "It is ten.", "emotion": "calm", "function_calls": [], "end_of_conversation": False}


def headers(token): return {"Authorization": f"Bearer {token}"} if token else {}


class Case(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        # The event loop of Main, in its thread: the endpoints are called from this one, like the web server does.
        cls.loop = asyncio.new_event_loop()
        cls.thread = threading.Thread(target=cls.loop.run_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.loop.call_soon_threadsafe(cls.loop.stop)
        cls.thread.join(timeout=2)

    def setUp(self):
        self.registry = ClientRegistry(os.path.join(tempfile.mkdtemp(), "clients.yaml"))
        self.token_a = self.registry.generate_token("zero-a")
        self.token_b = self.registry.generate_token("zero-b")
        self.reasons, self.queue, self.host = set(), Queue(), Host()
        self.controller = RemoteTurnController(
            TurnLock(lease_seconds=20, local_busy_reasons=lambda: self.reasons), self.queue, self.host,
            transcription_timeout=3, answer_timeout=3)
        self.endpoints = TurnEndpoints(
            self.controller, self.registry,
            run_in_loop=lambda coroutine, timeout: asyncio.run_coroutine_threadsafe(coroutine, self.loop).result(timeout),
            wait_margin_seconds=2)

    def start(self, token=None) -> str:
        status, body = self.endpoints.start(headers(token or self.token_a), {"kind": "voice"})
        self.assertEqual(status, 200, body)
        return body["turn_id"]

    def send_audio(self, turn_id, chunks=3, token=None):
        for n in range(chunks):
            status, body = self.endpoints.audio(headers(token or self.token_a), turn_id, {"seq": n, "data_b64": AUDIO})
            self.assertEqual(status, 200, body)
        return chunks - 1

    def deliver(self, text="what time is it", delay=0.1):
        def go():
            time.sleep(delay)
            self.loop.call_soon_threadsafe(self.controller.on_transcription_finished, text)
        threading.Thread(target=go, daemon=True).start()


class TokenTests(Case):

    def test_every_endpoint_refuses_a_missing_or_wrong_token_and_does_nothing(self):
        turn_id = self.start()
        queued = len(self.queue.items)
        for token in (None, "pxt_wrong", "x"):
            h = headers(token)
            calls = [self.endpoints.start(h, {}), self.endpoints.audio(h, turn_id, {"seq": 0, "data_b64": AUDIO}),
                     self.endpoints.end(h, turn_id, {"last_seq": 0}), self.endpoints.answer(h, turn_id),
                     self.endpoints.cancel(h, turn_id)]
            for status, body in calls:
                self.assertEqual((status, body), (401, {"status": "error", "error": "unauthorized"}))
        self.assertEqual(len(self.queue.items), queued)
        self.assertEqual(self.controller.snapshot()["owner"], "REMOTE")

    def test_a_header_that_is_not_bearer_is_refused(self):
        self.assertEqual(self.endpoints.start({"Authorization": self.token_a}, {})[0], 401)
        self.assertEqual(self.endpoints.start({"Authorization": f"Basic {self.token_a}"}, {})[0], 401)

    def test_without_registered_clients_nobody_gets_in(self):
        empty = ClientRegistry(os.path.join(tempfile.mkdtemp(), "none.yaml"))
        endpoints = TurnEndpoints(self.controller, empty, run_in_loop=None)
        self.assertEqual(endpoints.start(headers(self.token_a), {})[0], 401)

    def test_a_revoked_client_loses_access_at_once(self):
        self.registry.revoke("zero-a")
        self.assertEqual(self.endpoints.start(headers(self.token_a), {})[0], 401)

    def test_the_turn_belongs_to_the_client_that_started_it(self):
        turn_id = self.start(self.token_a)
        for status, body in (
                self.endpoints.audio(headers(self.token_b), turn_id, {"seq": 0, "data_b64": AUDIO}),
                self.endpoints.end(headers(self.token_b), turn_id, {"last_seq": 0}),
                self.endpoints.answer(headers(self.token_b), turn_id)):
            self.assertEqual((status, body["error"]), (404, "unknown_turn"))
        # And it cannot cancel it either, without being told anything about it.
        self.assertEqual(self.endpoints.cancel(headers(self.token_b), turn_id), (200, {"status": "ok", "cancelled": False}))
        self.assertEqual(self.controller.snapshot(), {"owner": "REMOTE", "client_id": "zero-a", "busy_reason": None})


class StartTests(Case):

    def test_a_granted_turn(self):
        status, body = self.endpoints.start(headers(self.token_a), {"kind": "voice"})
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "ok")
        self.assertTrue(body["turn_id"].startswith("t_"))
        self.assertEqual(body["audio"]["sample_rate"], 16000)

    def test_without_a_body_it_is_a_voice_turn(self):
        self.assertEqual(self.endpoints.start(headers(self.token_a), None)[0], 200)

    def test_only_voice_turns_exist(self):
        status, body = self.endpoints.start(headers(self.token_a), {"kind": "text"})
        self.assertEqual((status, body["error"]), (400, "bad_request"))
        self.assertEqual(self.endpoints.start(headers(self.token_a), ["voice"])[0], 400)

    def test_busy_is_a_409_with_the_reason_and_the_hint(self):
        self.reasons.add(BusyReason.LOCAL_SPEECH)
        self.assertEqual(self.endpoints.start(headers(self.token_a), {}),
                         (409, {"status": "busy", "reason": "local_speech", "retry_after_seconds": 2}))

    def test_a_second_client_gets_another_client(self):
        self.start(self.token_a)
        status, body = self.endpoints.start(headers(self.token_b), {})
        self.assertEqual((status, body["reason"]), (409, "another_client"))

    def test_without_the_controller_the_turns_are_not_available(self):
        endpoints = TurnEndpoints(None, self.registry, run_in_loop=None)
        self.assertEqual(endpoints.start(headers(self.token_a), {}), (503, {"status": "error", "error": "turns_unavailable"}))


class AudioTests(Case):

    def test_what_is_not_a_chunk_is_a_400(self):
        turn_id = self.start()
        h = headers(self.token_a)
        for body in (None, [], {}, {"seq": 0}, {"data_b64": AUDIO}, {"seq": "0", "data_b64": AUDIO}, {"seq": -1, "data_b64": AUDIO},
                     {"seq": True, "data_b64": AUDIO}, {"seq": 0, "data_b64": 5}):
            status, answer = self.endpoints.audio(h, turn_id, body)
            self.assertEqual((status, answer["error"]), (400, "bad_request"), str(body))

    def test_audio_that_is_not_base64_is_a_400(self):
        turn_id = self.start()
        status, body = self.endpoints.audio(headers(self.token_a), turn_id, {"seq": 0, "data_b64": "***not base64***"})
        self.assertEqual((status, body["error"]), (400, "bad_request"))
        self.assertEqual(len(self.queue.items), 1)   # only the START

    def test_the_chunk_goes_to_the_queue_and_the_partial_comes_back(self):
        turn_id = self.start()
        status, body = self.endpoints.audio(headers(self.token_a), turn_id, {"seq": 0, "data_b64": AUDIO})
        self.assertEqual((status, body), (200, {"status": "ok", "partial": "wha"}))
        self.assertEqual(self.queue.items[-1], b"\x01\x00" * 100)

    def test_the_errors_of_the_controller_have_their_status(self):
        turn_id = self.start()
        h = headers(self.token_a)
        self.endpoints.audio(h, turn_id, {"seq": 0, "data_b64": AUDIO})
        status, body = self.endpoints.audio(h, turn_id, {"seq": 5, "data_b64": AUDIO})
        self.assertEqual((status, body["error"]), (409, "turn_gap"))
        status, body = self.endpoints.audio(h, turn_id, {"seq": 0, "data_b64": base64.b64encode(b"\x01").decode()})
        self.assertEqual(status, 404)   # the gap ended the turn

    def test_audio_of_a_turn_that_does_not_exist(self):
        self.assertEqual(self.endpoints.audio(headers(self.token_a), "t_none", {"seq": 0, "data_b64": AUDIO})[0], 404)


class FlowTests(Case):

    def test_the_whole_turn_and_the_pipeline_is_free_after_it(self):
        turn_id = self.start()
        last = self.send_audio(turn_id)
        self.deliver("what time is it")
        status, body = self.endpoints.end(headers(self.token_a), turn_id, {"last_seq": last})
        self.assertEqual((status, body), (200, {"status": "ok", "transcription": "what time is it"}))
        status, body = self.endpoints.answer(headers(self.token_a), turn_id)
        self.assertEqual((status, body["text"], body["emotion"], body["end_of_conversation"]), (200, "It is ten.", "calm", False))
        self.assertEqual(self.controller.snapshot()["owner"], "NONE")
        self.assertEqual(self.queue.items[0], SttMarker.START)
        self.assertIsNone(self.queue.items[-1])
        # Another client can have it now.
        self.assertEqual(self.endpoints.start(headers(self.token_b), {})[0], 200)

    def test_the_end_needs_last_seq(self):
        turn_id = self.start()
        self.send_audio(turn_id)
        for body in (None, {}, {"last_seq": "2"}, {"last_seq": True}):
            status, answer = self.endpoints.end(headers(self.token_a), turn_id, body)
            self.assertEqual((status, answer["error"]), (400, "bad_request"), str(body))

    def test_a_client_that_says_it_sent_more_than_arrived(self):
        turn_id = self.start()
        self.send_audio(turn_id, chunks=2)
        status, body = self.endpoints.end(headers(self.token_a), turn_id, {"last_seq": 4})
        self.assertEqual((status, body["error"]), (409, "missing_chunks"))

    def test_an_empty_transcription_is_a_200_empty_and_frees_the_pipeline(self):
        turn_id = self.start()
        last = self.send_audio(turn_id)
        threading.Timer(0.1, lambda: self.loop.call_soon_threadsafe(self.controller.on_transcription_empty)).start()
        self.assertEqual(self.endpoints.end(headers(self.token_a), turn_id, {"last_seq": last}), (200, {"status": "empty"}))
        self.assertEqual(self.controller.snapshot()["owner"], "NONE")

    def test_the_answer_before_the_transcription_is_a_409(self):
        turn_id = self.start()
        status, body = self.endpoints.answer(headers(self.token_a), turn_id)
        self.assertEqual((status, body["error"]), (409, "wrong_phase"))

    def test_a_chatbot_that_fails_is_a_502(self):
        turn_id = self.start()
        last = self.send_audio(turn_id)
        self.deliver()
        self.endpoints.end(headers(self.token_a), turn_id, {"last_seq": last})
        self.host.fail_chatbot = True
        status, body = self.endpoints.answer(headers(self.token_a), turn_id)
        self.assertEqual((status, body["error"]), (502, "chatbot_error"))
        self.assertEqual(self.controller.snapshot()["owner"], "NONE")

    def test_a_loop_that_does_not_answer_is_a_500_and_not_a_hang(self):
        def broken(coroutine, timeout): raise TimeoutError()
        endpoints = TurnEndpoints(self.controller, self.registry, run_in_loop=broken)
        turn_id = self.start()
        last = self.send_audio(turn_id)
        status, body = endpoints.end(headers(self.token_a), turn_id, {"last_seq": last})
        self.assertEqual((status, body["error"]), (500, "internal_error"))

    def test_cancel_frees_the_pipeline_and_can_be_repeated(self):
        turn_id = self.start()
        self.assertEqual(self.endpoints.cancel(headers(self.token_a), turn_id), (200, {"status": "ok", "cancelled": True}))
        self.assertEqual(self.endpoints.cancel(headers(self.token_a), turn_id), (200, {"status": "ok", "cancelled": False}))
        self.assertEqual(self.controller.snapshot()["owner"], "NONE")


class DisplayNameEndpointTests(Case):

    def test_the_name_of_the_device_reaches_the_controller(self):
        status, _ = self.endpoints.start(headers(self.token_a), {"kind": "voice", "name": "Peck-eh"})
        self.assertEqual(status, 200)
        self.assertEqual(self.controller.name_of("zero-a"), "Peck-eh")

    def test_without_a_name_there_is_none(self):
        self.endpoints.start(headers(self.token_a), {"kind": "voice"})
        self.assertIsNone(self.controller.name_of("zero-a"))

    def test_a_name_that_is_not_a_text_is_a_400_and_no_turn_starts(self):
        for name in (5, ["a"], {"a": 1}, True):
            status, body = self.endpoints.start(headers(self.token_a), {"kind": "voice", "name": name})
            self.assertEqual((status, body["error"]), (400, "bad_request"), str(name))
        self.assertEqual(self.controller.snapshot()["owner"], "NONE")

    def test_the_name_is_cleaned(self):
        self.endpoints.start(headers(self.token_a), {"kind": "voice", "name": ' "Peck"\n[eh] '})
        self.assertEqual(self.controller.name_of("zero-a"), "Peck eh")


class ToolEndpointsTests(Case):
    """ The tools that the client runs for the chatbot: `tools` in the start, `tool_call` in the answer, POST tool_result. """

    def setUp(self):
        super().setUp()
        self.broker = RemoteToolBroker(timeout_seconds=2)
        self.controller = RemoteTurnController(
            TurnLock(lease_seconds=20, local_busy_reasons=lambda: self.reasons), self.queue, self.host,
            transcription_timeout=3, answer_timeout=3, broker=self.broker)
        self.endpoints = TurnEndpoints(
            self.controller, self.registry,
            run_in_loop=lambda coroutine, timeout: asyncio.run_coroutine_threadsafe(coroutine, self.loop).result(timeout),
            wait_margin_seconds=2)
        self.battery = None

        async def ask_chatbot(text, client_id):
            class Device:
                def get_battery_level(self): return "main"
            self.battery = await route_tool(Device().get_battery_level, self.broker)()
            return {"text": f"Battery: {self.battery}", "emotion": "calm", "function_calls": [], "end_of_conversation": False}
        self.host.ask_chatbot = ask_chatbot

    def start_with_tools(self, tools=("get_battery_level",), token=None):
        status, body = self.endpoints.start(headers(token or self.token_a), {"kind": "voice", "tools": list(tools)})
        self.assertEqual(status, 200, body)
        return body

    def transcribed(self, tools=("get_battery_level",)):
        turn_id = self.start_with_tools(tools)["turn_id"]
        last = self.send_audio(turn_id)
        self.deliver()
        self.assertEqual(self.endpoints.end(headers(self.token_a), turn_id, {"last_seq": last})[0], 200)
        return turn_id

    def test_the_start_confirms_the_tools_that_will_be_asked_for(self):
        body = self.start_with_tools(["get_battery_level", "not valid!"])
        self.assertEqual(body["tools"], ["get_battery_level"])

    def test_tools_that_are_not_a_list_are_a_400(self):
        for tools in ("get_battery_level", {"a": 1}, 5):
            status, body = self.endpoints.start(headers(self.token_a), {"kind": "voice", "tools": tools})
            self.assertEqual((status, body["error"]), (400, "bad_request"), str(tools))
        self.assertEqual(self.controller.snapshot()["owner"], "NONE")

    def test_the_answer_is_a_tool_call_and_the_result_gets_the_answer(self):
        turn_id = self.transcribed()
        status, body = self.endpoints.answer(headers(self.token_a), turn_id)
        self.assertEqual((status, body), (200, {"status": "tool_call", "call_id": "c1", "name": "get_battery_level", "args": {}}))
        status, body = self.endpoints.tool_result(headers(self.token_a), turn_id, {"call_id": "c1", "ok": True, "result": 80})
        self.assertEqual((status, body["status"], body["text"]), (200, "ok", "Battery: 80"))
        self.assertEqual(self.controller.snapshot()["owner"], "NONE")

    def test_a_failed_tool_is_told_to_the_chatbot(self):
        turn_id = self.transcribed()
        self.endpoints.answer(headers(self.token_a), turn_id)
        status, body = self.endpoints.tool_result(headers(self.token_a), turn_id, {"call_id": "c1", "ok": False, "error": "no sensor"})
        self.assertEqual((status, body["status"]), (200, "ok"))
        self.assertEqual(self.battery, ToolAnswer.FAILED)

    def test_the_answer_asked_again_gets_the_same_call(self):
        turn_id = self.transcribed()
        first = self.endpoints.answer(headers(self.token_a), turn_id)
        self.assertEqual(self.endpoints.answer(headers(self.token_a), turn_id), first)

    def test_the_result_needs_a_valid_body(self):
        turn_id = self.transcribed()
        self.endpoints.answer(headers(self.token_a), turn_id)
        h = headers(self.token_a)
        for body in (None, [], {}, {"ok": True}, {"call_id": "c1"}, {"call_id": 1, "ok": True}, {"call_id": "c1", "ok": "yes"},
                     {"call_id": "c1", "ok": False, "error": 5}):
            status, answer = self.endpoints.tool_result(h, turn_id, body)
            self.assertEqual((status, answer["error"]), (400, "bad_request"), str(body))
        self.assertEqual(self.controller.snapshot()["owner"], "REMOTE")     # the turn waits for a valid one

    def test_the_result_is_refused_without_token_and_for_the_turn_of_another_client(self):
        turn_id = self.transcribed()
        self.endpoints.answer(headers(self.token_a), turn_id)
        body = {"call_id": "c1", "ok": True, "result": 1}
        for token in (None, "pxt_wrong"):
            self.assertEqual(self.endpoints.tool_result(headers(token), turn_id, body),
                             (401, {"status": "error", "error": "unauthorized"}))
        status, answer = self.endpoints.tool_result(headers(self.token_b), turn_id, body)
        self.assertEqual((status, answer["error"]), (404, "unknown_turn"))
        self.assertIsNone(self.battery)                                     # nothing arrived to the chatbot

    def test_the_result_before_the_answer_is_a_409(self):
        turn_id = self.start_with_tools()["turn_id"]
        status, body = self.endpoints.tool_result(headers(self.token_a), turn_id, {"call_id": "c1", "ok": True, "result": 1})
        self.assertEqual((status, body["error"]), (409, "wrong_phase"))

    def test_the_result_of_a_turn_that_does_not_exist_is_a_404(self):
        status, body = self.endpoints.tool_result(headers(self.token_a), "t_none", {"call_id": "c1", "ok": True, "result": 1})
        self.assertEqual((status, body["error"]), (404, "unknown_turn"))

    def test_a_result_that_arrives_again_gets_the_same_answer(self):
        turn_id = self.transcribed()
        self.endpoints.answer(headers(self.token_a), turn_id)
        body = {"call_id": "c1", "ok": True, "result": 80}
        first = self.endpoints.tool_result(headers(self.token_a), turn_id, body)
        self.assertEqual(self.endpoints.tool_result(headers(self.token_a), turn_id, body), first)



class MappingTests(unittest.TestCase):

    def test_every_error_of_the_controller_has_a_status(self):
        for error in ("unknown_turn", "wrong_phase", "bad_audio", "turn_gap", "missing_chunks", "cancelled", "start_failed",
                      "chatbot_error", "transcription_timeout", "answer_timeout"):
            self.assertIn(error, STATUS_BY_ERROR, error)

    def test_the_status_of_an_answer(self):
        respond = TurnEndpoints.respond
        self.assertEqual(respond({"status": "ok"})[0], 200)
        self.assertEqual(respond({"status": "empty"})[0], 200)
        self.assertEqual(respond({"status": "busy"})[0], 409)
        self.assertEqual(respond({"status": "error", "error": "answer_timeout"})[0], 504)
        self.assertEqual(respond({"status": "error", "error": "something new"})[0], 500)


class ServerWiringTests(unittest.TestCase):
    """ Flask is not in every machine: the routes are checked in the source. """

    def setUp(self):
        self.source = read_file(os.path.join(REPO, "pitxu/lib/microservice/server.py"))

    def test_the_routes_of_the_turns_exist(self):
        for route in ("'/turn/start', methods=['POST']", "'/turn/<turn_id>/audio', methods=['POST']",
                      "'/turn/<turn_id>/end', methods=['POST']", "'/turn/<turn_id>/answer', methods=['GET']",
                      "'/turn/<turn_id>/cancel', methods=['POST']"):
            self.assertIn(route, self.source)

    def test_the_public_mode_checks_the_token_before_synthesizing(self):
        part = self.source[self.source.index("def synthesize():"):]
        self.assertLess(part.index("client_registry"), part.index("generate_speech_audio_bytes"))
        self.assertIn('config.get("app.execution_mode", "") == "public"', part)

    def test_the_turn_endpoints_exist_only_in_the_public_mode_with_the_controller_and_the_loop(self):
        part = self.source[self.source.index("The endpoints of the turns, with the token"):]
        self.assertLess(part.index('== "public"'), part.index("TurnEndpoints("))
        self.assertIn("if self.remote_turns is not None and self.main_event_loop is not None:", part)

    def test_status_tells_the_turn_without_a_token(self):
        self.assertIn('"turn": current_app.config[\'remote_turns\'].snapshot()', self.source)

    def test_main_gives_the_controller_and_its_loop_to_the_server(self):
        main = read_file(os.path.join(REPO, "pitxu/main.py"))
        self.assertIn('params.set("remote_turns", self._remote_turns)', main)
        self.assertIn('params.set("main_event_loop", asyncio.get_running_loop())', main)


if __name__ == "__main__":
    unittest.main()
