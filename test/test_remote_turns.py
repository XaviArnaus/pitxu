"""The turns of the remote clients from the side of Main: the flow, the lease and the router (docs/client_turns.md)."""
import asyncio
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

from pitxu.lib.core.remote_turns import Outcome, Phase, RemoteTurnController
from pitxu.lib.core.turn_lock import BusyReason, TurnLock
from pitxu.lib.speech_to_text.state_machine import SttMarker

AUDIO = b"\x01\x00" * 100


class Clock:
    def __init__(self): self.now = 1000.0
    def __call__(self): return self.now
    def advance(self, seconds): self.now += seconds


class Queue:
    def __init__(self): self.items = []
    def put(self, item): self.items.append(item)


class Host:
    def __init__(self):
        self.calls, self.answer, self.fail_begin, self.delay = [], {"text": "It is ten.", "emotion": "neutral",
                                                                     "function_calls": [], "end_of_conversation": False}, False, 0
        self.partial = "wha"

    def begin_remote_turn(self, turn):
        if self.fail_begin:
            raise RuntimeError("no screen")
        self.calls.append(("begin", turn.client_id))

    def end_remote_turn(self, turn, outcome):
        self.calls.append(("end", outcome))

    def partial_transcription(self): return self.partial

    async def ask_chatbot(self, text, client_id):
        self.calls.append(("ask", text, client_id))
        if self.delay:
            await asyncio.sleep(self.delay)
        return self.answer


class Case(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.clock, self.reasons, self.queue, self.host = Clock(), set(), Queue(), Host()
        self.lock = TurnLock(lease_seconds=20, local_busy_reasons=lambda: self.reasons, clock=self.clock)
        self.controller = RemoteTurnController(
            self.lock, self.queue, self.host, make_item=lambda data: ("ts", data),
            transcription_timeout=3, answer_timeout=5, clock=self.clock)

    def start(self, client="zero-1") -> str:
        result = self.controller.start(client)
        self.assertEqual(result["status"], "ok", result)
        return result["turn_id"]

    async def speak(self, turn_id, chunks=3):
        for n in range(chunks):
            self.assertEqual(self.controller.audio(turn_id, n, AUDIO)["status"], "ok")
        return chunks - 1

    async def deliver_later(self, text, delay=0.05):
        await asyncio.sleep(delay)
        return self.controller.on_transcription_finished(text)


class StartTests(Case):

    def test_a_granted_turn_tells_the_audio_and_opens_the_speech_context(self):
        result = self.controller.start("zero-1")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["audio"], {"format": "pcm_s16le", "sample_rate": 16000, "channels": 1, "chunk_bytes": 4000})
        self.assertEqual(result["lease_seconds"], 20)
        self.assertEqual(self.queue.items, [SttMarker.START])
        self.assertEqual(self.host.calls, [("begin", "zero-1")])

    def test_a_refused_turn_changes_nothing(self):
        self.reasons.add(BusyReason.LOCAL_SPEECH)
        result = self.controller.start("zero-1")
        self.assertEqual(result, {"status": "busy", "reason": "local_speech", "retry_after_seconds": 2})
        self.assertEqual((self.queue.items, self.host.calls), ([], []))

    def test_a_second_client_is_refused_while_the_first_has_the_turn(self):
        self.start("zero-1")
        self.assertEqual(self.controller.start("zero-2")["reason"], "another_client")

    def test_if_main_cannot_start_it_the_turn_is_given_back(self):
        self.host.fail_begin = True
        self.assertEqual(self.controller.start("zero-1"), {"status": "error", "error": "start_failed"})
        self.assertEqual(self.queue.items, [])
        self.host.fail_begin = False
        self.assertEqual(self.controller.start("zero-1")["status"], "ok")


class AudioTests(Case):

    def test_the_chunks_go_to_the_queue_in_the_format_of_the_queue(self):
        turn_id = self.start()
        self.assertEqual(self.controller.audio(turn_id, 0, AUDIO), {"status": "ok", "partial": "wha"})
        self.assertEqual(self.queue.items[-1], ("ts", AUDIO))

    def test_a_retried_chunk_is_not_sent_twice(self):
        turn_id = self.start()
        self.controller.audio(turn_id, 0, AUDIO)
        self.assertEqual(self.controller.audio(turn_id, 0, AUDIO)["status"], "ok")
        self.assertEqual(len(self.queue.items), 2)   # the START and one chunk

    def test_a_hole_in_the_audio_ends_the_turn(self):
        turn_id = self.start()
        self.controller.audio(turn_id, 0, AUDIO)
        self.assertEqual(self.controller.audio(turn_id, 2, AUDIO), {"status": "error", "error": "turn_gap"})
        self.assertEqual(self.queue.items[-1], SttMarker.RESET)
        self.assertEqual(self.host.calls[-1], ("end", Outcome.FAILED))
        self.assertEqual(self.lock.owner(), "NONE")

    def test_what_is_not_audio_is_refused_but_the_turn_goes_on(self):
        turn_id = self.start()
        for bad in (b"", b"\x01", b"\x00" * 70000):
            self.assertEqual(self.controller.audio(turn_id, 0, bad), {"status": "error", "error": "bad_audio"})
        self.assertEqual(self.controller.audio(turn_id, 0, AUDIO)["status"], "ok")

    def test_audio_of_a_turn_that_is_not_there(self):
        self.assertEqual(self.controller.audio("t_none", 0, AUDIO), {"status": "error", "error": "unknown_turn"})

    def test_the_partial_is_optional(self):
        turn_id = self.start()
        self.host.partial = ""
        self.assertIsNone(self.controller.audio(turn_id, 0, AUDIO)["partial"])


class EndTests(Case):

    async def test_the_end_waits_for_the_final_transcription(self):
        turn_id = self.start()
        last = await self.speak(turn_id)
        result, taken = await asyncio.gather(self.controller.end(turn_id, last), self.deliver_later("what time is it"))
        self.assertEqual(result, {"status": "ok", "transcription": "what time is it"})
        self.assertTrue(taken)
        self.assertEqual(self.queue.items[-1], ("ts", None))
        self.assertEqual(self.lock.owner(), "REMOTE")   # the client still asks for the answer

    async def test_an_empty_transcription_gives_the_turn_back(self):
        turn_id = self.start()
        last = await self.speak(turn_id)

        async def empty():
            await asyncio.sleep(0.05)
            return self.controller.on_transcription_empty()
        result, taken = await asyncio.gather(self.controller.end(turn_id, last), empty())
        self.assertEqual(result, {"status": "empty"})
        self.assertTrue(taken)
        self.assertEqual((self.lock.owner(), self.host.calls[-1]), ("NONE", ("end", Outcome.EMPTY)))

    async def test_without_audio_there_is_nothing_to_wait_for(self):
        turn_id = self.start()
        self.assertEqual(await self.controller.end(turn_id, -1), {"status": "empty"})
        self.assertEqual(self.queue.items[-1], SttMarker.RESET)
        self.assertEqual(self.lock.owner(), "NONE")

    async def test_the_client_that_says_it_sent_more_than_arrived_can_still_complete_it(self):
        turn_id = self.start()
        await self.speak(turn_id, 3)
        result = await self.controller.end(turn_id, 5)
        self.assertEqual(result, {"status": "error", "error": "missing_chunks", "received": 3})
        self.assertEqual(self.lock.owner(), "REMOTE")
        self.assertNotIn(("ts", None), self.queue.items)

    async def test_a_final_that_never_arrives_ends_the_turn_and_what_arrives_late_is_dropped(self):
        turn_id = self.start()
        last = await self.speak(turn_id)
        controller = self.controller
        controller._transcription_timeout = 0.2
        # The clock is the one of the test: the wait uses it, so let it run.
        real = asyncio.get_running_loop().time
        controller._clock = real
        result = await controller.end(turn_id, last)
        self.assertEqual(result, {"status": "error", "error": "transcription_timeout"})
        self.assertEqual(self.queue.items[-1], SttMarker.RESET)
        self.assertEqual(self.lock.owner(), "NONE")
        self.assertTrue(controller.on_transcription_finished("old words"))   # dropped, not for the local flow

    async def test_end_in_the_wrong_moment(self):
        self.assertEqual(await self.controller.end("t_none", 0), {"status": "error", "error": "unknown_turn"})
        turn_id = self.start()
        last = await self.speak(turn_id)
        await asyncio.gather(self.controller.end(turn_id, last), self.deliver_later("hi"))
        self.assertEqual(await self.controller.end(turn_id, last), {"status": "error", "error": "wrong_phase"})


class AnswerTests(Case):

    async def transcribed(self, text="what time is it") -> str:
        turn_id = self.start()
        last = await self.speak(turn_id)
        await asyncio.gather(self.controller.end(turn_id, last), self.deliver_later(text))
        return turn_id

    async def test_the_answer_comes_from_the_chatbot_and_gives_the_turn_back(self):
        turn_id = await self.transcribed()
        result = await self.controller.answer(turn_id)
        self.assertEqual(result, {"status": "ok", "text": "It is ten.", "emotion": "neutral", "function_calls": [],
                                  "end_of_conversation": False})
        self.assertEqual(self.host.calls[-2:], [("ask", "what time is it", "zero-1"), ("end", Outcome.ANSWERED)])
        self.assertEqual(self.lock.owner(), "NONE")

    def real_clock(self, lease=None):
        """ For what needs time to pass: the clock of the lock and of the controller are the one of the loop. """
        self.controller._clock = self.lock._clock = asyncio.get_running_loop().time
        if lease is not None:
            self.lock._lease_seconds = lease

    async def test_the_turn_is_not_lost_while_the_chatbot_thinks(self):
        self.real_clock(lease=0.4)   # shorter than the thinking
        turn_id = await self.transcribed()
        self.host.delay = 0.9
        result = await self.controller.answer(turn_id)
        self.assertEqual(result["status"], "ok")

    async def test_a_chatbot_that_fails_ends_the_turn_with_an_error(self):
        turn_id = await self.transcribed()

        async def broken(text, client_id): raise RuntimeError("quota")
        self.host.ask_chatbot = broken
        self.assertEqual(await self.controller.answer(turn_id), {"status": "error", "error": "chatbot_error"})
        self.assertEqual((self.lock.owner(), self.host.calls[-1]), ("NONE", ("end", Outcome.FAILED)))

    async def test_a_chatbot_that_takes_too_long(self):
        self.real_clock()
        turn_id = await self.transcribed()
        self.host.delay = 5
        self.controller._answer_timeout = 0.2
        self.assertEqual(await self.controller.answer(turn_id), {"status": "error", "error": "answer_timeout"})
        self.assertEqual(self.lock.owner(), "NONE")

    async def test_the_answer_needs_the_transcription_first(self):
        turn_id = self.start()
        self.assertEqual(await self.controller.answer(turn_id), {"status": "error", "error": "wrong_phase"})
        self.assertEqual(await self.controller.answer("t_none"), {"status": "error", "error": "unknown_turn"})

    async def test_it_cannot_be_asked_twice(self):
        turn_id = await self.transcribed()
        await self.controller.answer(turn_id)
        self.assertEqual(await self.controller.answer(turn_id), {"status": "error", "error": "unknown_turn"})


class CancelTests(Case):

    def test_cancelling_while_the_audio_comes_resets_the_speech_and_frees_the_pipeline(self):
        turn_id = self.start()
        self.controller.audio(turn_id, 0, AUDIO)
        self.assertEqual(self.controller.cancel(turn_id), {"status": "ok", "cancelled": True})
        self.assertEqual(self.queue.items[-1], SttMarker.RESET)
        self.assertEqual((self.lock.owner(), self.host.calls[-1]), ("NONE", ("end", Outcome.CANCELLED)))
        self.assertFalse(self.controller.on_transcription_finished("late"))   # no final is expected: not dropped

    def test_it_can_be_repeated_and_for_unknown_turns(self):
        turn_id = self.start()
        self.controller.cancel(turn_id)
        self.assertEqual(self.controller.cancel(turn_id), {"status": "ok", "cancelled": False})
        self.assertEqual(self.controller.cancel("t_none"), {"status": "ok", "cancelled": False})
        self.assertEqual([c for c in self.host.calls if c[0] == "end"], [("end", Outcome.CANCELLED)])

    async def test_cancelling_while_waiting_for_the_final_makes_the_wait_end_and_drops_the_final_that_comes(self):
        turn_id = self.start()
        last = await self.speak(turn_id)

        async def cancel_soon():
            await asyncio.sleep(0.05)
            return self.controller.cancel(turn_id)
        result, cancelled = await asyncio.gather(self.controller.end(turn_id, last), cancel_soon())
        self.assertEqual(result, {"status": "error", "error": "cancelled"})
        self.assertTrue(self.controller.on_transcription_finished("late words"))
        self.assertTrue(self.controller.on_transcription_empty())

    async def test_the_discard_window_closes(self):
        turn_id = self.start()
        last = await self.speak(turn_id)
        controller = self.controller
        task = asyncio.ensure_future(controller.end(turn_id, last))
        await asyncio.sleep(0.05)
        controller.cancel(turn_id)
        await task
        self.assertTrue(controller.on_transcription_finished("late"))
        self.clock.advance(10)
        self.assertFalse(controller.on_transcription_finished("a new local one"))

    def test_closing_cancels_the_turn_and_refuses_new_ones(self):
        turn_id = self.start()
        self.controller.close()
        self.assertEqual(self.lock.owner(), "LOCAL")
        self.assertEqual(self.controller.start("zero-1")["reason"], "closing")
        self.assertEqual(self.host.calls[-1], ("end", Outcome.CANCELLED))


class ExpiryTests(Case):

    def test_a_client_that_goes_silent_loses_the_turn_at_the_tick(self):
        turn_id = self.start()
        self.controller.audio(turn_id, 0, AUDIO)
        self.clock.advance(25)
        self.controller.tick()
        self.assertEqual(self.queue.items[-1], SttMarker.RESET)
        self.assertEqual((self.lock.owner(), self.host.calls[-1]), ("NONE", ("end", Outcome.EXPIRED)))

    def test_the_tick_does_nothing_while_the_lease_lives(self):
        self.start()
        self.clock.advance(10)
        self.controller.tick()
        self.assertEqual(self.lock.owner(), "REMOTE")

    def test_a_turn_that_expired_when_another_client_asked_is_still_tidied(self):
        first = self.start("zero-1")
        self.clock.advance(25)
        second = self.controller.start("zero-2")
        self.assertEqual(second["status"], "ok")
        self.controller.tick()
        self.assertEqual(self.queue.items.count(SttMarker.RESET), 1)
        self.assertEqual(self.host.calls.count(("end", Outcome.EXPIRED)), 1)
        self.assertEqual(self.lock.current().turn_id, second["turn_id"])


class RouterTests(Case):

    def test_without_a_remote_turn_everything_is_for_the_local_flow(self):
        self.assertFalse(self.controller.on_transcription_finished("hey pitxu"))
        self.assertFalse(self.controller.on_transcription_empty())

    def test_a_transcription_while_the_client_is_still_speaking_is_not_its_own(self):
        self.start()
        self.assertTrue(self.controller.on_transcription_finished("from before"))
        self.assertTrue(self.controller.on_transcription_empty())
        self.assertTrue(self.controller.has_turn())

    async def test_a_second_transcription_after_the_first_is_dropped_not_taken_as_local(self):
        turn_id = self.start()
        last = await self.speak(turn_id)
        await asyncio.gather(self.controller.end(turn_id, last), self.deliver_later("what time is it"))
        self.assertTrue(self.controller.on_transcription_finished("what time is it"))   # the duplicated final of the stream

    def test_the_snapshot_is_the_one_of_the_lock(self):
        self.assertEqual(self.controller.snapshot()["owner"], "NONE")
        self.start()
        self.assertEqual(self.controller.snapshot(), {"owner": "REMOTE", "client_id": "zero-1", "busy_reason": None})


if __name__ == "__main__":
    unittest.main()
