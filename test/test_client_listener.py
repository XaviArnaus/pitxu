"""The listener of the Client (VAD): the callback only queues, the worker cuts, feeds the VAD and calls back (fake VAD, no hardware)."""
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

from pitxu.lib.core.client_listener import ClientListener

CHUNK_SAMPLES = 4          # the VAD takes chunks of 4 samples = 8 bytes in these tests


class Kind:
    def __init__(self, name): self.name = name


class Event:
    def __init__(self, kind, level=0.0, chunk=None, pre_buffer=None):
        self.type, self.rms_level, self.chunk, self.pre_buffer = Kind(kind), level, chunk, pre_buffer


class FakeVad:
    """ Gives, for each chunk fed, the events scripted for it (in order), and remembers what it got. """
    threshold = 0.7
    current_level = 0.1

    def __init__(self, script=()):
        self.script, self.chunks, self.resets = list(script), [], 0

    def feed(self, chunk):
        self.chunks.append(chunk)
        return self.script.pop(0) if self.script else []

    def reset(self):
        self.resets += 1


class Log:
    def __init__(self): self.lines = []
    def debug(self, m): self.lines.append(("debug", m))
    def info(self, m): self.lines.append(("info", m))
    def warning(self, m): self.lines.append(("warning", m))
    error = warning
    def text(self, level=None): return "\n".join(m for l, m in self.lines if level in (None, l))


class Case(unittest.TestCase):

    def make(self, script=(), **kwargs):
        self.told, self.vad, self.log = [], FakeVad(script), Log()
        kwargs.setdefault("queue_blocks", 100)
        self.listener = ClientListener(
            on_speech_start=lambda pre: self.told.append(("start", pre)), on_audio=lambda chunk: self.told.append(("audio", chunk)),
            on_speech_end=lambda: self.told.append(("end",)), chunk_samples=CHUNK_SAMPLES, logger=self.log,
            vad_factory=lambda *settings: self.vad, **kwargs)
        return self.listener

    def work(self):
        """ What the worker does, in the test thread: takes everything that waits and handles it. """
        import queue
        while True:
            try:
                item = self.listener._queue.get_nowait()
            except queue.Empty:
                return
            self.listener._handle(*item)


class WindowTests(Case):

    def test_a_closed_window_hears_nothing(self):
        self.make()
        self.listener.feed(b"x" * 16)
        self.work()
        self.assertEqual(self.vad.chunks, [])
        self.assertFalse(self.listener.is_listening)

    def test_the_blocks_are_cut_to_the_size_the_vad_takes(self):
        self.make()
        self.listener.listen()
        for block in (b"a" * 6, b"b" * 6, b"c" * 6):          # 18 bytes: two chunks of 8 and 2 waiting
            self.listener.feed(block)
        self.work()
        self.assertEqual(self.vad.chunks, [b"aaaaaabb", b"bbbbcccc"])

    def test_listening_again_forgets_the_leftovers_and_resets_the_vad(self):
        self.make()
        self.listener.listen(); self.listener.feed(b"a" * 14); self.work()      # one chunk (the VAD exists now) and 6 bytes waiting
        resets, chunks = self.vad.resets, len(self.vad.chunks)
        self.listener.listen(); self.listener.feed(b"b" * 2); self.work()
        self.assertEqual(len(self.vad.chunks), chunks)         # the 6 bytes of before did not join the new 2
        self.assertEqual(self.vad.resets, resets + 1)

    def test_the_audio_of_a_window_that_is_over_never_reaches_the_vad(self):
        self.make()
        self.listener.listen()
        self.listener.feed(b"o" * 8)                           # waits: the worker is late
        self.listener.mute()
        self.listener.listen()
        self.listener.feed(b"n" * 8)
        self.work()
        self.assertEqual(self.vad.chunks, [b"nnnnnnnn"])

    def test_muting_throws_away_what_is_fed_after_it(self):
        self.make()
        self.listener.listen(); self.listener.mute()
        self.listener.feed(b"x" * 8)
        self.work()
        self.assertEqual(self.vad.chunks, [])


class EventTests(Case):

    def feed_chunks(self, count):
        self.listener.listen()
        for _ in range(count):
            self.listener.feed(b"z" * 8)
        self.work()

    def test_a_speech_is_told_in_order_with_its_pre_buffer(self):
        self.make([[Event("SPEECH_START", 0.8, pre_buffer=[b"p1", b"p2"]), Event("AUDIO", 0.9, chunk=b"c0")],
                   [Event("AUDIO", 0.6, chunk=b"c1")],
                   [Event("SPEECH_END", 0.1)]])
        self.feed_chunks(3)
        self.assertEqual(self.told, [("start", [b"p1", b"p2"]), ("audio", b"c0"), ("audio", b"c1"), ("end",)])

    def test_the_end_is_logged_with_what_it_took_and_its_peak(self):
        now = [0.0]
        self.make([[Event("SPEECH_START", 0.8, pre_buffer=[])], [Event("AUDIO", 0.95, chunk=b"c")], [Event("SPEECH_END")]],
                  clock=lambda: now[0])
        self.listener.listen()
        for step in range(3):
            now[0] += 1.0
            self.listener.feed(b"z" * 8); self.work()
        self.assertIn("Speech ends (SPEECH_END): 2.0s, peak level 0.95, threshold 0.70", self.log.text("info"))

    def test_the_end_tells_how_long_the_sound_was_below_the_threshold(self):
        # Diagnosis of a speech that is cut: the silence that the VAD waited for must be the release.
        now = [0.0]
        self.make([[Event("SPEECH_START", 0.8, pre_buffer=[])], [Event("AUDIO", 0.95, chunk=b"c")], [], [], [Event("SPEECH_END")]],
                  clock=lambda: now[0])
        self.listener.listen()
        levels = [0.8, 0.9, 0.1, 0.1, 0.1]
        for level in levels:
            now[0] += 1.0
            self.vad.current_level = level
            self.listener.feed(b"z" * 8); self.work()
        # The last block above the threshold (0.7) was the second one, at 2.0 s; the end came at 5.0 s.
        self.assertIn("quiet for 3.0s (release 1.2s)", self.log.text("info"))

    def test_the_level_is_traced_while_a_speech_lasts(self):
        now = [0.0]
        self.make([[Event("SPEECH_START", 0.8, pre_buffer=[])]] + [[] for _ in range(6)], clock=lambda: now[0])
        self.listener.listen()
        for level in (0.8, 0.05, 0.4, 0.02, 0.3, 0.1, 0.2):
            now[0] += 0.25
            self.vad.current_level = level
            self.listener.feed(b"z" * 8); self.work()
        text = self.log.text("debug")
        self.assertIn("Level 0.050 to 0.800 in 3 blocks, threshold 0.700", text)

    def test_the_rise_rate_of_the_threshold_reaches_the_library_only_when_it_is_set(self):
        from unittest import mock
        for rate, expected in ((None, None), (0.0, None), (0.015, 0.015)):
            listener = ClientListener(on_speech_start=lambda pre: None, on_audio=lambda chunk: None, on_speech_end=lambda: None,
                                      chunk_samples=CHUNK_SAMPLES, adapt_up_rate=rate)
            with mock.patch.object(ClientListener, "_rms_vad", return_value="vad") as build:
                listener._vad_factory(*listener._settings)
            self.assertEqual(build.call_args[1], {"adapt_up_rate": expected}, rate)

    def test_the_timeout_of_the_vad_ends_the_speech_too(self):
        self.make([[Event("SPEECH_START", 0.8, pre_buffer=[])], [Event("SPEECH_TIMEOUT")]])
        self.feed_chunks(2)
        self.assertEqual([t[0] for t in self.told], ["start", "end"])

    def test_an_end_or_audio_without_a_start_is_ignored(self):
        self.make([[Event("AUDIO", 0.9, chunk=b"c")], [Event("SPEECH_END")]])
        self.feed_chunks(2)
        self.assertEqual(self.told, [])

    def test_a_callback_that_fails_does_not_stop_the_rest(self):
        self.make([[Event("SPEECH_START", 0.8, pre_buffer=[])], [Event("AUDIO", 0.9, chunk=b"c")]])
        self.listener._on_speech_start = lambda pre: 1 / 0
        self.feed_chunks(2)
        self.assertEqual(self.told, [("audio", b"c")])
        self.assertIn("A listener callback failed", self.log.text("warning"))

    def test_the_window_says_what_it_heard_when_it_closes(self):
        self.make([[Event("SPEECH_START", 0.8, pre_buffer=[])], [Event("SPEECH_END")], []])
        self.feed_chunks(3)
        self.listener.mute(); self.work()
        text = self.log.text("debug")
        self.assertIn("Listening window over", text)
        self.assertIn("3 blocks, 1 speeches, 0 noises ignored, loudest silence 0.10, threshold 0.70", text)


class PeakGateTests(Case):
    """ `min_peak_level`: a sound that never gets loud enough is dropped here, before it costs a call to Main. """

    def feed_chunks(self, count):
        self.listener.listen()
        for _ in range(count):
            self.listener.feed(b"z" * 8)
        self.work()

    def test_a_quiet_sound_that_ends_is_dropped_and_nothing_is_told(self):
        self.make([[Event("SPEECH_START", 0.05, pre_buffer=[b"p"])], [Event("AUDIO", 0.06, chunk=b"c")], [Event("SPEECH_END")]],
                  min_peak_level=0.07)
        self.feed_chunks(3)
        self.assertEqual(self.told, [])
        self.assertIn("Noise ignored (SPEECH_END): 0.0s, peak level 0.06, minimum 0.07", self.log.text("info"))

    def test_a_sound_that_gets_loud_enough_is_told_from_its_start_with_all_that_was_held(self):
        self.make([[Event("SPEECH_START", 0.05, pre_buffer=[b"p1", b"p2"])], [Event("AUDIO", 0.06, chunk=b"c0")],
                   [Event("AUDIO", 0.20, chunk=b"c1")], [Event("AUDIO", 0.10, chunk=b"c2")], [Event("SPEECH_END")]], min_peak_level=0.07)
        self.feed_chunks(5)
        self.assertEqual(self.told, [("start", [b"p1", b"p2"]), ("audio", b"c0"), ("audio", b"c1"), ("audio", b"c2"), ("end",)])

    def test_a_speech_that_starts_loud_is_told_at_once(self):
        self.make([[Event("SPEECH_START", 0.30, pre_buffer=[b"p"])], [Event("AUDIO", 0.04, chunk=b"c")]], min_peak_level=0.07)
        self.feed_chunks(1)
        self.assertEqual(self.told, [("start", [b"p"])])
        self.listener.feed(b"z" * 8); self.work()
        self.assertEqual(self.told[-1], ("audio", b"c"))                     # once told, it goes on even if it gets quieter

    def test_without_a_minimum_everything_is_told_as_before(self):
        self.make([[Event("SPEECH_START", 0.01, pre_buffer=[])], [Event("SPEECH_END")]])
        self.feed_chunks(2)
        self.assertEqual([t[0] for t in self.told], ["start", "end"])

    def test_a_sound_that_goes_on_below_the_minimum_is_dropped_after_a_while_and_its_end_is_silent(self):
        now = [0.0]
        self.make([[Event("SPEECH_START", 0.04, pre_buffer=[])]] + [[Event("AUDIO", 0.05, chunk=b"c")]] * 3 + [[Event("AUDIO", 0.40, chunk=b"loud")], [Event("SPEECH_END")]],
                  min_peak_level=0.07, clock=lambda: now[0])
        self.listener.listen()
        for step in range(6):
            now[0] += 2.0                                                  # the fan goes on for 10 s, and then a loud block comes
            self.listener.feed(b"z" * 8); self.work()
        self.assertEqual(self.told, [])
        self.assertIn("is not speech: dropped", self.log.text("debug"))
        self.assertIn("Noise ignored", self.log.text("info"))

    def test_the_gate_starts_clean_in_every_window(self):
        self.make([[Event("SPEECH_START", 0.04, pre_buffer=[b"p"])]], min_peak_level=0.07)
        self.feed_chunks(1)                                                # a sound is held when the window closes
        self.listener.mute(); self.work()
        self.vad.script = [[Event("SPEECH_START", 0.30, pre_buffer=[b"q"])], [Event("SPEECH_END")]]
        self.listener.listen(); self.listener.feed(b"z" * 8); self.listener.feed(b"z" * 8); self.work()
        self.assertEqual(self.told, [("start", [b"q"]), ("end",)])         # nothing of the held sound came out

    def test_the_window_counts_the_noises_it_ignored(self):
        self.make([[Event("SPEECH_START", 0.05, pre_buffer=[])], [Event("SPEECH_END")]], min_peak_level=0.07)
        self.feed_chunks(2)
        self.listener.mute(); self.work()
        self.assertIn("0 speeches, 1 noises ignored", self.log.text("debug"))


class OverloadTests(Case):

    def test_a_full_queue_drops_the_block_and_never_waits(self):
        self.make(queue_blocks=3)
        self.listener.listen()                                  # the order to start over takes one place
        began = time.monotonic()
        for _ in range(10):
            self.listener.feed(b"x" * 8)
        self.assertLess(time.monotonic() - began, 0.5)
        self.assertEqual(self.listener._dropped, 8)

    def test_the_drops_are_a_warning_when_the_window_closes(self):
        self.make(queue_blocks=3, script=[[]] * 2)
        self.listener.listen(); self.work()
        self.listener.feed(b"x" * 8); self.work()
        self.listener._dropped = 4
        self.listener.mute(); self.work()
        self.assertIn("4 blocks were dropped", self.log.text("warning"))


class EchoTests(Case):
    """ The Client does not hear itself: nothing while the speaker is busy, and a guard after it and after the window opens. """

    def test_nothing_is_heard_while_the_speaker_is_busy_and_for_the_guard_after_it(self):
        now, busy = [0.0], [True]
        self.make(clock=lambda: now[0], should_skip=lambda: busy[0], guard_seconds=0.5)
        self.listener.listen(); self.work()
        self.listener.feed(b"a" * 8); self.work()                 # the speaker is busy
        busy[0] = False; now[0] = 0.3
        self.listener.feed(b"b" * 8); self.work()                 # 0.3 s after: still the echo
        now[0] = 1.0
        self.listener.feed(b"c" * 8); self.work()
        self.assertEqual(self.vad.chunks, [b"cccccccc"])

    def test_the_first_moments_of_a_window_are_not_heard(self):
        now = [0.0]
        self.make(clock=lambda: now[0], guard_seconds=0.4)
        self.listener.listen(); self.work()
        self.listener.feed(b"a" * 8); self.work()
        now[0] = 0.5
        self.listener.feed(b"b" * 8); self.work()
        self.assertEqual(self.vad.chunks, [b"bbbbbbbb"])

    def test_without_a_guard_or_a_speaker_check_everything_is_heard(self):
        self.make()
        self.listener.listen(); self.listener.feed(b"a" * 8); self.work()
        self.assertEqual(self.vad.chunks, [b"aaaaaaaa"])

    def test_a_speaker_check_that_fails_does_not_stop_the_listening(self):
        def broken(): raise RuntimeError("no shared memory")
        self.make(should_skip=broken)
        self.listener.listen(); self.listener.feed(b"a" * 8); self.work()
        self.assertEqual(self.vad.chunks, [b"aaaaaaaa"])
        self.assertIn("The check of the speaker failed", self.log.text("warning"))

    def test_the_half_audio_of_before_the_speaker_does_not_join_what_comes_after(self):
        busy = [False]
        self.make(should_skip=lambda: busy[0], guard_seconds=0)
        self.listener.listen(); self.listener.feed(b"a" * 6); self.work()
        busy[0] = True; self.listener.feed(b"b" * 8); self.work()
        busy[0] = False; self.listener.feed(b"c" * 8); self.work()
        self.assertEqual(self.vad.chunks, [b"cccccccc"])


class ControlTests(Case):

    def test_muting_from_the_worker_with_a_full_queue_does_not_wait(self):
        self.make(queue_blocks=2)
        self.listener.listen()
        self.listener.feed(b"a" * 8)                                # the queue is full: reset + 1 block
        began = time.monotonic()
        self.listener.mute()
        self.assertLess(time.monotonic() - began, 0.5)
        self.assertFalse(self.listener.is_listening)
        self.work()
        self.assertEqual(self.vad.chunks, [])                       # what waited was of the window that closed


class ThreadTests(Case):

    def wait_for(self, condition, timeout=3):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if condition():
                return True
            time.sleep(0.005)
        self.fail(f"Timeout. Told: {self.told}")

    def test_the_worker_does_the_work_and_stops(self):
        self.make([[Event("SPEECH_START", 0.8, pre_buffer=[b"p"])], [Event("SPEECH_END")]])
        self.listener.start()
        try:
            self.listener.listen()
            self.listener.feed(b"a" * 8); self.listener.feed(b"b" * 8)
            self.wait_for(lambda: self.told == [("start", [b"p"]), ("end",)])
            self.assertNotEqual(threading.current_thread().name, ClientListener.THREAD_NAME)
        finally:
            self.listener.stop()
        self.assertFalse(any(t.name == ClientListener.THREAD_NAME for t in threading.enumerate()))
        self.assertFalse(self.listener.is_listening)

    def test_starting_twice_is_one_thread(self):
        self.make()
        self.listener.start(); self.listener.start()
        try:
            self.assertEqual(sum(t.name == ClientListener.THREAD_NAME for t in threading.enumerate()), 1)
        finally:
            self.listener.stop()


class ImportTests(unittest.TestCase):

    def test_the_vad_library_is_imported_only_when_the_vad_is_made(self):
        source = read_file(os.path.join(REPO, "pitxu/lib/core/client_listener.py"))
        self.assertNotRegex(source, r"(?m)^(from|import) rms_vad")
        self.assertIn("    from rms_vad import", source)


if __name__ == "__main__":
    unittest.main()
