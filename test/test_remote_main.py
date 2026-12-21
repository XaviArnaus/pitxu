"""Main and the turns of the clients: what Main says it is busy with, what it does at the start and the end of a turn,
how it asks the shared chatbot, and where the transcriptions go (docs/client_turns.md)."""
import asyncio
import os
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

from pitxu.lib.core.turn_lock import BusyReason, Turn
from pitxu.lib.tooling.remote_tools import RemoteToolBroker

TOOL, RESULT = "user_intends_to_end_conversation", "ok"


class Obj:
    def __init__(self, **kwargs): self.__dict__.update(kwargs)


class Interaction:
    def __init__(self, calls, **flags):
        self.calls, self.flags = calls, flags

    def _flag(self, name): return self.flags.get(name, False)
    def is_announcement_busy(self): return self._flag("announcement")
    def is_speaker_busy(self): return self._flag("speaker")
    def is_chatbot_busy(self): return self._flag("chatbot")
    def is_vad_detected(self): return self._flag("vad")
    def is_transcriber_busy(self): return self._flag("transcriber")
    def set_chatbot_busy(self): self.calls.append("chatbot busy")
    def unset_chatbot_busy(self): self.calls.append("chatbot free")
    def add_new_status_line(self, text, color=None, wake_screen=None): self.calls.append(("status", text))
    def set_status_lines_wake_screen(self, wake_screen): self.calls.append(("status wakes screen", wake_screen))


class StateMachine:
    def __init__(self, state="IDLE"): self.state = state
    def is_expected_current_state(self, expected): return self.state == expected


class Lock:
    def __init__(self): self._lock = threading_lock()


def threading_lock():
    import threading
    return threading.Lock()


from pitxu.lib.tooling.language_request import LanguageChangeRequest  # noqa: E402
from pitxu.lib.tooling.pending_requests import PendingRequests  # noqa: E402


def app(**flags):
    methods = ["_local_busy_reasons", "begin_remote_turn", "end_remote_turn", "partial_transcription", "ask_chatbot",
               "_remote_turn_active", "_every_second_extras", "_end_conversation_session", "_device_context", "_device_label", "_device_told",
               "_language_change_requested", "_schedule_language_restart", "_check_language_restart"]
    import time
    holder = methods_of(MAIN_FILES, methods, {
        "time": time, "LanguageChangeRequest": LanguageChangeRequest, "PendingRequests": PendingRequests,
        "BusyReason": BusyReason,
        "SystemConversationFlow": Obj(END_OF_CONVERSATION_TOOL_NAME=TOOL, END_OF_CONVERSATION_RESULT=RESULT)})()
    holder.calls = []
    holder._supported_languages = ["ca", "es", "en", "de"]
    holder._language_restart, holder._language_restart_started = None, False
    holder._xparams = Obj(get=lambda key, default=None: "en" if key == "language" else default)
    holder._xlog, holder._log_debug = Log(), lambda message: None
    holder._xconfig = cfg(tempfile.mkdtemp(), **{"memory.summarize_at_end_conversation": False})
    holder._interaction = Interaction(holder.calls, **flags)
    holder._is_pitxu_active = True
    holder._reminders_announcing = threading_lock()
    holder._stt_state_machine = StateMachine()
    holder._remote_turns = None
    holder._remote_turn_client = None
    holder._tokens_counter = 0
    holder._chatbot_tool_roles = {}
    holder._dictate = Obj(ongoing_transcription="what ti")
    holder._end_listening_phase = lambda reason, mute=True, clear_bar=False: holder.calls.append(("end listening", reason, mute, clear_bar))
    holder._go_idle_now = lambda reason: holder.calls.append(("idle", reason))
    return holder


TURN = Turn(turn_id="t_1", client_id="zero-1", started_at=0, last_seen_at=0)


class BusyReasonsTests(unittest.TestCase):

    def test_a_quiet_main_is_not_busy(self):
        self.assertEqual(app()._local_busy_reasons(), set())

    def test_every_flag_gives_its_reason(self):
        cases = {"announcement": BusyReason.ANNOUNCING, "speaker": BusyReason.SPEAKING, "chatbot": BusyReason.CHATBOT_BUSY,
                 "vad": BusyReason.LOCAL_SPEECH, "transcriber": BusyReason.LOCAL_SPEECH}
        for flag, reason in cases.items():
            self.assertEqual(app(**{flag: True})._local_busy_reasons(), {reason}, flag)

    def test_an_announcement_that_is_being_prepared_counts_too(self):
        holder = app()
        holder._reminders_announcing.acquire()
        self.assertEqual(holder._local_busy_reasons(), {BusyReason.ANNOUNCING})

    def test_a_speech_context_that_is_not_over_is_local_speech_even_if_the_flags_are_down(self):
        holder = app()
        for state in ("ONGOING_PROCESS_CHUNK", "REQUESTED_TRANSCRIPTION", "START_CONTEXT", "DONE"):
            holder._stt_state_machine = StateMachine(state)
            self.assertEqual(holder._local_busy_reasons(), {BusyReason.LOCAL_SPEECH}, state)

    def test_closing_is_a_reason(self):
        holder = app()
        holder._is_pitxu_active = False
        self.assertEqual(holder._local_busy_reasons(), {BusyReason.CLOSING})

    def test_without_a_speech_state_machine_there_is_nothing_to_wait_for(self):
        holder = app()
        holder._stt_state_machine = None
        self.assertEqual(holder._local_busy_reasons(), set())

    def test_several_reasons_together(self):
        self.assertEqual(app(speaker=True, chatbot=True)._local_busy_reasons(), {BusyReason.SPEAKING, BusyReason.CHATBOT_BUSY})


class TurnStartAndEndTests(unittest.TestCase):

    def test_the_start_silences_main_and_does_not_wake_it_up(self):
        holder = app()
        holder.begin_remote_turn(TURN)
        # From here on the status lines of the turn (the tools too) are kept but do not wake the screen up.
        self.assertEqual(holder.calls, [("end listening", "remote turn", True, True), ("status wakes screen", False),
                                        ("status", "📡 Remote use via Client")])
        self.assertEqual(holder._remote_turn_client, "zero-1")

    def test_the_end_leaves_main_idle_with_no_hold_time(self):
        holder = app()
        holder._remote_turn_client = "zero-1"
        holder.end_remote_turn(TURN, "answered")
        # The finish line does not wake it either; after it everything is as it was.
        self.assertEqual(holder.calls, [("status", "📡 Remote turn finished (answered)"), ("idle", "Remote turn ended"),
                                        ("status wakes screen", True)])
        self.assertIsNone(holder._remote_turn_client)

    def test_the_status_lines_wake_the_screen_again_even_if_going_idle_fails(self):
        holder = app()
        def fails(reason): raise RuntimeError("boom")
        holder._go_idle_now = fails
        with self.assertRaises(RuntimeError):
            holder.end_remote_turn(TURN, "answered")
        self.assertEqual(holder.calls[-1], ("status wakes screen", True))

    def test_when_main_is_closing_it_does_not_go_idle(self):
        holder = app()
        holder._is_pitxu_active = False
        holder.end_remote_turn(TURN, "cancelled")
        self.assertNotIn(("idle", "Remote turn ended"), holder.calls)

    def test_the_partial_is_what_the_stream_has(self):
        self.assertEqual(app().partial_transcription(), "what ti")
        holder = app()
        holder._dictate = Obj()
        self.assertEqual(holder.partial_transcription(), "")

    def test_the_turn_is_active_only_with_the_controller_and_a_turn(self):
        holder = app()
        self.assertFalse(holder._remote_turn_active())
        holder._remote_turns = Obj(has_turn=lambda: True)
        self.assertTrue(holder._remote_turn_active())
        holder._remote_turns = Obj(has_turn=lambda: False)
        self.assertFalse(holder._remote_turn_active())


class Response:
    def __init__(self, text="It is ten.", emotion="calm", calls=None, last=None, tokens=7, history=None):
        self.text, self.emotion = text, emotion
        self.metadata = Obj(total_token_count=tokens)
        pairs = calls or []
        nothing = Obj(matches=lambda n, r: False, function_name=None)
        # `last` stands for the call that wins; `history` is a real one, for the cases that depend on how the calls rank.
        self.function_call_history = history or Obj(
            to_dict=lambda: pairs, get_last=lambda: last or nothing, get_winner=lambda roles=None: last or nothing)


class AskTests(unittest.IsolatedAsyncioTestCase):

    def holder_with(self, response=None, error=None):
        holder = app()

        async def ask_async(question):
            holder.calls.append(("ask", question))
            if error:
                raise error
            return response
        holder._chatbot = Obj(ask_async=ask_async)
        holder.on_remember_conversation_requested = lambda: holder.calls.append("remember")
        holder._end_conversation_session = lambda: holder.calls.append("end session")
        return holder

    async def test_it_asks_the_shared_chatbot_and_has_no_local_effects(self):
        holder = self.holder_with(Response(calls=[{"function_call": {"name": "show_time"}}]))
        result = await holder.ask_chatbot("what time is it", "zero-1")
        # The language of Main goes in every answer: the Client follows it.
        self.assertEqual(result, {"text": "It is ten.", "emotion": "calm", "end_of_conversation": False, "language": "en",
                                  "function_calls": [{"function_call": {"name": "show_time"}}]})
        self.assertEqual(holder.calls, ["chatbot busy", ("ask", "what time is it"), "chatbot free"])
        self.assertEqual(holder._tokens_counter, 7)

    async def test_the_chatbot_is_not_left_busy_if_it_fails(self):
        holder = self.holder_with(error=RuntimeError("quota"))
        with self.assertRaises(RuntimeError):
            await holder.ask_chatbot("hi", "zero-1")
        self.assertEqual(holder.calls[-1], "chatbot free")

    async def test_the_end_of_the_conversation_closes_the_shared_session(self):
        last = Obj(matches=lambda name, result: (name, result) == (TOOL, RESULT), function_name=TOOL)
        holder = self.holder_with(Response(last=last))
        result = await holder.ask_chatbot("goodbye", "zero-1")
        self.assertTrue(result["end_of_conversation"])
        self.assertIn("end session", holder.calls)

    async def test_remember_this_conversation_is_done_in_main(self):
        last = Obj(matches=lambda name, result: False, function_name="remember_this_conversation")
        holder = self.holder_with(Response(last=last))
        await holder.ask_chatbot("remember this", "zero-1")
        self.assertIn("remember", holder.calls)

    @staticmethod
    def _history(*names):
        from pitxu.lib.objects.function_call import FunctionCall, FunctionCallHistory, FunctionCallPair, FunctionResponse
        return FunctionCallHistory([
            FunctionCallPair(FunctionCall(name=name, arguments={}), FunctionResponse(name=name, response={"result": RESULT if name == TOOL else True}))
            for name in names])

    def _holder_with_roles(self, *names):
        from pitxu.lib.tooling.tool_roles import ToolRole
        holder = self.holder_with(Response(history=self._history(*names)))
        holder._chatbot_tool_roles = {TOOL: ToolRole.CRITICAL, "remember_this_conversation": ToolRole.PRIORITY,
                                      "create_memory_entry": ToolRole.BACKGROUND}
        return holder

    async def test_the_end_of_the_conversation_wins_even_if_a_memory_write_comes_after(self):
        holder = self._holder_with_roles(TOOL, "create_memory_entry")
        await holder.ask_chatbot("goodbye", "zero-1")
        self.assertIn("end session", holder.calls)

    async def test_the_end_of_the_conversation_makes_remembering_it_unnecessary_in_any_order(self):
        for names in [("remember_this_conversation", TOOL), (TOOL, "remember_this_conversation")]:
            holder = self._holder_with_roles(*names)
            await holder.ask_chatbot("remember this and goodbye", "zero-1")
            self.assertIn("end session", holder.calls, names)
            self.assertNotIn("remember", holder.calls, names)

    async def test_remember_wins_over_a_normal_tool_called_after_it(self):
        holder = self._holder_with_roles("remember_this_conversation", "get_weather_forecast_for_today")
        await holder.ask_chatbot("remember this", "zero-1")
        self.assertIn("remember", holder.calls)
        self.assertNotIn("end session", holder.calls)

    async def test_without_history_there_are_no_function_calls(self):
        response = Response()
        response.function_call_history = None
        result = await self.holder_with(response).ask_chatbot("hi", "zero-1")
        self.assertEqual((result["function_calls"], result["end_of_conversation"]), ([], False))


class DeviceContextTests(unittest.IsolatedAsyncioTestCase):
    """ The model is told which device the user speaks through, once, and again when it changes. """

    def holder(self, with_turns=True, **config):
        holder = AskTests().holder_with(Response())
        holder.names = {}
        holder._remote_turns = Obj(has_turn=lambda: False, name_of=lambda client_id: holder.names.get(client_id)) if with_turns else None
        for key, value in config.items():
            holder._xconfig.set(key.replace("__", "."), value) if hasattr(holder._xconfig, "set") else None
        return holder

    def asked(self, holder):
        return [call[1] for call in holder.calls if isinstance(call, tuple) and call[0] == "ask"]

    async def test_the_first_question_of_a_client_tells_the_device_and_the_next_does_not(self):
        holder = self.holder()
        await holder.ask_chatbot("hi", "zero-1")
        await holder.ask_chatbot("and the battery?", "zero-1")
        first, second = self.asked(holder)
        self.assertTrue(first.startswith("(System note"))
        self.assertIn('"zero-1"', first)
        self.assertTrue(first.endswith("\nhi"))
        self.assertEqual(second, "and the battery?")

    async def test_the_name_of_the_client_is_used_instead_of_its_id(self):
        holder = self.holder()
        holder.names["zero-1"] = "Peck-eh"
        await holder.ask_chatbot("hi", "zero-1")
        first = self.asked(holder)[0]
        self.assertIn('"Peck-eh"', first)
        self.assertNotIn("zero-1", first)

    async def test_a_name_that_changes_is_told_again(self):
        holder = self.holder()
        await holder.ask_chatbot("hi", "zero-1")
        holder.names["zero-1"] = "Peck-eh"
        await holder.ask_chatbot("hi again", "zero-1")
        await holder.ask_chatbot("and again", "zero-1")
        _, second, third = self.asked(holder)
        self.assertIn('"Peck-eh"', second)
        self.assertEqual(third, "and again")

    async def test_another_client_is_told_again(self):
        holder = self.holder()
        await holder.ask_chatbot("hi", "zero-1")
        await holder.ask_chatbot("hi", "zero-2")
        self.assertIn('"zero-2"', self.asked(holder)[1])

    def test_main_is_told_when_it_speaks_after_a_client(self):
        holder = self.holder()
        holder._told_device = "zero-1"
        context = holder._device_context(None)
        self.assertIn("main device", context)
        holder._device_told(None, context)
        self.assertEqual(holder._device_context(None), "")

    def test_without_the_turns_of_clients_nothing_is_added(self):
        holder = self.holder(with_turns=False)
        self.assertEqual((holder._device_context(None), holder._device_context("zero-1")), ("", ""))

    def test_it_can_be_switched_off(self):
        holder = self.holder()
        holder._xconfig = Obj(get=lambda key, default=None: False if key == "remote.device_context" else default)
        self.assertEqual(holder._device_context("zero-1"), "")

    async def test_a_question_that_failed_does_not_count_as_told(self):
        holder = self.holder()
        good = holder._chatbot.ask_async

        async def failing(question):
            raise RuntimeError("quota")
        holder._chatbot.ask_async = failing
        with self.assertRaises(RuntimeError):
            await holder.ask_chatbot("hi", "zero-1")
        holder._chatbot.ask_async = good
        await holder.ask_chatbot("hi again", "zero-1")
        self.assertTrue(self.asked(holder)[-1].startswith("(System note"))

    def test_a_new_session_tells_the_device_again(self):
        source = read_file(os.path.join(REPO, "pitxu/main.py"))
        part = source[source.index("def _end_conversation_session"):]
        self.assertLess(part.index("self._chatbot.reset_session()"), part.index("self._told_device = None"))
        self.assertLess(part.index("self._told_device = None"), part.index("def on_remember_conversation_requested"))


class TickTests(unittest.TestCase):

    def test_the_second_tick_lets_the_turns_expire(self):
        holder = app()
        ticks = []
        holder._remote_turns = Obj(tick=lambda: ticks.append(1))
        holder._check_waiting_reminders = lambda: None
        holder._device_monitor = None
        holder._fan_control_iterated_seconds = 1
        holder._fan_control_trigger_every_seconds = 5
        holder._every_second_extras()
        self.assertEqual(ticks, [1])

    def test_without_turns_nothing_is_ticked(self):
        holder = app()
        holder._check_waiting_reminders = lambda: None
        holder._device_monitor = None
        holder._fan_control_iterated_seconds = 1
        holder._fan_control_trigger_every_seconds = 5
        holder._every_second_extras()


class RouterTests(unittest.IsolatedAsyncioTestCase):

    class Stop(Exception):
        pass

    def holder(self, taken):
        holder = methods_of(MAIN_FILES, ["main_execution_on_transcription_finished", "main_execution_on_transcription_empty"],
                            {"LatencyTimeline": Obj(mark=lambda *a, **k: None), "full_stack": lambda: ""})()
        holder.calls = []
        holder._xlog = Log()
        holder._remote_turns = Obj(on_transcription_finished=lambda text: taken, on_transcription_empty=lambda: taken)

        def end_listening(reason, **kwargs):
            holder.calls.append("local flow")
            raise self.Stop()
        holder._end_listening_phase = end_listening
        holder._cancel_early_thinking = lambda: holder.calls.append("local empty") or False
        return holder

    async def test_a_transcription_of_a_remote_turn_never_reaches_the_local_flow(self):
        holder = self.holder(taken=True)
        await holder.main_execution_on_transcription_finished("hello")
        await holder.main_execution_on_transcription_empty()
        self.assertEqual(holder.calls, [])

    async def test_a_local_transcription_goes_on_as_always(self):
        holder = self.holder(taken=False)
        with self.assertRaises(self.Stop):
            await holder.main_execution_on_transcription_finished("hello")
        await holder.main_execution_on_transcription_empty()
        self.assertEqual(holder.calls, ["local flow", "local empty"])

    async def test_without_controller_everything_is_local(self):
        holder = self.holder(taken=True)
        holder._remote_turns = None
        with self.assertRaises(self.Stop):
            await holder.main_execution_on_transcription_finished("hello")


class InitializeTests(unittest.TestCase):

    def holder(self, mode="public", engine="faster_whisper_streaming", enabled=True, timestamps=False, **config):
        TurnLock = __import__("pitxu.lib.core.turn_lock", fromlist=["TurnLock"]).TurnLock
        Controller = __import__("pitxu.lib.core.remote_turns", fromlist=["RemoteTurnController"]).RemoteTurnController
        holder = methods_of(MAIN_FILES, ["_initialize_remote_turns", "_get_tool_broker"], {
            "TurnLock": TurnLock, "RemoteTurnController": Controller, "Xtime": Obj(now_as_milliseconds=lambda: 123),
            "RemoteToolBroker": RemoteToolBroker})()
        holder._xlog = Log()
        holder._xconfig = cfg(tempfile.mkdtemp(), **{"app.execution_mode": mode, "speech-to-text.engine": engine,
                                                     "server.enabled": enabled, **config})
        self.queue = []
        holder._dictate = Obj(get_queue=lambda: Obj(put=self.queue.append))
        holder._capture_handler = Obj(add_timestamps_to_chunks=timestamps)
        holder._audio_parameters = {"resample_target_samplerate": 16000}
        holder._local_busy_reasons = lambda: set()
        holder.begin_remote_turn = lambda turn: None
        holder.end_remote_turn = lambda turn, outcome: None
        holder._remote_turns = None
        return holder

    def test_it_is_available_in_the_public_mode_with_the_streaming_engine(self):
        holder = self.holder()
        holder._initialize_remote_turns()
        self.assertIsNotNone(holder._remote_turns)
        started = holder._remote_turns.start("zero-1")
        self.assertEqual(started["audio"], {"format": "pcm_s16le", "sample_rate": 16000, "channels": 1, "chunk_bytes": 4000})

    def test_the_controller_and_the_tools_share_one_broker_with_the_config(self):
        holder = self.holder(**{"remote.tool_timeout_seconds": 3, "remote.tool_result_max_chars": 50})
        holder._initialize_remote_turns()
        broker = holder._get_tool_broker()
        self.assertIs(holder._get_tool_broker(), broker)
        self.assertIs(holder._remote_turns._broker, broker)
        self.assertEqual((broker._timeout, broker._max_result_chars), (3.0, 50))
        self.assertEqual(holder._remote_turns.start("zero-1", tools=["get_battery_level"])["tools"], ["get_battery_level"])

    def test_the_lease_and_the_chunk_size_come_from_the_config(self):
        holder = self.holder(**{"remote.turn_lease_seconds": 7, "remote.chunk_bytes": 3200})
        holder._initialize_remote_turns()
        started = holder._remote_turns.start("zero-1")
        self.assertEqual((started["lease_seconds"], started["audio"]["chunk_bytes"]), (7, 3200))

    def test_the_chunks_get_a_timestamp_when_the_queue_wants_it(self):
        holder = self.holder(timestamps=True)
        holder._initialize_remote_turns()
        turn_id = holder._remote_turns.start("zero-1")["turn_id"]
        holder._remote_turns.audio(turn_id, 0, b"\x01\x00" * 10)
        self.assertEqual(self.queue[-1], (123, b"\x01\x00" * 10))

    def test_it_is_not_available_in_other_modes_with_another_engine_or_without_the_server(self):
        for kwargs in ({"mode": "local"}, {"mode": "server"}, {"engine": "vosk"}, {"engine": "faster_whisper"}, {"enabled": False}):
            holder = self.holder(**kwargs)
            holder._initialize_remote_turns()
            self.assertIsNone(holder._remote_turns, str(kwargs))


if __name__ == "__main__":
    unittest.main()
