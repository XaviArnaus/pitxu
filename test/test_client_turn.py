"""The turn of the Client: the button, the audio, the cancel and the failures, with a fake Main and a fake screen (no hardware)."""
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

from pitxu.lib.core.client_turn import ButtonAction, ClientTurn, TurnState

CHUNK = 8   # bytes that Main asks per chunk


class Log:
    def __init__(self): self.lines = []
    def debug(self, m): self.lines.append(m)
    info = warning = error = debug


class Ui:
    """ Records what happens, in order. `exit_words` makes turn_exit_requested true for those texts. """
    def __init__(self, exit_words=(), ends=False):
        self.events, self.exit_words, self.ends = [], exit_words, ends
        self.skips = 0

    def turn_starting(self): self.events.append("starting")
    def turn_started(self): self.events.append("started")
    def turn_partial(self, text): self.events.append(("partial", text))
    def turn_audio_ended(self): self.events.append("audio_ended")
    def turn_processing(self): self.events.append("processing")
    def turn_transcribed(self, question): self.events.append(("transcribed", question))
    def turn_exit_requested(self, question): return question in self.exit_words
    def turn_goodbye(self, question): self.events.append(("goodbye", question))
    def turn_answered(self, question, answer): self.events.append(("answered", question, answer["text"])); return self.ends
    def turn_interrupt_speech(self): self.skips += 1
    def turn_empty(self): self.events.append("empty")
    def turn_failed(self, kind, reply): self.events.append(("failed", kind))
    def turn_connection_lost(self, kind, reply): self.events.append(("connection_lost", kind))
    def turn_connection_back(self): self.events.append("connection_back")
    def turn_over(self, outcome, ended): self.events.append(("over", outcome, ended))


class Main:
    """ A scripted Main. `block` makes a call wait on an event, like Main does while it works. """
    def __init__(self, **replies):
        self.calls, self.replies, self.sent, self.blocks = [], replies, [], {}
        self.released = threading.Event()

    def _reply(self, name, default):
        value = self.replies.get(name, default)
        return value.pop(0) if isinstance(value, list) else value

    def _maybe_block(self, name):
        if name in self.blocks:
            self.blocks[name].set()          # tells the test that the call arrived
            self.released.wait(5)

    def start_turn(self):
        self.calls.append("start")
        return self._reply("start", {"status": "ok", "turn_id": "t_1", "audio": {"sample_rate": 16000, "chunk_bytes": CHUNK}})

    def send_audio(self, turn_id, seq, data):
        self.calls.append(("audio", seq)); self.sent.append(data)
        return self._reply("audio", {"status": "ok", "partial": ""})

    def end_turn(self, turn_id, last_seq):
        self.calls.append(("end", last_seq))
        self._maybe_block("end")
        return self._reply("end", {"status": "ok", "transcription": "what time is it"})

    def answer(self, turn_id):
        self.calls.append("answer")
        self._maybe_block("answer")
        return self._reply("answer", {"status": "ok", "text": "It is ten.", "emotion": "calm", "function_calls": [],
                                      "end_of_conversation": False})

    def cancel(self, turn_id):
        self.calls.append(("cancel", turn_id))
        self.released.set()                  # Main answers the blocked call as soon as it is cancelled
        return {"status": "ok", "cancelled": True}


class Case(unittest.TestCase):

    def make(self, main=None, ui=None, **kwargs):
        self.main, self.ui = main or Main(), ui or Ui()
        kwargs.setdefault("tail_seconds", 0)
        kwargs.setdefault("batch_seconds", 0)   # the tests count chunks of CHUNK bytes; the batching has its own tests
        self.turn = ClientTurn(self.main, self.ui, sample_rate=16000, logger=Log(), **kwargs)
        return self.turn

    def wait_for(self, condition, timeout=3):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if condition():
                return True
            time.sleep(0.005)
        self.fail("Timeout waiting for the condition. Events: %s Calls: %s State: %s" % (self.ui.events, self.main.calls, self.turn.state))

    def press_and_wait_streaming(self):
        self.assertEqual(self.turn.on_button(), ButtonAction.START)
        self.wait_for(lambda: self.turn.state == TurnState.STREAMING)

    def wait_idle(self):
        self.wait_for(lambda: self.turn.state == TurnState.IDLE)


class FlowTests(Case):

    def test_the_whole_turn(self):
        self.make()
        self.press_and_wait_streaming()
        self.turn.feed(b"a" * 6); self.turn.feed(b"b" * 6); self.turn.feed(b"c" * 6)
        self.assertEqual(self.turn.on_button_released(), ButtonAction.END)
        self.wait_idle()
        # 18 bytes in chunks of 8: 8, 8 and the rest (2).
        self.assertEqual(self.main.sent, [b"aaaaaabb", b"bbbbcccc", b"cc"])
        self.assertEqual(self.main.calls, ["start", ("audio", 0), ("audio", 1), ("audio", 2), ("end", 2), "answer"])
        self.assertEqual(self.ui.events, ["starting", "started", "audio_ended", "processing", ("transcribed", "what time is it"),
                                          ("answered", "what time is it", "It is ten."), ("over", "finished", False)])

    def test_the_steps_are_logged_with_what_they_took(self):
        self.make()
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 8); self.turn.on_button_released()
        self.wait_idle()
        lines = "\n".join(self.turn._log.lines)
        for step in ("start_turn: ok in", "end_turn: ok in", "answer: ok in"):
            self.assertIn(step, lines)

    def test_a_slow_chunk_is_logged_as_a_warning(self):
        now = [0.0]

        class SlowMain(Main):
            def send_audio(self, turn_id, seq, data):
                now[0] += 2.5
                return super().send_audio(turn_id, seq, data)

        self.make(main=SlowMain(), clock=lambda: now[0])
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 8); self.turn.on_button_released()
        self.wait_idle()
        self.assertTrue(any("The chunk 0 took 2.50s" in line for line in self.turn._log.lines), self.turn._log.lines)

    def test_a_fast_chunk_is_not(self):
        self.make()
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 8); self.turn.on_button_released()
        self.wait_idle()
        self.assertFalse(any("to send" in line for line in self.turn._log.lines))

    def test_the_conversation_ended_by_the_answer_is_told(self):
        self.make(ui=Ui(ends=True))
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 8); self.turn.on_button_released()
        self.wait_idle()
        self.assertEqual(self.ui.events[-1], ("over", "finished", True))

    def test_the_audio_is_sent_while_the_user_speaks_not_at_the_end(self):
        self.make()
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 16)
        self.wait_for(lambda: len(self.main.sent) == 2)
        self.assertNotIn(("end", 1), self.main.calls)
        self.turn.on_button_released()
        self.wait_idle()

    def test_the_partials_are_shown_once_each(self):
        self.make(main=Main(audio=[{"status": "ok", "partial": "wha"}, {"status": "ok", "partial": "wha"},
                                   {"status": "ok", "partial": "what t"}]))
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 24); self.turn.on_button_released()
        self.wait_idle()
        self.assertEqual([e for e in self.ui.events if e[0] == "partial"], [("partial", "wha"), ("partial", "what t")])

    def test_a_new_turn_can_start_after_the_previous_one(self):
        self.make()
        for _ in range(2):
            self.press_and_wait_streaming()
            self.turn.feed(b"x" * 8); self.turn.on_button_released()
            self.wait_idle()
        self.assertEqual(self.main.calls.count("start"), 2)
        self.assertEqual(self.ui.events.count(("over", "finished", False)), 2)

    def test_audio_that_arrives_when_not_streaming_is_ignored(self):
        self.make()
        self.turn.feed(b"x" * 8)
        self.assertEqual(self.turn._queued_bytes, 0)

    def test_the_tail_keeps_the_end_of_the_sentence(self):
        self.make(tail_seconds=0.3)
        self.press_and_wait_streaming()
        self.turn.feed(b"a" * 8)
        self.turn.on_button_released()
        time.sleep(0.1)
        self.turn.feed(b"b" * 8)       # still inside the tail
        self.wait_idle()
        self.assertEqual(self.main.sent, [b"a" * 8, b"b" * 8])

    def test_odd_bytes_are_never_sent(self):
        self.make()
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 5); self.turn.on_button_released()
        self.wait_idle()
        self.assertEqual(self.main.sent, [b"x" * 4])


class PushToTalkTests(Case):

    def test_a_press_while_streaming_does_not_end_the_audio(self):
        self.make()
        self.press_and_wait_streaming()
        self.assertEqual(self.turn.on_button(), ButtonAction.IGNORED)      # a bounce of the button
        self.assertEqual(self.turn.state, TurnState.STREAMING)
        self.turn.feed(b"x" * 8); self.turn.on_button_released(); self.wait_idle()

    def test_a_release_without_a_press_of_a_turn_is_ignored(self):
        self.make()
        self.assertEqual(self.turn.on_button_released(), ButtonAction.IGNORED)
        self.assertEqual(self.turn.state, TurnState.IDLE)

    def test_a_second_release_is_ignored(self):
        self.make()
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 8)
        self.assertEqual(self.turn.on_button_released(), ButtonAction.END)
        self.assertEqual(self.turn.on_button_released(), ButtonAction.IGNORED)
        self.wait_idle()

    def test_a_release_while_the_turn_is_being_asked_ends_the_audio_as_soon_as_it_starts(self):
        main = Main()
        gate = threading.Event()
        original = main.start_turn
        def slow():
            gate.wait(5)
            return original()
        main.start_turn = slow
        self.make(main=main, tail_seconds=0)
        self.assertEqual(self.turn.on_button(), ButtonAction.START)
        self.wait_for(lambda: self.turn.state == TurnState.STARTING)
        self.assertEqual(self.turn.on_button_released(), ButtonAction.END)
        gate.set()
        self.wait_idle()
        self.assertEqual(self.ui.events[-1][0], "over")

    def test_the_release_of_a_press_that_cancelled_does_not_end_the_next_turn(self):
        self.make()
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 8); self.turn.on_button_released(); self.wait_idle()
        # The press that skips or cancels is not the one that started the turn: its release means nothing.
        self.assertEqual(self.turn.on_button_released(), ButtonAction.IGNORED)


class ReleaseFeedbackTests(Case):
    """ The release is shown at once, and a press after it cancels, even if the network blocks the worker. """

    def stalled_main(self):
        main, entered = Main(), threading.Event()
        def stalled(turn_id, seq, data):
            main.calls.append(("audio", seq))
            entered.set()
            main.released.wait(5)              # a link that does not answer: cancel frees it
            return {"status": "error", "error": "timeout"}
        main.send_audio = stalled
        return main, entered

    def test_the_release_is_shown_before_the_worker_does_anything(self):
        main, entered = self.stalled_main()
        self.make(main=main)
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 8)
        self.wait_for(entered.is_set)          # the worker is stuck in the chunk
        self.assertEqual(self.turn.on_button_released(), ButtonAction.END)
        self.assertEqual(self.ui.events[-1], "audio_ended")
        self.assertNotIn("processing", self.ui.events)
        main.released.set(); self.wait_idle()

    def test_a_release_that_means_nothing_shows_nothing(self):
        self.make()
        self.assertEqual(self.turn.on_button_released(), ButtonAction.IGNORED)
        self.assertNotIn("audio_ended", self.ui.events)

    def test_a_failing_screen_does_not_break_the_release(self):
        self.make(ui=Ui())
        def boom(): raise RuntimeError("screen")
        self.ui.turn_audio_ended = boom
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 8)
        self.assertEqual(self.turn.on_button_released(), ButtonAction.END)
        self.wait_idle()
        self.assertEqual(self.ui.events[-1], ("over", "finished", False))

    def test_a_press_after_the_release_cancels_while_the_network_blocks(self):
        main, entered = self.stalled_main()
        self.make(main=main)
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 8)
        self.wait_for(entered.is_set)
        self.turn.on_button_released()
        self.assertEqual(self.turn.on_button(), ButtonAction.CANCEL)
        self.wait_idle()
        self.assertIn(("cancel", "t_1"), main.calls)
        self.assertEqual(self.ui.events[-1], ("over", "cancelled", False))
        self.assertFalse(any(e[0] == "failed" for e in self.ui.events if isinstance(e, tuple)))

    def test_a_press_before_the_release_is_still_a_bounce(self):
        main, entered = self.stalled_main()
        self.make(main=main)
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 8)
        self.wait_for(entered.is_set)
        self.assertEqual(self.turn.on_button(), ButtonAction.IGNORED)
        self.turn.on_button_released()
        main.released.set(); self.wait_idle()


class ReleaseSafetyNetTests(Case):

    def test_a_lost_release_does_not_leave_the_turn_hanging(self):
        held, now = [True], [0.0]
        self.make(is_held=lambda: held[0], tail_seconds=0, clock=lambda: now[0], release_grace_seconds=1.0)
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 8)
        held[0] = False                       # the pin says released, the event never came
        time.sleep(0.2)                       # the worker reads the pin: it is not believed yet
        self.assertEqual(self.turn.state, TurnState.STREAMING)
        now[0] += 1.5                         # and the pin stays up
        self.wait_idle()
        self.assertEqual(self.ui.events[-1], ("over", "finished", False))
        self.assertTrue(any("release did not arrive" in line for line in self.turn._log.lines))

    def test_the_release_event_that_comes_a_moment_later_is_the_normal_end(self):
        held, now = [True], [0.0]
        self.make(is_held=lambda: held[0], tail_seconds=0, clock=lambda: now[0], release_grace_seconds=1.0)
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 8)
        held[0] = False
        time.sleep(0.2)
        self.turn.on_button_released()        # the debounced event, within the grace
        now[0] += 0.05
        self.wait_idle()
        self.assertFalse(any("release did not arrive" in line for line in self.turn._log.lines))

    def test_a_pin_that_comes_back_up_within_the_grace_does_not_end_the_audio(self):
        held, now = [True], [0.0]
        self.make(is_held=lambda: held[0], tail_seconds=0, clock=lambda: now[0], release_grace_seconds=1.0)
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 8)
        held[0] = False; time.sleep(0.2)      # a bounce
        now[0] += 0.5
        held[0] = True; time.sleep(0.2)
        now[0] += 5.0                         # long after: the not-held time started again from zero
        time.sleep(0.2)
        self.assertEqual(self.turn.state, TurnState.STREAMING)
        self.turn.on_button_released(); now[0] += 1; self.wait_idle()

    def test_while_the_button_is_held_the_audio_goes_on(self):
        self.make(is_held=lambda: True)
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 8)
        self.wait_for(lambda: len(self.main.sent) == 1)
        self.assertEqual(self.turn.state, TurnState.STREAMING)
        self.turn.on_button_released(); self.wait_idle()

    def test_the_audio_has_a_limit(self):
        now = [0.0]
        self.make(clock=lambda: now[0], max_seconds=120, tail_seconds=0)
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 8)
        now[0] = 121.0
        self.wait_idle()
        self.assertTrue(any("limit of 120s" in line for line in self.turn._log.lines))

    def test_zero_is_no_limit(self):
        now = [0.0]
        self.make(clock=lambda: now[0], max_seconds=0)
        self.press_and_wait_streaming()
        now[0] = 100000.0
        time.sleep(0.2)
        self.assertEqual(self.turn.state, TurnState.STREAMING)
        self.turn.feed(b"x" * 8); self.turn.on_button_released()
        now[0] += 1
        self.wait_idle()

    def test_a_button_that_cannot_be_read_does_not_end_the_audio(self):
        def broken(): raise RuntimeError("no pin")
        self.make(is_held=broken)
        self.press_and_wait_streaming()
        time.sleep(0.2)
        self.assertEqual(self.turn.state, TurnState.STREAMING)
        self.turn.feed(b"x" * 8); self.turn.on_button_released(); self.wait_idle()


class ButtonTests(Case):

    def test_a_press_while_starting_is_ignored(self):
        main = Main()
        gate = threading.Event()
        original = main.start_turn
        def slow():
            gate.wait(5)
            return original()
        main.start_turn = slow
        self.make(main=main)
        self.assertEqual(self.turn.on_button(), ButtonAction.START)
        self.wait_for(lambda: self.turn.state == TurnState.STARTING)
        self.assertEqual(self.turn.on_button(), ButtonAction.IGNORED)
        gate.set()
        self.wait_for(lambda: self.turn.state == TurnState.STREAMING)
        self.turn.feed(b"x" * 8); self.turn.on_button_released(); self.wait_idle()

    def test_a_press_while_transcribing_cancels_and_frees_main_at_once(self):
        main = Main()
        main.blocks["end"] = threading.Event()
        self.make(main=main)
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 8); self.turn.on_button_released()
        self.wait_for(main.blocks["end"].is_set)
        self.assertEqual(self.turn.state, TurnState.TRANSCRIBING)
        self.assertEqual(self.turn.on_button(), ButtonAction.CANCEL)
        self.wait_idle()
        self.assertIn(("cancel", "t_1"), main.calls)
        self.assertNotIn("answer", main.calls)
        # No answer, and no error either: the user asked for it.
        self.assertEqual(self.ui.events[-1], ("over", "cancelled", False))
        self.assertFalse(any(e[0] in ("failed", "answered") for e in self.ui.events if isinstance(e, tuple)))

    def test_a_press_while_the_chatbot_thinks_cancels_the_answer(self):
        main = Main()
        main.blocks["answer"] = threading.Event()
        self.make(main=main)
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 8); self.turn.on_button_released()
        self.wait_for(main.blocks["answer"].is_set)
        self.assertEqual(self.turn.state, TurnState.ANSWERING)
        self.assertEqual(self.turn.on_button(), ButtonAction.CANCEL)
        self.wait_idle()
        self.assertEqual(self.ui.events[-1], ("over", "cancelled", False))
        self.assertFalse(any(isinstance(e, tuple) and e[0] == "answered" for e in self.ui.events))

    def test_a_press_while_speaking_skips_the_speech_and_the_turn_goes_on(self):
        ui = Ui()
        release = threading.Event()
        original = ui.turn_answered
        def speaking(question, answer):
            ui.events.append("speaking")
            release.wait(5)
            return original(question, answer)
        ui.turn_answered = speaking
        self.make(ui=ui)
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 8); self.turn.on_button_released()
        self.wait_for(lambda: "speaking" in ui.events)
        self.assertEqual(self.turn.state, TurnState.SPEAKING)
        self.assertEqual(self.turn.on_button(), ButtonAction.SKIP_SPEECH)
        self.assertEqual(ui.skips, 1)
        release.set()
        self.wait_idle()
        self.assertEqual(ui.events[-1], ("over", "finished", False))

    def test_a_press_in_the_hold_time_is_a_normal_new_turn(self):
        self.make()
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 8); self.turn.on_button_released()
        self.wait_idle()
        self.assertEqual(self.turn.on_button(), ButtonAction.START)
        self.wait_for(lambda: self.turn.state == TurnState.STREAMING)
        self.turn.feed(b"x" * 8); self.turn.on_button_released(); self.wait_idle()


class FailureTests(Case):

    def kinds(self):
        return [e[1] for e in self.ui.events if isinstance(e, tuple) and e[0] == "failed"]

    def test_busy(self):
        busy = {"status": "busy", "reason": "local_speech", "retry_after_seconds": 2}
        self.make(main=Main(start=busy))
        self.turn.on_button(); self.wait_idle()
        self.assertEqual(self.kinds(), ["busy"])
        self.assertEqual(self.ui.events[-1], ("over", "failed", False))
        self.assertFalse(any(c[0] == "cancel" for c in self.main.calls if isinstance(c, tuple)))   # nothing was granted

    def test_the_errors_of_main_are_told_by_name(self):
        for error in ("unauthorized", "no_credentials"):
            self.make(main=Main(start={"status": "error", "error": error}))
            self.turn.on_button(); self.wait_idle()
            self.assertEqual(self.kinds(), [error])

    def test_a_link_that_is_down_is_told_at_the_press_and_failed_at_the_release_if_it_does_not_come_back(self):
        for error in ("unreachable", "timeout"):
            self.make(main=Main(start={"status": "error", "error": error}), start_retry_seconds=0.01)
            self.turn.on_button()
            self.wait_for(lambda: ("connection_lost", error) in self.ui.events)
            self.assertNotIn(("failed", error), self.ui.events)     # not yet: the user holds the button and it is asked again
            self.wait_for(lambda: self.main.calls.count("start") >= 3)
            self.turn.on_button_released(); self.wait_idle()
            self.assertEqual(self.kinds(), [error])
            self.assertEqual(self.ui.events.count(("connection_lost", error)), 1)    # told once, not at every attempt
            self.assertEqual(self.ui.events[-1], ("over", "failed", False))

    def test_a_link_that_comes_back_while_the_button_is_held_goes_on_with_the_turn(self):
        down = {"status": "error", "error": "timeout"}
        granted = {"status": "ok", "turn_id": "t_1", "audio": {"sample_rate": 16000, "chunk_bytes": CHUNK}}
        self.make(main=Main(start=[down, down, granted]), start_retry_seconds=0.01, connected_seconds=0.01)
        self.turn.on_button()
        self.wait_for(lambda: self.turn.state == TurnState.STREAMING)
        self.assertEqual(self.ui.events[:4], ["starting", ("connection_lost", "timeout"), "connection_back", "started"])
        self.assertEqual(self.main.calls[:3], ["start", "start", "start"])
        self.turn.feed(b"x" * 8); self.turn.on_button_released(); self.wait_idle()
        self.assertEqual(self.ui.events[-1], ("over", "finished", False))

    def test_what_main_says_ends_the_wait_even_if_the_button_is_held(self):
        busy = {"status": "busy", "reason": "local_speech", "retry_after_seconds": 2}
        self.make(main=Main(start=[{"status": "error", "error": "unreachable"}, busy]), start_retry_seconds=0.01)
        self.turn.on_button(); self.wait_idle()
        self.assertEqual(self.kinds(), ["busy"])

    def test_a_cancel_ends_the_wait_without_telling_a_failure(self):
        self.make(main=Main(start={"status": "error", "error": "unreachable"}), start_retry_seconds=0.01)
        self.turn.on_button()
        self.wait_for(lambda: ("connection_lost", "unreachable") in self.ui.events)
        with self.turn._lock:
            self.turn._cancel_requested = True
        self.turn._wakeup.set()
        self.wait_idle()
        self.assertEqual(self.ui.events[-1], ("over", "cancelled", False))
        self.assertEqual(self.kinds(), [])

    def test_a_pin_that_reads_up_without_a_release_event_ends_the_wait(self):
        held = [True]
        self.make(main=Main(start={"status": "error", "error": "timeout"}), start_retry_seconds=0.01,
                  is_held=lambda: held[0], release_grace_seconds=0.02)
        self.turn.on_button()
        self.wait_for(lambda: ("connection_lost", "timeout") in self.ui.events)
        held[0] = False
        self.wait_idle()
        self.assertEqual(self.kinds(), ["timeout"])

    def test_a_press_that_was_already_released_when_the_link_failed_fails_at_once(self):
        # A quick tap: nobody holds the button, so there is nothing to wait for.
        class TapMain(Main):
            def start_turn(inner):
                self.turn.on_button_released()
                return super().start_turn()
        self.make(main=TapMain(start={"status": "error", "error": "unreachable"}), start_retry_seconds=0.01)
        self.turn.on_button(); self.wait_idle()
        self.assertEqual(self.kinds(), ["unreachable"])
        self.assertNotIn(("connection_lost", "unreachable"), self.ui.events)

    def test_a_format_mismatch_is_refused_and_given_back(self):
        self.make(main=Main(start={"status": "ok", "turn_id": "t_1", "audio": {"sample_rate": 44100, "chunk_bytes": 8}}))
        self.turn.on_button(); self.wait_idle()
        self.assertEqual(self.kinds(), ["format_mismatch"])
        self.assertIn(("cancel", "t_1"), self.main.calls)

    def test_nothing_heard_when_no_audio_was_recorded(self):
        self.make()
        self.press_and_wait_streaming()
        self.turn.on_button_released(); self.wait_idle()
        self.assertEqual(self.kinds(), ["nothing_heard"])
        self.assertIn(("cancel", "t_1"), self.main.calls)
        self.assertNotIn("processing", self.ui.events)

    def test_nothing_understood_by_main(self):
        self.make(main=Main(end={"status": "empty"}))
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 8); self.turn.on_button_released(); self.wait_idle()
        self.assertEqual(self.kinds(), ["nothing_heard"])
        self.assertNotIn("answer", self.main.calls)

    def test_a_failure_sending_audio_gives_the_turn_back(self):
        self.make(main=Main(audio={"status": "error", "error": "turn_gap"}))
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 8)
        self.wait_idle()
        self.assertEqual(self.kinds(), ["turn_gap"])
        self.assertIn(("cancel", "t_1"), self.main.calls)

    def test_a_network_too_slow_for_the_audio_cancels_the_turn(self):
        main = Main()
        gate = threading.Event()
        original = main.send_audio
        arrived = threading.Event()
        def slow(turn_id, seq, data):
            arrived.set()
            gate.wait(5)
            return original(turn_id, seq, data)
        main.send_audio = slow
        self.make(main=main, queue_seconds=0.0005)   # 16 bytes may wait
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 8)          # the worker takes it and blocks sending
        self.wait_for(arrived.is_set)
        for _ in range(4):
            self.turn.feed(b"y" * 8)      # more than fits
        gate.set()
        self.wait_idle()
        self.assertEqual(self.kinds(), ["network_slow"])
        self.assertIn(("cancel", "t_1"), main.calls)

    def test_transcription_and_answer_errors(self):
        for name, reply in (("end", {"status": "error", "error": "transcription_timeout"}),
                            ("answer", {"status": "error", "error": "chatbot_error"})):
            self.make(main=Main(**{name: reply}))
            self.press_and_wait_streaming()
            self.turn.feed(b"x" * 8); self.turn.on_button_released(); self.wait_idle()
            self.assertEqual(self.kinds(), [reply["error"]])
            self.assertIn(("cancel", "t_1"), self.main.calls)

    def test_an_unexpected_exception_does_not_leave_the_client_stuck(self):
        main = Main()
        def boom(turn_id, last_seq): raise RuntimeError("boom")
        main.end_turn = boom
        self.make(main=main)
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 8); self.turn.on_button_released(); self.wait_idle()
        self.assertEqual(self.kinds(), ["internal_error"])
        self.assertIn(("cancel", "t_1"), main.calls)

    def test_a_screen_that_fails_does_not_stop_the_turn_from_finishing(self):
        ui = Ui()
        def broken(text): raise RuntimeError("screen")
        ui.turn_partial = broken
        self.make(ui=ui, main=Main(audio={"status": "ok", "partial": "hi"}))
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 8); self.turn.on_button_released(); self.wait_idle()
        self.assertEqual(ui.events[-1], ("over", "finished", False))


class ExitTests(Case):

    def test_a_text_that_asks_to_exit_is_not_sent_to_the_chatbot(self):
        self.make(main=Main(end={"status": "ok", "transcription": "exit"}), ui=Ui(exit_words=("exit",)))
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 8); self.turn.on_button_released(); self.wait_idle()
        self.assertNotIn("answer", self.main.calls)
        self.assertIn(("cancel", "t_1"), self.main.calls)
        self.assertEqual(self.ui.events[-2:], [("goodbye", "exit"), ("over", "exit", True)])


class CloseTests(Case):

    def test_close_without_a_turn_does_nothing(self):
        self.make()
        self.turn.close()
        self.assertEqual(self.main.calls, [])

    def test_close_cancels_a_turn_in_course(self):
        self.make()
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 8)
        self.turn.close()
        self.assertEqual(self.turn.state, TurnState.IDLE)
        self.assertIn(("cancel", "t_1"), self.main.calls)
        self.assertEqual(self.ui.events[-1], ("over", "cancelled", False))
        self.assertNotIn("failed", [e[0] for e in self.ui.events if isinstance(e, tuple)])

    def test_close_frees_a_turn_that_waits_for_main(self):
        main = Main()
        main.blocks["end"] = threading.Event()
        self.make(main=main)
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 8); self.turn.on_button_released()
        self.wait_for(main.blocks["end"].is_set)
        self.turn.close()
        self.assertEqual(self.turn.state, TurnState.IDLE)
        self.assertIn(("cancel", "t_1"), main.calls)


class BatchingTests(Case):
    """ What waited during a slow call goes in one bigger chunk (whole chunks of Main's size), under one seq. """

    class SlowFirstMain(Main):
        """ The first chunk takes as long as the test wants (`arrived` tells it is in, `go` lets it return). """
        def __init__(self):
            super().__init__()
            self.arrived, self.go = threading.Event(), threading.Event()
        def send_audio(self, turn_id, seq, data):
            if seq == 0:
                self.arrived.set()
                self.go.wait(5)
            return super().send_audio(turn_id, seq, data)

    def slow_first_turn(self, backlog: bytes, **kwargs):
        main = self.SlowFirstMain()
        self.make(main=main, **kwargs)
        self.press_and_wait_streaming()
        self.turn.feed(b"0" * CHUNK)
        self.assertTrue(main.arrived.wait(3))
        self.turn.feed(backlog)             # waits while the first call takes its time
        main.go.set()
        self.wait_for(lambda: len(main.sent) >= 2)
        self.turn.on_button_released()
        self.wait_idle()
        return main

    def test_the_backlog_goes_in_bigger_chunks_up_to_the_limit_and_nothing_is_lost(self):
        backlog = b"".join(bytes([65 + i]) * CHUNK for i in range(5))      # 5 chunks wait
        main = self.slow_first_turn(backlog, batch_seconds=12 / 16000)     # at most 12 samples = 24 bytes = 3 chunks per call
        self.assertEqual([len(data) for data in main.sent], [8, 24, 16])
        self.assertEqual(b"".join(main.sent), b"0" * CHUNK + backlog)
        self.assertEqual(main.calls, ["start", ("audio", 0), ("audio", 1), ("audio", 2), ("end", 2), "answer"])

    def test_without_batching_it_is_one_chunk_per_call_as_always(self):
        main = self.slow_first_turn(b"x" * (CHUNK * 3), batch_seconds=0)
        self.assertEqual([len(data) for data in main.sent], [8, 8, 8, 8])

    def test_with_nothing_waiting_a_chunk_goes_alone(self):
        self.make(batch_seconds=1.5)
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * CHUNK)
        self.wait_for(lambda: len(self.main.sent) == 1)
        self.turn.on_button_released()
        self.wait_idle()
        self.assertEqual([len(data) for data in self.main.sent], [8])

    def test_a_chunk_is_whole_chunks_of_mains_size_and_never_over_what_main_takes(self):
        turn = ClientTurn(Main(), Ui(), sample_rate=16000, logger=Log(), batch_seconds=100)
        self.assertEqual(turn._next_chunk_size(10 ** 6, 4000), 4000 * 16)      # 64000 bytes: under the 64 KiB of Main
        self.assertEqual(turn._next_chunk_size(4000 * 3 + 100, 4000), 4000 * 3)
        self.assertEqual(turn._next_chunk_size(4000, 4000), 4000)
        off = ClientTurn(Main(), Ui(), sample_rate=16000, logger=Log(), batch_seconds=0)
        self.assertEqual(off._next_chunk_size(10 ** 6, 4000), 4000)

    def test_a_chunk_asked_bigger_than_the_batch_still_goes_whole(self):
        turn = ClientTurn(Main(), Ui(), sample_rate=16000, logger=Log(), batch_seconds=0.01)    # 320 bytes
        self.assertEqual(turn._next_chunk_size(9000, 4000), 4000)


class VoiceTests(Case):
    """ The turn that the listener starts: the audio is kept from the first word, no button ends it, silence is not an error. """

    DOWN = {"status": "error", "error": "unreachable"}

    def speak_and_wait_streaming(self, pre=(b"p" * 6,)):
        self.assertEqual(self.turn.speech_started(list(pre)), ButtonAction.START)
        self.wait_for(lambda: self.turn.state == TurnState.STREAMING)

    def test_the_whole_turn_by_voice(self):
        self.make()
        self.speak_and_wait_streaming()
        self.turn.feed(b"b" * 6)
        self.assertEqual(self.turn.speech_ended(), ButtonAction.END)
        self.wait_idle()
        self.assertEqual(self.main.sent, [b"ppppppbb", b"bbbb"])
        self.assertEqual(self.main.calls, ["start", ("audio", 0), ("audio", 1), ("end", 1), "answer"])
        self.assertEqual(self.ui.events, ["starting", "started", "audio_ended", "processing", ("transcribed", "what time is it"),
                                          ("answered", "what time is it", "It is ten."), ("over", "finished", False)])

    def test_the_audio_is_kept_while_the_turn_is_still_being_asked_and_the_end_is_remembered(self):
        class SlowStart(Main):
            def __init__(self): super().__init__(); self.asked, self.go = threading.Event(), threading.Event()
            def start_turn(self): self.asked.set(); self.go.wait(5); return super().start_turn()

        main = SlowStart()
        self.make(main=main)
        self.turn.speech_started([b"a" * 8])
        self.assertTrue(main.asked.wait(3))
        self.turn.feed(b"b" * 8)
        self.assertEqual(self.turn.speech_ended(), ButtonAction.END)       # before Main answered the start
        main.go.set()
        self.wait_idle()
        self.assertEqual(b"".join(main.sent), b"a" * 8 + b"b" * 8)
        self.assertEqual(self.ui.events[-1], ("over", "finished", False))

    def test_no_tail_is_waited_by_voice(self):
        self.make(tail_seconds=30)
        self.speak_and_wait_streaming()
        self.turn.speech_ended()
        self.wait_idle()                                                    # the wait_for gives 3 s: a tail of 30 s would fail
        self.assertEqual(self.ui.events[-1], ("over", "finished", False))

    def test_the_button_pin_does_not_end_a_voice_turn(self):
        self.make(is_held=lambda: False, release_grace_seconds=0)
        self.speak_and_wait_streaming()
        time.sleep(0.2)
        self.assertEqual(self.turn.state, TurnState.STREAMING)
        self.turn.speech_ended()
        self.wait_idle()

    def test_the_limit_of_the_audio_still_ends_a_voice_turn(self):
        self.make(max_seconds=0.05)
        self.speak_and_wait_streaming()
        self.wait_idle()
        self.assertEqual(self.ui.events[-1], ("over", "finished", False))

    def test_a_press_while_speaking_cancels_the_turn_quietly(self):
        self.make()
        self.speak_and_wait_streaming()
        self.assertEqual(self.turn.on_button(), ButtonAction.CANCEL)
        self.wait_idle()
        self.assertIn(("cancel", "t_1"), self.main.calls)
        self.assertEqual(self.ui.events[-1], ("over", "cancelled", False))
        self.assertFalse(any(isinstance(e, tuple) and e[0] == "failed" for e in self.ui.events))

    def test_nothing_heard_is_not_an_error_by_voice(self):
        self.make(main=Main(end={"status": "empty"}))
        self.speak_and_wait_streaming()
        self.turn.speech_ended()
        self.wait_idle()
        self.assertEqual(self.ui.events[-2:], ["empty", ("over", "empty", False)])
        self.assertFalse(any(isinstance(e, tuple) and e[0] == "failed" for e in self.ui.events))
        self.assertNotIn("answer", self.main.calls)
        self.assertFalse(any(c[0] == "cancel" for c in self.main.calls if isinstance(c, tuple)))   # Main is free already

    def test_nothing_heard_is_still_told_to_the_user_who_pressed_the_button(self):
        self.make(main=Main(end={"status": "empty"}))
        self.press_and_wait_streaming()
        self.turn.feed(b"x" * 8); self.turn.on_button_released()
        self.wait_idle()
        self.assertIn(("failed", "nothing_heard"), self.ui.events)
        self.assertNotIn("empty", self.ui.events)

    def test_speech_while_a_turn_is_in_course_is_ignored(self):
        self.make()
        self.speak_and_wait_streaming()
        self.assertEqual(self.turn.speech_started([b"x" * 8]), ButtonAction.IGNORED)
        self.turn.speech_ended()
        self.wait_idle()
        self.assertEqual(self.main.calls.count("start"), 1)

    def test_the_end_of_a_speech_means_nothing_to_a_turn_that_the_button_started(self):
        self.make()
        self.press_and_wait_streaming()
        self.assertEqual(self.turn.speech_ended(), ButtonAction.IGNORED)
        self.assertEqual(self.turn.state, TurnState.STREAMING)
        self.turn.on_button_released(); self.wait_idle()

    def test_the_end_of_a_speech_when_idle_is_ignored(self):
        self.make()
        self.assertEqual(self.turn.speech_ended(), ButtonAction.IGNORED)

    def test_a_link_that_is_down_is_told_at_once_and_asked_again_while_the_user_speaks(self):
        self.make(main=Main(start=[self.DOWN] * 3 + [{"status": "ok", "turn_id": "t_1", "audio": {"sample_rate": 16000, "chunk_bytes": CHUNK}}]),
                  start_retry_seconds=0.01, connected_seconds=0)
        self.turn.speech_started([b"a" * 8])
        self.wait_for(lambda: "connection_back" in self.ui.events)
        self.assertEqual(self.ui.events.count(("connection_lost", "unreachable")), 1)
        self.turn.speech_ended()
        self.wait_idle()
        self.assertEqual(self.main.sent[0], b"a" * 8)                       # what was said while the link was down was kept

    def test_if_the_speech_ends_while_the_link_is_down_it_is_still_asked_as_a_last_try_and_goes_through(self):
        granted = {"status": "ok", "turn_id": "t_1", "audio": {"sample_rate": 16000, "chunk_bytes": CHUNK}}
        self.make(main=Main(start=[self.DOWN] * 3 + [granted]), start_retry_seconds=0.01, connected_seconds=0, speech_retry_seconds=5)
        self.turn.speech_started([b"a" * 8])
        self.wait_for(lambda: ("connection_lost", "unreachable") in self.ui.events)
        self.turn.speech_ended()
        self.wait_idle()
        self.assertEqual(self.ui.events[-1], ("over", "finished", False))
        self.assertEqual(self.main.sent[0], b"a" * 8)
        self.assertFalse(any(isinstance(e, tuple) and e[0] == "failed" for e in self.ui.events))

    def test_the_last_try_asks_even_if_the_speech_ended_before_the_first_answer_of_main(self):
        granted = {"status": "ok", "turn_id": "t_1", "audio": {"sample_rate": 16000, "chunk_bytes": CHUNK}}
        self.make(main=Main(start=[self.DOWN, granted]), start_retry_seconds=0.01, connected_seconds=0, speech_retry_seconds=5)
        self.turn.speech_started([b"a" * 8])
        self.turn.speech_ended()                                            # a short word: it ends before the start fails
        self.wait_idle()
        self.assertEqual(self.ui.events[-1], ("over", "finished", False))

    def test_if_the_link_does_not_come_back_the_last_try_ends_and_the_turn_fails(self):
        self.make(main=Main(start=[self.DOWN] * 500), start_retry_seconds=0.01, speech_retry_seconds=0.1)
        self.turn.speech_started([b"a" * 8])
        self.wait_for(lambda: ("connection_lost", "unreachable") in self.ui.events)
        self.turn.speech_ended()
        self.wait_idle()
        self.assertIn(("failed", "unreachable"), self.ui.events)
        self.assertEqual(self.main.sent, [])

    def test_a_press_ends_the_last_try(self):
        self.make(main=Main(start=[self.DOWN] * 500), start_retry_seconds=0.01, speech_retry_seconds=30)
        self.turn.speech_started([b"a" * 8])
        self.wait_for(lambda: ("connection_lost", "unreachable") in self.ui.events)
        self.turn.speech_ended()
        self.assertEqual(self.turn.on_button(), ButtonAction.CANCEL)
        self.wait_idle()
        self.assertEqual(self.ui.events[-1], ("over", "cancelled", False))

    def test_without_a_last_try_the_turn_fails_at_the_end_of_the_speech_as_with_the_button(self):
        self.make(main=Main(start=[self.DOWN] * 50), start_retry_seconds=0.01, speech_retry_seconds=0)
        self.turn.speech_started([b"a" * 8])
        self.wait_for(lambda: ("connection_lost", "unreachable") in self.ui.events)
        self.turn.speech_ended()
        self.wait_idle()
        self.assertIn(("failed", "unreachable"), self.ui.events)
        self.assertEqual(self.main.sent, [])

    def test_if_the_audio_fills_the_queue_while_the_link_is_down_the_turn_fails_as_too_slow(self):
        self.make(main=Main(start=[self.DOWN] * 500), start_retry_seconds=0.01, queue_seconds=0.0005)    # 16 bytes
        self.turn.speech_started([b"a" * 10])
        self.wait_for(lambda: ("connection_lost", "unreachable") in self.ui.events)
        self.turn.feed(b"b" * 10)
        self.wait_idle()
        self.assertIn(("failed", "network_slow"), self.ui.events)


if __name__ == "__main__":
    unittest.main()
