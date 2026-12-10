"""A voice that cannot be gathered must not leave the device waiting for ever: the flag goes down and the turn goes on."""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

TTS = "pitxu/lib/text_to_speech/text_to_speech.py"
INTERACTION = "pitxu/lib/interaction/interaction.py"


class Log:
    def __init__(self): self.lines = []
    def warning(self, m): self.lines.append(m)
    debug = info = error = warning


def make_tts(client, mock=False):
    holder = methods_of(TTS, ["get_audio_from_text", "write_audio_to_output_stream"], {
        "time": __import__("time"), "SHARED_SPEECH_INTERRUPT_REQUESTED": 1})()
    holder.flags = []
    holder._xlog = Log()
    holder._log_debug = lambda m: None
    holder._xconfig = types.SimpleNamespace(get=lambda key, default=None: mock if key == "text-to-speech.mock" else default)
    holder._client = client
    holder.DEFAULT_SAMPLERATE = 22050
    holder._last_gathered_audio = None
    holder.set_communication_busy = lambda: holder.flags.append("busy")
    holder.unset_communication_busy = lambda: holder.flags.append("idle")
    holder.write_shared_memory_flag = lambda flag, value: None
    holder.played = []
    holder.set_speaking_busy = lambda: holder.played.append("speaking")
    return holder


class Voice:
    def __init__(self, reply=None, error=None): self.reply, self.error = reply, error
    def synthesize(self, text):
        if self.error:
            raise self.error
        return self.reply


class GatherTests(unittest.TestCase):

    def test_the_flag_goes_down_when_the_voice_fails(self):
        holder = make_tts(Voice(error=ConnectionError("no")))
        with self.assertRaises(ConnectionError):
            holder.get_audio_from_text("hello")
        self.assertEqual(holder.flags, ["busy", "idle"])

    def test_the_flag_goes_down_when_the_voice_arrives(self):
        holder = make_tts(Voice({"audio_bytes": b"\x00\x00", "sample_rate": 22050}))
        holder.get_audio_from_text("hello")
        self.assertEqual((holder.flags, holder._last_gathered_audio), (["busy", "idle"], b"\x00\x00"))

    def test_the_audio_of_an_earlier_answer_is_not_left_for_this_one(self):
        holder = make_tts(Voice(error=ConnectionError("no")))
        holder._last_gathered_audio = b"old audio"
        with self.assertRaises(ConnectionError):
            holder.get_audio_from_text("hello")
        self.assertEqual(holder._last_gathered_audio, b"")

    def test_without_audio_nothing_is_played(self):
        for audio in (None, b""):
            holder = make_tts(Voice())
            holder._last_gathered_audio = audio
            holder.write_audio_to_output_stream()
            self.assertEqual(holder.played, [])
            self.assertTrue(any("no audio" in line for line in holder._xlog.lines))


class Memory:
    """ A shared memory whose flags never change: a lost flag. """
    def __init__(self, busy_ok=True, idle_ok=True): self.busy_ok, self.idle_ok, self.calls = busy_ok, idle_ok, []
    def wait_for_busy_process_to_be_busy(self, flag, timeout=None): self.calls.append(("busy", timeout)); return self.busy_ok
    def wait_for_busy_process_to_idle(self, flag, wait_forever=True, timeout=None): self.calls.append(("idle", timeout)); return self.idle_ok


class WaitTests(unittest.TestCase):

    def make(self, memory, config=None):
        holder = methods_of(INTERACTION, ["wait_for_server_to_start_and_finish_networking"], {"SHARED_NETWORK_BUSY": 7})()
        holder.process_pool = types.SimpleNamespace(get_memory_manager=lambda: memory)
        holder._xconfig = types.SimpleNamespace(get=lambda key, default=None: (config or {}).get(key, default))
        return holder

    def test_both_waits_have_a_limit(self):
        memory = Memory()
        self.assertTrue(self.make(memory).wait_for_server_to_start_and_finish_networking())
        # start: 5 s. End: the read timeout (30) + the retry budget (8) + the connect (3) + 5.
        self.assertEqual(memory.calls, [("busy", 5.0), ("idle", 46.0)])

    def test_the_limits_follow_the_configuration(self):
        memory = Memory()
        self.make(memory, {"client.tts_start_wait_seconds": 2, "client.tts_timeout_seconds": 10,
                           "client.retry_budget_seconds": 4, "client.connect_timeout_seconds": 1}
                  ).wait_for_server_to_start_and_finish_networking()
        self.assertEqual(memory.calls, [("busy", 2.0), ("idle", 20.0)])

    def test_if_the_voice_never_starts_it_does_not_wait_for_the_end(self):
        memory = Memory(busy_ok=False)
        self.assertFalse(self.make(memory).wait_for_server_to_start_and_finish_networking())
        self.assertEqual([call[0] for call in memory.calls], ["busy"])

    def test_if_the_flag_never_goes_down_it_gives_up(self):
        self.assertFalse(self.make(Memory(idle_ok=False)).wait_for_server_to_start_and_finish_networking())


if __name__ == "__main__":
    unittest.main()
