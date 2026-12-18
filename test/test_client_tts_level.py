"""The Client's TTS gives the speaking animation the level of the audio, like Piper does (no hardware, no audio)."""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

try:
    import numpy as np
except Exception:  # The meter needs it: a box without it can not run these.
    np = None

FILE = "pitxu/lib/text_to_speech/text_to_speech.py"
NAMES = ["_create_level_meter", "_feed_level_meter", "_stop_level_meter", "write_audio_to_output_stream", "finish"]


class Config:
    def __init__(self, **values): self.values = values
    def get(self, key, default=None): return self.values.get(key, default)


class Meter:
    """ A SpeakerLevelMeter stand-in that keeps what it was given, and the order of what was asked. """
    instances = []

    def __init__(self, **kwargs):
        self.kwargs, self.events = kwargs, []
        Meter.instances.append(self)

    def feed(self, samples, sample_rate): self.events.append(("feed", len(samples), sample_rate))
    def stop(self): self.events.append(("stop",))
    def close(self): self.events.append(("close",))


def make(config=None, interrupt_after=None, meter=False, fail=None):
    Meter.instances = []
    tts = methods_of(FILE, NAMES, {"np": np, "SpeakerLevelMeter": Meter, "SHARED_SPEAKER_LEVEL": 1,
                                   "SHARED_SPEECH_INTERRUPT_REQUESTED": 9, "sounddevice": types.SimpleNamespace(OutputStream=object),
                                   "time": types.SimpleNamespace(sleep=lambda s: None)})()
    tts.DEFAULT_SAMPLERATE = 22050
    tts._xconfig = Config(**{"text-to-speech.mock": False, **(config or {})})
    tts.events = []
    tts._xlog = types.SimpleNamespace(info=lambda m: None, warning=lambda m: tts.events.append(("warning", m)), debug=lambda m: None)
    tts._log_debug = lambda m: None
    tts._shared_memory = types.SimpleNamespace(initialize_existing_shared_memory_values=lambda: tts.events.append(("values attached",)),
                                               write_shared_memory_value=lambda i, v: None)
    tts._output_stream = types.SimpleNamespace(
        latency=0.1,
        start=lambda: tts.events.append(("start",)),
        write=lambda data: tts.events.append(("write", len(data))),
        stop=lambda: tts.events.append(("stream stop",)),
        abort=lambda: tts.events.append(("abort",)),
        close=lambda: None)
    writes = {"n": 0}
    def interrupt():
        return interrupt_after is not None and len([e for e in tts.events if e[0] == "write"]) >= interrupt_after
    tts._is_speech_interrupt_requested = interrupt
    tts.write_shared_memory_flag = lambda flag, value: None
    tts.set_speaking_busy = lambda: tts.events.append(("busy",))
    tts.unset_speaking_busy = lambda: tts.events.append(("free",))
    tts._last_gathered_audio = np.zeros(22050 * 2, dtype=np.int16).tobytes() if np is not None else b""   # 2 seconds
    if meter:
        tts._level_meter = Meter()
        if fail:
            setattr(tts._level_meter, fail, lambda *a: (_ for _ in ()).throw(RuntimeError("meter broke")))
    else:
        tts._level_meter = None
    return tts


@unittest.skipUnless(np is not None, "numpy is needed by the meter")
class CreationTests(unittest.TestCase):

    def test_no_meter_when_the_animation_loops(self):
        self.assertIsNone(make({"text-to-speech.speaking_animation": "loop"})._create_level_meter())

    def test_no_meter_without_real_audio(self):
        tts = make({"text-to-speech.speaking_animation": "vu", "text-to-speech.mock": True})
        self.assertIsNone(tts._create_level_meter())

    def test_the_default_is_no_meter(self):
        self.assertIsNone(make()._create_level_meter())

    def test_with_vu_it_is_built_with_the_config_of_piper_and_the_stream_latency(self):
        tts = make({"text-to-speech.speaking_animation": "vu", "text-to-speech.vu.floor_db": -22.0, "text-to-speech.vu.ceil_db": -10.0,
                    "text-to-speech.vu.latency_offset": 0.05})
        meter = tts._create_level_meter()
        self.assertIsNotNone(meter)
        self.assertEqual(meter.kwargs["floor_db"], -22.0)
        self.assertEqual(meter.kwargs["ceil_db"], -10.0)
        self.assertAlmostEqual(meter.kwargs["latency_offset"], 0.15)
        self.assertIn(("values attached",), tts.events)

    def test_a_meter_that_can_not_be_made_leaves_the_speech_alone(self):
        tts = make({"text-to-speech.speaking_animation": "vu"})
        tts._shared_memory.initialize_existing_shared_memory_values = lambda: (_ for _ in ()).throw(OSError("no values"))
        self.assertIsNone(tts._create_level_meter())
        self.assertEqual([e[0] for e in tts.events], ["warning"])


@unittest.skipUnless(np is not None, "numpy is needed by the meter")
class PlaybackTests(unittest.TestCase):

    def test_the_levels_are_scheduled_before_the_audio_is_written_and_stopped_after(self):
        tts = make(meter=True)
        tts.write_audio_to_output_stream()
        meter_events = tts._level_meter.events
        self.assertEqual(meter_events[0], ("feed", 22050 * 2, 22050))   # the whole audio, as samples
        self.assertEqual(meter_events[-1], ("stop",))
        order = [e[0] for e in tts.events]
        self.assertEqual(order[0], "busy")
        self.assertEqual(order[-1], "free")
        self.assertIn("write", order)

    def test_it_is_stopped_when_the_speech_is_interrupted(self):
        tts = make(meter=True, interrupt_after=2)
        tts.write_audio_to_output_stream()
        self.assertEqual(tts._level_meter.events[-1], ("stop",))
        self.assertIn(("abort",), tts.events)

    def test_without_a_meter_the_speech_is_as_it_was(self):
        tts = make()
        tts.write_audio_to_output_stream()
        self.assertEqual([e[0] for e in tts.events if e[0] in ("busy", "free", "stream stop")], ["busy", "stream stop", "free"])

    def test_a_meter_that_breaks_never_stops_the_speech(self):
        for failing in ("feed", "stop"):
            tts = make(meter=True, fail=failing)
            tts.write_audio_to_output_stream()
            order = [e[0] for e in tts.events]
            self.assertIn("write", order, failing)
            self.assertEqual(order[-1], "free", failing)

    def test_an_odd_number_of_bytes_does_not_break_the_samples(self):
        tts = make(meter=True)
        tts._last_gathered_audio = tts._last_gathered_audio + b"\x01"
        tts.write_audio_to_output_stream()
        self.assertEqual(tts._level_meter.events[0][1], 22050 * 2)

    def test_finishing_closes_the_meter(self):
        tts = make(meter=True)
        tts.finish()
        self.assertEqual(tts._level_meter.events, [("close",)])


if __name__ == "__main__":
    unittest.main()
