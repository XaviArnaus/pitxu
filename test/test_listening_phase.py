"""
The phases of listening (who has the turn) and the idle block of the minute tick: when the system listens, when it is idle,
and what is drawn. They describe how Main behaves, so the code can move to the parent class that Main and the Client share
without changing.
"""
import os
import sys
import tempfile
import time
import types
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

HOLD = 15


class FakeInteraction:
    def __init__(self, calls, muted=False, transcribing=False, button_only=False, idle=False, chatbot_busy=False,
                 speaker_busy=False):
        self.calls, self.muted, self.transcribing, self.button_only = calls, muted, transcribing, button_only
        self.idle, self.chatbot_busy, self.speaker_busy = idle, chatbot_busy, speaker_busy

    def set_idle_mode_off(self): self.idle = False; self.calls.append("idle off")
    def set_idle_mode_on(self): self.idle = True; self.calls.append("idle on")
    def is_idle_mode_on(self): return self.idle
    def is_microphone_muted(self): return self.muted
    def is_transcriber_busy(self): return self.transcribing
    def is_wake_up_button_wanted_exclusively(self): return self.button_only
    def is_chatbot_busy(self): return self.chatbot_busy
    def is_speaker_busy(self): return self.speaker_busy
    def show_interaction_holding_percentage(self, percentage): self.calls.append(("bar", percentage))
    def end_interaction_holding_percentage(self): self.calls.append("bar cleared")
    def show_arbitrary_text_on_foreground_while_idle(self, **kwargs): self.calls.append(("idle screen", kwargs["text"]))
    def get_canvas_from_foreground_display(self): return types.SimpleNamespace(FONT_SIZE_SMALL=1, FONT_SIZE_BIG=2)

    def unmute_microphone(self, input_stream=None):
        self.muted = False
        self.calls.append(("unmute", input_stream))

    def mute_microphone(self, input_stream=None):
        self.muted = True
        self.calls.append(("mute", input_stream))


PHASE_METHODS = ["get_seconds_since_last_interaction", "reset_last_interaction_event_mark", "_holding_percentage_for", "_wake_up",
                 "_start_listening_phase", "_listen_again_after_outcome", "_end_listening_phase", "_after_listening_phase_ended",
                 "_go_idle_now", "_show_holding_bar_now"]


def app(seconds_since=None, **interaction):
    holder = methods_of(MAIN_FILES, PHASE_METHODS, {"datetime": datetime, "timedelta": timedelta})()
    holder.calls = []
    holder._xlog = Log()
    holder._log_debug = lambda message: None
    holder._interaction = FakeInteraction(holder.calls, **interaction)
    holder._input_stream = "stream"
    holder._seconds_to_hold_interaction_answer = HOLD
    holder._last_interaction_paused_seconds = 0
    holder._last_processed_interaction_percentage = -1
    holder._last_interaction_datetime = None if seconds_since is None else datetime.now() - timedelta(seconds=seconds_since)
    return holder


class TimeTests(unittest.TestCase):

    def test_no_interaction_has_no_time(self):
        self.assertIsNone(app().get_seconds_since_last_interaction())

    def test_the_time_since_the_last_interaction_discounts_what_the_speech_paused(self):
        holder = app(seconds_since=10)
        holder._last_interaction_paused_seconds = 4
        self.assertAlmostEqual(holder.get_seconds_since_last_interaction(), 6, delta=0.5)

    def test_it_is_never_negative(self):
        holder = app(seconds_since=1)
        holder._last_interaction_paused_seconds = 50
        self.assertEqual(holder.get_seconds_since_last_interaction(), 0)

    def test_the_mark_restarts_the_time_and_the_pauses(self):
        holder = app(seconds_since=30)
        holder._last_interaction_paused_seconds = 9
        holder.reset_last_interaction_event_mark()
        self.assertEqual(holder._last_interaction_paused_seconds, 0)
        self.assertLess(holder.get_seconds_since_last_interaction(), 1)

    def test_the_percentage_goes_from_100_to_0_along_the_hold_time(self):
        holder = app()
        self.assertEqual([holder._holding_percentage_for(s) for s in (0, HOLD / 2, HOLD)], [100, 50, 0])


class StartAndEndTests(unittest.TestCase):

    def test_waking_up_leaves_idle_and_marks_the_interaction_but_does_not_touch_the_microphone(self):
        holder = app(seconds_since=100, idle=True, muted=True)
        holder._wake_up("button")
        self.assertEqual(holder.calls, ["idle off"])
        self.assertLess(holder.get_seconds_since_last_interaction(), 1)
        self.assertTrue(holder._interaction.muted)

    def test_waking_up_can_keep_the_time_that_was_counting(self):
        holder = app(seconds_since=100)
        holder._wake_up("nothing recognised", reset_mark=False)
        self.assertGreater(holder.get_seconds_since_last_interaction(), 90)

    def test_the_listening_phase_wakes_up_unmutes_and_draws_the_bar_in_this_order(self):
        holder = app(seconds_since=100, idle=True, muted=True)
        holder._start_listening_phase("answer delivered")
        # (The clock runs between the mark and the bar: 100 or 99.)
        self.assertEqual(holder.calls[:2], ["idle off", ("unmute", "stream")])
        self.assertIn(holder.calls[2], [("bar", 100), ("bar", 99)])
        self.assertEqual(len(holder.calls), 3)

    def test_speech_that_is_ignored_while_idle_does_not_wake_the_screen_up(self):
        holder = app(seconds_since=100, idle=True, muted=True)    # the hold time is over, the outcome step muted the microphone
        holder._listen_again_after_outcome(answer_was_delivered=False)
        self.assertEqual(holder.calls, [("unmute", "stream")])
        self.assertTrue(holder._interaction.idle)
        self.assertGreater(holder.get_seconds_since_last_interaction(), 90)

    def test_an_ignored_transcript_in_the_middle_of_a_conversation_keeps_listening_as_before(self):
        holder = app(seconds_since=5, idle=False, muted=True)
        holder._listen_again_after_outcome(answer_was_delivered=False)
        self.assertEqual(holder.calls[:2], ["idle off", ("unmute", "stream")])
        self.assertGreater(holder.get_seconds_since_last_interaction(), 4)      # the hold time keeps counting

    def test_an_answer_wakes_up_even_if_the_screen_was_idle(self):
        holder = app(seconds_since=100, idle=True, muted=True)
        holder._listen_again_after_outcome(answer_was_delivered=True)
        self.assertEqual(holder.calls[:2], ["idle off", ("unmute", "stream")])
        self.assertLess(holder.get_seconds_since_last_interaction(), 1)

    def test_the_bar_is_drawn_where_the_time_is_if_the_mark_is_kept(self):
        holder = app(seconds_since=7.5)
        holder._start_listening_phase("retry", reset_mark=False)
        self.assertIn(holder.calls[-1], [("bar", 50), ("bar", 49)])

    def test_the_bar_is_not_drawn_if_the_transcriber_is_busy_or_the_time_is_over_or_the_microphone_stays_muted(self):
        busy = app(seconds_since=1, transcribing=True)
        busy._show_holding_bar_now("x")
        over = app(seconds_since=HOLD + 5)
        over._show_holding_bar_now("x")
        muted = app(seconds_since=1, muted=True)
        muted._show_holding_bar_now("x")
        never = app()
        never._show_holding_bar_now("x")
        for holder in (busy, over, muted, never):
            self.assertEqual(holder.calls, [])

    def test_ending_without_arguments_mutes_the_microphone_and_keeps_the_bar(self):
        holder = app(seconds_since=3)
        holder._last_processed_interaction_percentage = 80
        holder._end_listening_phase("user finished speaking")
        self.assertEqual(holder.calls, [("mute", "stream")])
        self.assertEqual(holder._last_processed_interaction_percentage, 80)

    def test_ending_tells_the_application_through_its_hook(self):
        holder = app(seconds_since=3)
        told = []
        holder._after_listening_phase_ended = lambda reason: told.append(reason)
        holder._end_listening_phase("hold time over", mute=False)
        self.assertEqual(told, ["hold time over"])

    def test_ending_can_clear_the_bar_and_leave_the_microphone(self):
        holder = app(seconds_since=3)
        holder._last_processed_interaction_percentage, holder._last_interaction_paused_seconds = 80, 4
        holder._end_listening_phase("hold time over", mute=False, clear_bar=True)
        self.assertEqual(holder.calls, ["bar cleared"])
        self.assertEqual((holder._last_processed_interaction_percentage, holder._last_interaction_paused_seconds), (-1, 0))


class GoIdleTests(unittest.TestCase):

    def test_going_idle_expires_the_hold_time_keeps_listening_for_the_trigger_words_and_clears_the_bar(self):
        holder = app(seconds_since=1, muted=True)
        holder._go_idle_now("Conversation ended")
        self.assertGreater(holder.get_seconds_since_last_interaction(), HOLD)
        self.assertEqual(holder.calls, [("unmute", "stream"), "idle on", "bar cleared"])
        self.assertFalse(holder._interaction.muted)

    def test_with_only_the_button_wanted_the_microphone_ends_muted(self):
        holder = app(seconds_since=1, button_only=True)
        holder._go_idle_now("Reminders announced")
        self.assertEqual(holder.calls, ["idle on", "bar cleared", ("mute", "stream")])


class MinuteIdleTests(unittest.TestCase):
    """ The idle block of the minute tick. """

    def minute(self, seconds_since=None, execution_mode="public", remote=None, **interaction):
        # A stand-in for Xtime with the same arithmetic (milliseconds).
        xtime = types.SimpleNamespace(
            now_minus_seconds_as_milliseconds=lambda seconds: int(time.time() * 1000) - int(seconds * 1000))
        holder = methods_of(MAIN_FILES, ["do_every_minute_tasks", "_reset_transcription_context", "_remote_turn_active"], {"time": time, "Xtime": xtime, "full_stack": lambda: "", "InputStream": object})()
        holder.calls = []
        holder._xlog, holder._log_debug = Log(), lambda message: None
        holder._xconfig = cfg(tempfile.mkdtemp(), **{"app.execution_mode": execution_mode, "speech-to-text.engine": "vosk"})
        holder._interaction = FakeInteraction(holder.calls, **interaction)
        holder._maintenance = types.SimpleNamespace(
            log_metrics=lambda: holder.calls.append("metrics"),
            get_last_gathered_metrics=lambda: {"network": {"wifi_ssid": "home", "ip": "10.0.0.2"}, "pitxu_server_alive": "alive"})
        holder.announce_due_reminders = lambda: holder.calls.append("reminders")
        holder._last_processed_minute = -1
        holder._idle_minutes_to_show_status = 2
        holder._last_interaction_datetime = None if seconds_since is None else datetime.now() - timedelta(seconds=seconds_since)
        holder._dictate = types.SimpleNamespace(reset_context=lambda: holder.calls.append("reset"))
        holder._remote_turns = remote
        holder.do_every_minute_tasks(input_stream="stream")
        return holder

    def test_the_minute_announces_the_reminders_then_logs_the_metrics(self):
        self.assertEqual(self.minute(seconds_since=5).calls[:2], ["reminders", "metrics"])

    def test_it_runs_once_per_minute(self):
        holder = self.minute(seconds_since=5)
        holder.calls.clear()
        holder.do_every_minute_tasks()
        self.assertEqual(holder.calls, [])

    def test_never_having_interacted_means_idle_with_the_status_on_screen(self):
        holder = self.minute()
        self.assertIn("idle on", holder.calls)
        self.assertIn(("idle screen", "home\n10.0.0.2"), holder.calls)

    def test_a_long_inactive_time_goes_idle_if_nobody_is_busy(self):
        self.assertIn("idle on", self.minute(seconds_since=600).calls)

    def test_it_does_not_go_idle_while_the_chatbot_or_the_speaker_work(self):
        self.assertNotIn("idle on", self.minute(seconds_since=600, chatbot_busy=True).calls)
        self.assertNotIn("idle on", self.minute(seconds_since=600, speaker_busy=True).calls)

    def test_the_client_adds_the_status_of_the_server_to_the_idle_screen(self):
        screen = [c for c in self.minute(seconds_since=600, execution_mode="client").calls if c[0] == "idle screen"][0]
        self.assertTrue(screen[1].endswith("✅ Connected"))

    def test_the_microphone_that_a_remote_turn_muted_is_not_opened_in_idle(self):
        holder = self.minute(seconds_since=600, muted=True, remote=types.SimpleNamespace(has_turn=lambda: True))
        self.assertNotIn(("unmute", "stream"), holder.calls)

    def test_a_muted_microphone_in_idle_is_opened_again_for_the_trigger_words(self):
        holder = self.minute(seconds_since=600, muted=True)
        self.assertIn(("unmute", "stream"), holder.calls)
        holder = self.minute(seconds_since=600, muted=True, button_only=True)
        self.assertNotIn(("unmute", "stream"), holder.calls)

    def test_a_short_inactive_time_does_not_go_idle(self):
        self.assertNotIn("idle on", self.minute(seconds_since=5).calls)


if __name__ == "__main__":
    unittest.main()
