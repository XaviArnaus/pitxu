"""MainClient as the screen of the turn: what it shows, says and mutes for each step, and how the hold time ends (no hardware)."""
import os
import sys
import types
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

from pitxu.lib.core.client_turn import ClientTurn

FILE = "pitxu/main_client.py"
NAMES = ["turn_starting", "turn_connection_lost", "turn_connection_back", "turn_started", "turn_partial", "turn_audio_ended", "turn_processing", "turn_transcribed", "turn_exit_requested",
         "turn_goodbye", "turn_answered", "turn_interrupt_speech", "turn_failed", "turn_over", "_stop_listening", "_show_network_effect",
         "_turn_message", "_show_hold_bar_now", "_without_blocked_tools", "_every_second_extras", "_remote_turn_active", "_on_trigger_button", "_on_trigger_button_released",
         "_microphone_callback", "_turn_sample_rate"]


class Response:
    """ A ChatbotResponse stand-in: what from_dict gets. """
    def __init__(self, text, emotion, function_call_history):
        self.text, self.emotion, self.function_call_history = text, emotion, function_call_history

    @staticmethod
    def from_dict(data):
        history = types.SimpleNamespace(get_names=lambda: [(p.get("function_call") or {}).get("name") for p in data["function_call_history"]],
                                        pairs=data["function_call_history"])
        return Response(data["text"], data["emotion"], history)


class Blocked:
    DEFAULT_REMOTE_BLOCKED_TOOLS = ("set_local_system_speaker_volume_level", "turn_off_screen")


class Config:
    def __init__(self, **values): self.values = values
    def get(self, key, default=None): return self.values.get(key, default)


def make(config=None, exit_words=(), **flags):
    calls, listening = [], []
    def record(name):
        def run(*args, **kwargs): calls.append((name, *args))
        return run

    holder = methods_of(FILE, NAMES, {"time": __import__("time"), "datetime": datetime, "timedelta": timedelta, "ChatbotResponse": Response, "ChatbotSessionManager": Blocked, "ClientTurn": ClientTurn})()
    interaction = types.SimpleNamespace(
        **{name: record(name) for name in (
            "unmute_microphone", "mute_microphone", "wait_for_microphone_to_be_unmuted", "wait_for_microphone_to_be_muted",
            "show_arbitrary_icon_on_foreground", "wait_for_foreground_display_queue_to_empty", "clear_foreground_display",
            "wait_for_busy_foreground_display_to_idle", "show_networking", "set_communication_busy", "unset_communication_busy",
            "show_thinking", "show_arbitrary_text_on_foreground_while_thinking", "wait_for_background_display_queue_to_empty",
            "set_chatbot_busy", "unset_chatbot_busy", "say", "show_error", "request_speech_interrupt", "show_animation_for_seconds",
            "show_arbitrary_text_on_foreground_while_networking", "set_idle_mode_on", "show_interaction_holding_percentage")},
        # Apart from `calls`: what the listening animation does is tested on its own (ListeningAnimationTests).
        show_listening=lambda: listening.append("show"), end_listening=lambda: listening.append("end"),
        is_background_display_busy=lambda: flags.get("background_busy", False),
        get_canvas_from_foreground_display=lambda: types.SimpleNamespace(COLOR_GREEN="green"),
        is_speech_interrupt_by_button_wanted=lambda: flags.get("interrupt_wanted", True),
        is_speaker_busy=lambda: flags.get("speaker_busy", False))
    holder._interaction = interaction
    holder.calls, holder.listening = calls, listening
    holder._xconfig = Config(**(config or {}))
    holder._xparams = types.SimpleNamespace(get=lambda key, default=None: {"language": "en"}.get(key, default))
    holder._xlog = types.SimpleNamespace(info=lambda m: None, debug=lambda m: None, error=lambda m: None, warning=lambda m: None)
    holder._log_debug = lambda m: None
    holder._client_stream = "stream"
    holder._goodbye_sentence = "Bye"
    holder._seconds_to_hold_interaction_answer = 15
    holder._last_interaction_datetime = None
    holder._holding = False
    holder._networking_shown = False
    holder._hold_seconds_frozen = 0
    holder._last_interaction_paused_seconds = 0
    holder.PARTIAL_EVERY_SECONDS, holder._last_partial_shown_at = 1.0, 0.0
    holder._text_has_exit_intention = lambda text: text in exit_words
    holder._wake_up = record("wake up")
    holder.deliver_outcome = lambda **kwargs: calls.append(("deliver", kwargs)) or True
    holder.reset_last_interaction_event_mark = record("reset mark")
    holder.close_nicely = record("close nicely")
    holder._holding_percentage_for = lambda since: int(100 - since / 15 * 100)
    holder._end_listening_phase = lambda reason, mute=True, clear_bar=False: calls.append(("end listening", reason, mute, clear_bar))
    holder._last_processed_interaction_percentage = -1
    holder.get_seconds_since_last_interaction = lambda: flags.get("since", 0)
    holder._reactions = types.SimpleNamespace(react_on_answer=lambda chat_response: calls.append(("react", chat_response)))
    holder._turn = types.SimpleNamespace(on_button=record("button"), on_button_released=record("released"), feed=record("feed"), is_active=lambda: flags.get("active", False))
    return holder


def names(holder): return [call[0] for call in holder.calls]


class MessageTests(unittest.TestCase):

    def messages(self, holder, kind, reply=None):
        holder._xconfig = Config(**{
            "language.connectivity_error.en": "no connection", "language.transcription_error.en": "not understood",
            **{f"language.client_turn.{key}.en": text for key, text in {
                "busy": "busy", "another_client": "another", "unauthorized": "denied", "no_credentials": "no token",
                "network_slow": "slow", "failed": "failed"}.items()}})
        return holder._turn_message(kind, reply)

    def test_each_kind_has_its_message(self):
        holder = make()
        expected = {"busy": "busy", "unauthorized": "denied", "no_credentials": "no token", "network_slow": "slow",
                    "unreachable": "no connection", "timeout": "no connection", "nothing_heard": "not understood"}
        for kind, text in expected.items():
            self.assertEqual(self.messages(holder, kind), text, kind)

    def test_another_client_is_told_apart_from_busy(self):
        self.assertEqual(self.messages(make(), "busy", {"reason": "another_client"}), "another")
        self.assertEqual(self.messages(make(), "busy", {"reason": "speaking"}), "busy")

    def test_what_is_not_known_is_a_generic_failure(self):
        for kind in ("turn_gap", "chatbot_error", "format_mismatch", "whatever"):
            self.assertEqual(self.messages(make(), kind), "failed")

    def test_a_missing_language_falls_back_to_english_and_then_to_a_plain_text(self):
        holder = make({"language.client_turn.failed.en": "failed"})
        holder._xparams = types.SimpleNamespace(get=lambda key, default=None: "de")
        self.assertEqual(holder._turn_message("failed"), "failed")
        self.assertEqual(make()._turn_message("failed"), "Something went wrong.")

    def test_the_language_dist_has_every_message_in_every_language(self):
        languages = read_yaml(os.path.join(REPO, "config/language.yaml.dist"))["language"]["client_turn"]
        for key in ("busy", "another_client", "unauthorized", "no_credentials", "network_slow", "failed"):
            self.assertEqual(sorted(languages[key]), ["ca", "de", "en", "es"], key)


class StepsTests(unittest.TestCase):

    def test_starting_wakes_up_and_stops_the_hold_time(self):
        holder = make(); holder._holding = True
        holder.turn_starting()
        self.assertEqual(names(holder), ["wake up"])
        self.assertFalse(holder._holding)

    def test_a_press_inside_the_hold_time_keeps_the_bar_where_it_was(self):
        holder = make(since=6); holder._holding = True; holder._last_interaction_datetime = object()
        holder.turn_starting()
        self.assertEqual(holder._hold_seconds_frozen, 6)
        self.assertEqual(holder.calls, [("wake up", "trigger button pressed")])   # reset_mark=False is a keyword: see below

    def test_the_wake_up_does_not_reset_the_mark_inside_the_hold_time_and_does_from_idle(self):
        for holding, since_mark, expected_reset in ((True, object(), False), (False, object(), True), (True, None, True)):
            holder = make(since=6); holder._holding = holding; holder._last_interaction_datetime = since_mark
            seen = []
            holder._wake_up = lambda reason, reset_mark=True: seen.append(reset_mark)
            holder.turn_starting()
            self.assertEqual(seen, [expected_reset], (holding, since_mark))
            self.assertEqual(holder._hold_seconds_frozen, 6 if not expected_reset else 0)

    def test_started_opens_the_microphone_before_showing_speak_now(self):
        holder = make()
        holder.turn_started()
        self.assertEqual(names(holder), ["unmute_microphone", "wait_for_microphone_to_be_unmuted", "show_arbitrary_icon_on_foreground",
                                         "wait_for_foreground_display_queue_to_empty"])
        icon = [call for call in holder.calls if call[0] == "show_arbitrary_icon_on_foreground"][0]
        self.assertEqual(icon[1:], ())   # called with keywords only

    def test_a_connection_that_is_lost_is_told_at_once_without_ending_anything(self):
        holder = make({"language.connectivity_error.en": "no connection"})
        holder.turn_connection_lost("timeout", {})
        self.assertEqual(names(holder), ["clear_foreground_display", "show_error"])
        # It is not a failure: the flags and the microphone are not touched (nothing was started yet).
        self.assertNotIn("unset_chatbot_busy", names(holder))
        self.assertNotIn("mute_microphone", names(holder))

    def test_a_connection_that_is_back_shows_its_animation_for_the_configured_time(self):
        holder = make({"animations.connected": "check", "client.connected_seconds": 2})
        holder.turn_connection_back()
        self.assertEqual(holder.calls, [("clear_foreground_display",), ("show_animation_for_seconds", "check", 2.0)])

    def test_without_an_animation_for_it_only_the_screen_is_cleared(self):
        holder = make()
        holder.turn_connection_back()
        self.assertEqual(holder.calls, [("clear_foreground_display",)])

    def test_the_listening_animation_is_shown_when_the_microphone_is_open_and_taken_away_when_the_turn_fails_or_ends(self):
        holder = make()
        holder.turn_started()
        self.assertEqual(holder.listening, ["show"])
        holder.turn_processing()
        self.assertEqual(holder.listening, ["show"])      # the thinking animation takes its place: not taken away before
        holder.turn_failed("timeout", {})
        holder.turn_over("cancelled", False)
        self.assertEqual(holder.listening, ["show", "end", "end"])

    def test_the_partials_are_throttled(self):
        holder = make()
        holder.turn_partial("what"); holder.turn_partial("what is"); holder.turn_partial("what is the")
        self.assertEqual(names(holder).count("show_arbitrary_icon_on_foreground"), 1)
        holder._last_partial_shown_at -= 2
        holder.turn_partial("what is the time")
        self.assertEqual(names(holder).count("show_arbitrary_icon_on_foreground"), 2)

    def test_processing_closes_the_microphone_and_shows_the_network(self):
        holder = make()
        holder.turn_processing()
        order = names(holder)
        self.assertLess(order.index("mute_microphone"), order.index("show_networking"))
        self.assertIn("set_communication_busy", order)

    def test_audio_ended_shows_the_network_at_once_and_does_not_wait_or_mute(self):
        holder = make()
        holder.turn_audio_ended()
        order = names(holder)
        self.assertEqual(order, ["clear_foreground_display", "show_networking", "set_communication_busy",
                                 "show_thinking", "set_chatbot_busy"])
        self.assertNotIn("mute_microphone", order)   # the tail of the audio is still being recorded

    def test_the_network_effect_is_shown_once_per_stage(self):
        holder = make()
        holder.turn_audio_ended()
        holder.turn_processing()
        self.assertEqual(names(holder).count("show_networking"), 1)
        self.assertEqual(names(holder).count("set_communication_busy"), 1)
        # The thinking animation goes with it: one registration, or the painter keeps a callback that never removes it.
        self.assertEqual(names(holder).count("show_thinking"), 1)
        self.assertEqual(names(holder).count("set_chatbot_busy"), 1)

    def test_processing_shows_it_if_the_release_did_not(self):
        # The audio can end without a release event (the safety net, the limit): the effect still has to appear.
        holder = make()
        holder.turn_processing()
        self.assertEqual(names(holder).count("show_networking"), 1)

    def test_the_network_effect_can_be_shown_again_in_the_next_stage_and_turn(self):
        holder = make()
        holder.turn_audio_ended(); holder.turn_transcribed("hi")
        holder.turn_audio_ended()
        self.assertEqual(names(holder).count("show_networking"), 2)
        holder.turn_failed("timeout", {}); holder.turn_audio_ended()
        self.assertEqual(names(holder).count("show_networking"), 3)
        holder.turn_over("finished", False); holder.turn_audio_ended()
        self.assertEqual(names(holder).count("show_networking"), 4)

    def test_transcribed_shows_the_question_and_does_not_start_thinking_again(self):
        # The thinking started with the release: a second registration while its flag is up would never be removed.
        holder = make()
        holder.turn_transcribed("what time is it")
        order = names(holder)
        self.assertIn("unset_communication_busy", order)
        self.assertIn("show_arbitrary_text_on_foreground_while_thinking", order)
        self.assertNotIn("show_thinking", order)
        self.assertNotIn("set_chatbot_busy", order)

    def test_the_exit_words_are_asked_to_the_parent(self):
        holder = make(exit_words=("exit",))
        self.assertTrue(holder.turn_exit_requested("exit"))
        self.assertFalse(holder.turn_exit_requested("hello"))

    def test_goodbye_says_the_goodbye_sentence_and_does_not_close_yet(self):
        holder = make()
        holder.turn_goodbye("exit")
        self.assertIn(("say", "Bye"), holder.calls)
        self.assertNotIn("close nicely", names(holder))

    def test_interrupting_the_speech_needs_it_to_be_wanted_and_the_speaker_busy(self):
        for flags, expected in (({"speaker_busy": True}, 1), ({"speaker_busy": False}, 0),
                                ({"speaker_busy": True, "interrupt_wanted": False}, 0)):
            holder = make(**flags)
            holder.turn_interrupt_speech()
            self.assertEqual(names(holder).count("request_speech_interrupt"), expected, flags)


class AnswerTests(unittest.TestCase):

    def answer(self, holder, **extra):
        return holder.turn_answered("what time", {"text": "It is ten.", "emotion": "calm", "function_calls": [], **extra})

    def test_the_answer_is_reacted_to_and_delivered_without_deciding_the_exit(self):
        holder = make()
        self.assertFalse(self.answer(holder))
        deliver = [call for call in holder.calls if call[0] == "deliver"][0][1]
        self.assertEqual(deliver, {"question": "what time", "answer": "It is ten.", "exit_requested": False})
        order = names(holder)
        self.assertLess(order.index("unset_chatbot_busy"), order.index("react"))
        self.assertLess(order.index("react"), order.index("deliver"))
        self.assertEqual(holder.calls[order.index("react")][1].emotion, "calm")

    def test_the_end_of_the_conversation_is_returned(self):
        self.assertTrue(self.answer(make(), end_of_conversation=True))

    def test_the_tools_that_main_did_not_run_are_not_reacted_to(self):
        calls = [{"function_call": {"name": "set_local_system_speaker_volume_level"}, "function_response": {"name": "set_local_system_speaker_volume_level"}},
                 {"function_call": {"name": "get_weather"}, "function_response": {"name": "get_weather"}},
                 {"function_call": None, "function_response": {"name": "turn_off_screen"}}]
        holder = make()
        self.answer(holder, function_calls=calls)
        reacted = [call for call in holder.calls if call[0] == "react"][0][1]
        self.assertEqual(reacted.function_call_history.get_names(), ["get_weather"])

    def test_the_blocked_list_of_the_config_is_used_and_an_empty_list_blocks_nothing(self):
        calls = [{"function_call": {"name": "get_weather"}}, {"function_call": {"name": "x"}}]
        self.assertEqual(make({"remote.blocked_tools": ["x"]})._without_blocked_tools(calls), [calls[0]])
        self.assertEqual(make({"remote.blocked_tools": []})._without_blocked_tools(calls), calls)
        self.assertEqual(make({"remote.blocked_tools": None})._without_blocked_tools(
            [{"function_call": {"name": "turn_off_screen"}}]), [])

    def test_a_reaction_that_fails_does_not_stop_the_answer(self):
        holder = make()
        holder._reactions = types.SimpleNamespace(react_on_answer=lambda chat_response: 1 / 0)
        self.answer(holder)
        self.assertIn("deliver", names(holder))


class FailureAndOverTests(unittest.TestCase):

    def test_a_failure_clears_the_flags_closes_the_microphone_and_shows_the_error(self):
        holder = make({"language.client_turn.unauthorized.en": "denied"})
        holder.turn_failed("unauthorized", {})
        order = names(holder)
        for name in ("mute_microphone", "unset_communication_busy", "unset_chatbot_busy", "show_error"):
            self.assertIn(name, order)
        self.assertNotIn("say", order)

    def test_not_understood_is_also_said(self):
        holder = make({"language.transcription_error.en": "not understood"})
        holder.turn_failed("nothing_heard", {})
        self.assertIn(("say", "not understood"), holder.calls)

    def test_finished_holds_the_screen_on(self):
        holder = make()
        holder.turn_over("finished", False)
        self.assertTrue(holder._holding)
        self.assertIn("reset mark", names(holder))
        self.assertNotIn("set_idle_mode_on", names(holder))

    def test_the_bar_is_drawn_right_away_when_the_hold_time_starts(self):
        # Not at the next one-second tick: until then the screen would keep the last frame of the speech effects.
        holder = make(since=0); holder._last_interaction_datetime = object()
        holder.turn_over("finished", False)
        self.assertEqual(names(holder)[-2:], ["reset mark", "show_interaction_holding_percentage"])
        self.assertEqual(holder.calls[-1], ("show_interaction_holding_percentage", 100))
        self.assertEqual(holder._last_processed_interaction_percentage, 100)

    def test_the_bar_is_not_drawn_when_there_is_no_hold_time(self):
        holder = make(since=0)   # no interaction yet
        holder.turn_over("finished", False)
        self.assertNotIn("show_interaction_holding_percentage", names(holder))
        holder = make(since=99); holder._last_interaction_datetime = object()   # more than the hold time
        holder.turn_over("finished", False)
        self.assertNotIn("show_interaction_holding_percentage", names(holder))

    def test_the_bar_is_not_drawn_when_the_conversation_ends(self):
        holder = make(since=0); holder._last_interaction_datetime = object()
        holder.turn_over("finished", True)
        self.assertNotIn("show_interaction_holding_percentage", names(holder))

    def test_a_cancelled_or_failed_turn_also_holds_the_screen(self):
        for outcome in ("cancelled", "failed"):
            holder = make()
            holder.turn_over(outcome, False)
            self.assertTrue(holder._holding, outcome)

    def test_the_end_of_the_conversation_goes_idle_at_once(self):
        holder = make(); holder._holding = True
        holder.turn_over("finished", True)
        self.assertFalse(holder._holding)
        self.assertIn("set_idle_mode_on", names(holder))
        # The bar is taken away and the screen blanked, as when the hold time is over: no leftovers of the last effect.
        self.assertIn(("end listening", "conversation ended", False, True), holder.calls)

    def test_exit_closes_the_application(self):
        holder = make()
        holder.turn_over("exit", True)
        self.assertIn("close nicely", names(holder))
        self.assertFalse(holder._holding)

    def test_over_always_leaves_the_flags_clean(self):
        for outcome in ("finished", "cancelled", "failed", "exit"):
            holder = make()
            holder.turn_over(outcome, False)
            order = names(holder)
            for name in ("mute_microphone", "unset_communication_busy", "unset_chatbot_busy"):
                self.assertIn(name, order, f"{outcome}: {name}")


class HoldTimeTests(unittest.TestCase):

    def test_the_screen_goes_idle_when_the_hold_time_is_over(self):
        holder = make(since=16); holder._holding = True; holder._last_interaction_datetime = object()
        holder._every_second_extras()
        # Idle first, then the bar is taken away (the order of the base countdown).
        self.assertEqual(holder.calls, [("set_idle_mode_on",), ("end listening", "hold time over", False, True)])
        self.assertFalse(holder._holding)

    def test_inside_the_hold_time_the_bar_is_drawn_although_the_microphone_is_closed(self):
        holder = make(since=6); holder._holding = True; holder._last_interaction_datetime = object()
        holder._every_second_extras()
        self.assertEqual(holder.calls, [("show_interaction_holding_percentage", 60)])
        self.assertEqual(holder._last_processed_interaction_percentage, 60)
        self.assertTrue(holder._holding)

    def test_the_bar_is_not_drawn_while_the_background_display_is_busy(self):
        holder = make(since=6, background_busy=True); holder._holding = True; holder._last_interaction_datetime = object()
        holder._every_second_extras()
        self.assertEqual(holder.calls, [])
        self.assertTrue(holder._holding)

    def test_not_while_speaking(self):
        holder = make(since=99, speaker_busy=True); holder._holding = True; holder._last_interaction_datetime = object()
        holder._every_second_extras()
        self.assertEqual(names(holder), [])

    def test_during_a_turn_the_countdown_does_not_run_so_the_microphone_is_not_muted_in_the_middle(self):
        # The mark follows the clock, so the time that had passed at the press stays as it was (the bar does not move):
        #   the hold time starts anew after the answer (turn_over), not at the press.
        for frozen in (0, 6, 14):
            holder = make(active=True); holder._holding = True; holder._last_interaction_datetime = object()
            holder._hold_seconds_frozen = frozen
            before = datetime.now()
            holder._every_second_extras()
            self.assertEqual(names(holder), [], frozen)
            self.assertTrue(holder._holding)
            passed = (datetime.now() - holder._last_interaction_datetime).total_seconds()
            self.assertAlmostEqual(passed, frozen, delta=1.0)

    def test_during_a_turn_without_a_hold_the_time_is_at_the_start(self):
        holder = make(active=True)
        holder._every_second_extras()
        self.assertEqual(names(holder), [])
        self.assertAlmostEqual((datetime.now() - holder._last_interaction_datetime).total_seconds(), 0, delta=1.0)

    def test_nothing_without_a_hold(self):
        holder = make(since=99); holder._last_interaction_datetime = object()
        holder._every_second_extras()
        self.assertEqual(names(holder), [])


class CloseAfterSignalTests(unittest.TestCase):

    def test_after_closing_by_signal_nothing_reads_the_closed_shared_memory(self):
        source = read_file(os.path.join(REPO, "pitxu/lib/core/base_main.py"))
        part = source[source.index("async def _wait_until_exit"):]
        part = part[:part.index("def _before_closing_resources")]
        closing = part.index("self.close_nicely()")
        self.assertIn("return", part[closing:part.index("except (KeyboardInterrupt")])


class WiringTests(unittest.TestCase):

    def setUp(self):
        self.source = read_file(os.path.join(REPO, FILE))

    def test_the_button_hands_over_to_the_turn_and_the_microphone_feeds_it(self):
        holder = make()
        holder._on_trigger_button("button", cls=holder, button_name="side")
        self.assertEqual(names(holder), ["button"])
        holder._microphone_callback(b"\x00\x01", 1, None, None)
        self.assertIn("feed", names(holder))

    def test_the_microphone_callback_is_the_turn_and_not_the_old_speech_to_text(self):
        self.assertIn("callback=self._microphone_callback", self.source)
        self.assertNotIn("SpeechToText", self.source)
        self.assertNotIn("_dictate", self.source)
        self.assertNotIn("GenericChatbot", self.source)

    def test_the_press_and_the_release_are_registered_on_the_trigger_button(self):
        self.assertIn("set_pressed_callback(", self.source)
        self.assertIn("set_released_callback(", self.source)
        holder = make()
        holder._on_trigger_button_released("button", cls=holder, button_name="side")
        self.assertEqual(names(holder), ["released"])
        self.assertNotIn("on_button_interact", self.source)
        self.assertNotIn("time.sleep(", self.source)

    def test_the_client_has_no_reminders_of_its_own(self):
        self.assertNotIn("Reminders", self.source)
        self.assertNotIn("announce_due_reminders", self.source)

    def test_the_turn_is_given_the_client_the_screen_and_the_config(self):
        part = self.source[self.source.index("def _initialize_turn"):]
        part = part[:part.index("async def _initialize_chatbot")]
        for text in ("client=self._client", "ui=self", "sample_rate=self._turn_sample_rate()", "client.audio_queue_seconds",
                     "client.end_tail_seconds"):
            self.assertIn(text, part)

    def test_the_sample_rate_is_the_one_of_the_config(self):
        holder = make({"client.input_samplerate": 16000})
        self.assertEqual(holder._turn_sample_rate(), 16000)
        self.assertEqual(make()._turn_sample_rate(), 16000)

    def test_a_turn_in_course_blocks_the_idle_recovery_of_the_microphone(self):
        self.assertTrue(make(active=True)._remote_turn_active())
        self.assertFalse(make(active=False)._remote_turn_active())


if __name__ == "__main__":
    unittest.main()
