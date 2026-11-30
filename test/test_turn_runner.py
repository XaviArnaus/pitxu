"""The whole remote turn from the Client side, with a fake Client (pitxu/lib/microservice/turn_runner.py)."""
import os
import sys
import tempfile
import unittest
import wave

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

from pitxu.lib.microservice.turn_runner import TurnRunnerError, read_wav_as_pcm, run_remote_turn


class FakeClient:
    def __init__(self, **replies):
        self.calls, self.replies = [], replies
        self.sent = []

    def _reply(self, name, default):
        value = self.replies.get(name, default)
        return value.pop(0) if isinstance(value, list) else value

    def start_turn(self):
        self.calls.append("start")
        return self._reply("start", {"status": "ok", "turn_id": "t_1", "audio": {"chunk_bytes": 4}})

    def send_audio(self, turn_id, seq, data):
        self.calls.append(("audio", seq)); self.sent.append(data)
        return self._reply("audio", {"status": "ok", "partial": ""})

    def end_turn(self, turn_id, last_seq):
        self.calls.append(("end", last_seq))
        return self._reply("end", {"status": "ok", "transcription": "what time is it"})

    def answer(self, turn_id):
        self.calls.append("answer")
        return self._reply("answer", {"status": "ok", "text": "It is ten.", "emotion": "calm", "function_calls": [],
                                      "end_of_conversation": False})

    def cancel(self, turn_id):
        self.calls.append(("cancel", turn_id))
        return {"status": "ok"}

    def synthesize(self, text):
        self.calls.append(("synthesize", text))
        if "synthesize" in self.replies:
            raise Exception(self.replies["synthesize"])
        return {"audio_bytes": [0] * 100, "sample_rate": 22050}


def run(client, pcm=b"0123456789", **kwargs):
    said = []
    result = run_remote_turn(client, pcm, say=said.append, sleep=lambda seconds: None, **kwargs)
    return result, said


class FlowTests(unittest.TestCase):

    def test_the_whole_turn(self):
        client = FakeClient()
        result, said = run(client)
        self.assertEqual(result, {"ok": True, "failed_at": None, "error": None, "transcription": "what time is it",
                                  "answer": {"text": "It is ten.", "emotion": "calm", "function_calls": [], "end_of_conversation": False},
                                  "audio_samples": 100})
        # 10 bytes in chunks of 4: 4, 4, 2.
        self.assertEqual(client.sent, [b"0123", b"4567", b"89"])
        self.assertEqual(client.calls, ["start", ("audio", 0), ("audio", 1), ("audio", 2), ("end", 2), "answer",
                                        ("synthesize", "It is ten.")])
        self.assertFalse(any(call[0] == "cancel" for call in client.calls if isinstance(call, tuple)))

    def test_chunks_are_whole_samples(self):
        client = FakeClient(start={"status": "ok", "turn_id": "t", "audio": {"chunk_bytes": 5}})
        run(client, pcm=b"x" * 8)
        self.assertEqual([len(chunk) for chunk in client.sent], [4, 4])

    def test_without_audio_nothing_is_asked(self):
        client = FakeClient()
        result, _ = run(client, pcm=b"")
        self.assertEqual((result["ok"], result["failed_at"]), (False, "audio"))
        self.assertEqual(client.calls, [])

    def test_no_synthesis_if_not_wanted(self):
        client = FakeClient()
        result, _ = run(client, synthesize=False)
        self.assertTrue(result["ok"])
        self.assertNotIn("audio_samples", result)

    def test_the_partials_are_shown(self):
        _, said = run(FakeClient(audio=[{"status": "ok", "partial": "what"}, {"status": "ok", "partial": ""}, {"status": "ok"}]))
        self.assertTrue(any("what" in line for line in said))


class BusyTests(unittest.TestCase):

    def test_it_asks_again_when_main_is_busy(self):
        busy = {"status": "busy", "reason": "speaking", "retry_after_seconds": 5}
        client = FakeClient(start=[busy, busy, {"status": "ok", "turn_id": "t_1", "audio": {"chunk_bytes": 4}}])
        waits = []
        result = run_remote_turn(client, b"0123", say=lambda line: None, sleep=waits.append)
        self.assertTrue(result["ok"])
        self.assertEqual(waits, [5, 5])

    def test_it_gives_up_after_the_retries(self):
        busy = {"status": "busy", "reason": "another_client", "retry_after_seconds": 1}
        client = FakeClient(start=busy)
        result, _ = run(client, busy_retries=2)
        self.assertEqual((result["ok"], result["failed_at"], result["error"]), (False, "start", "busy"))
        self.assertEqual(client.calls.count("start"), 3)
        self.assertNotIn("answer", client.calls)


class FailureTests(unittest.TestCase):

    def cancelled(self, client):
        return ("cancel", "t_1") in client.calls

    def test_a_failure_to_start_has_nothing_to_cancel(self):
        client = FakeClient(start={"status": "error", "error": "unauthorized"})
        result, _ = run(client)
        self.assertEqual((result["failed_at"], result["error"]), ("start", "unauthorized"))
        self.assertFalse(self.cancelled(client))

    def test_a_failure_while_sending_audio_cancels_the_turn(self):
        client = FakeClient(audio=[{"status": "ok"}, {"status": "error", "error": "turn_gap"}])
        result, _ = run(client)
        self.assertEqual((result["failed_at"], result["error"]), ("audio chunk 1", "turn_gap"))
        self.assertTrue(self.cancelled(client))
        self.assertNotIn(("end", 2), client.calls)

    def test_nothing_understood_is_not_a_failure_and_needs_no_answer(self):
        client = FakeClient(end={"status": "empty"})
        result, _ = run(client)
        self.assertTrue(result["ok"])
        self.assertEqual(result["transcription"], "")
        self.assertNotIn("answer", client.calls)
        self.assertFalse(self.cancelled(client))

    def test_a_failed_end_cancels(self):
        client = FakeClient(end={"status": "error", "error": "transcription_timeout"})
        result, _ = run(client)
        self.assertEqual((result["failed_at"], result["error"]), ("end", "transcription_timeout"))
        self.assertTrue(self.cancelled(client))

    def test_a_failed_answer_cancels(self):
        client = FakeClient(answer={"status": "error", "error": "chatbot_error"})
        result, _ = run(client)
        self.assertEqual((result["failed_at"], result["error"]), ("answer", "chatbot_error"))
        self.assertTrue(self.cancelled(client))

    def test_a_synthesis_that_fails_is_reported_and_does_not_raise(self):
        client = FakeClient(synthesize="no voice")
        result, _ = run(client)
        self.assertEqual((result["ok"], result["failed_at"], result["error"]), (False, "synthesize", "no voice"))
        self.assertEqual(result["transcription"], "what time is it")


class WavTests(unittest.TestCase):

    def write(self, channels=1, width=2, rate=16000, frames=b"\x01\x00" * 50):
        path = os.path.join(tempfile.mkdtemp(), "q.wav")
        with wave.open(path, "wb") as wav:
            wav.setnchannels(channels); wav.setsampwidth(width); wav.setframerate(rate)
            wav.writeframes(frames)
        return path

    def test_a_good_wav(self):
        self.assertEqual(read_wav_as_pcm(self.write()), b"\x01\x00" * 50)

    def test_what_is_not_16k_mono_16bit_is_refused_with_the_reason(self):
        for kwargs, text in (({"rate": 44100}, "44100 Hz"), ({"channels": 2, "frames": b"\x00" * 200}, "2 channel"),
                             ({"width": 1, "frames": b"\x00" * 50}, "8 bit")):
            with self.assertRaises(TurnRunnerError) as caught:
                read_wav_as_pcm(self.write(**kwargs))
            self.assertIn(text, str(caught.exception))

    def test_a_missing_or_broken_file(self):
        with self.assertRaises(TurnRunnerError):
            read_wav_as_pcm("/nonexistent/q.wav")
        broken = os.path.join(tempfile.mkdtemp(), "b.wav")
        write_file(broken, "not a wav")
        with self.assertRaises(TurnRunnerError):
            read_wav_as_pcm(broken)


if __name__ == "__main__":
    unittest.main()
