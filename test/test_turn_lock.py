"""The turn lock: who has the speech pipeline of Main (docs/client_turns.md)."""
import os
import sys
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

from pitxu.lib.core.turn_lock import BusyReason, Owner, SeqResult, TurnLock


class Clock:
    def __init__(self): self.now = 1000.0
    def __call__(self): return self.now
    def advance(self, seconds): self.now += seconds


def lock(busy=None, lease=20):
    clock = Clock()
    reasons = set(busy or ())
    turn_lock = TurnLock(lease_seconds=lease, local_busy_reasons=lambda: reasons, clock=clock)
    turn_lock.clock, turn_lock.reasons = clock, reasons
    return turn_lock


class AcquireTests(unittest.TestCase):

    def test_a_free_pipeline_is_given(self):
        grant = lock().try_acquire("zero-1")
        self.assertTrue(grant.granted)
        self.assertEqual(grant.turn.client_id, "zero-1")
        self.assertRegex(grant.turn.turn_id, r"^t_\d{8}_\d{6}_[0-9a-f]{4}$")
        self.assertEqual(grant.to_dict(), {"status": "ok", "turn_id": grant.turn.turn_id})

    def test_the_turn_ids_do_not_repeat(self):
        ids = set()
        for _ in range(50):
            turn_lock = lock()
            ids.add(turn_lock.try_acquire("c").turn.turn_id)
        self.assertGreater(len(ids), 40)

    def test_with_a_turn_active_another_client_is_refused(self):
        turn_lock = lock()
        turn_lock.try_acquire("zero-1")
        grant = turn_lock.try_acquire("zero-2")
        self.assertFalse(grant.granted)
        self.assertEqual((grant.reason, grant.retry_after_seconds), (BusyReason.ANOTHER_CLIENT, 5))
        self.assertEqual(grant.to_dict(), {"status": "busy", "reason": "another_client", "retry_after_seconds": 5})

    def test_the_same_client_cannot_have_two_turns_either(self):
        turn_lock = lock()
        turn_lock.try_acquire("zero-1")
        self.assertEqual(turn_lock.try_acquire("zero-1").reason, BusyReason.ANOTHER_CLIENT)

    def test_every_busy_reason_of_main_refuses_the_turn_with_its_hint(self):
        for reason in (BusyReason.LOCAL_SPEECH, BusyReason.CHATBOT_BUSY, BusyReason.SPEAKING, BusyReason.ANNOUNCING,
                       BusyReason.CONSOLIDATING):
            grant = lock(busy=[reason]).try_acquire("zero-1")
            self.assertFalse(grant.granted, reason)
            self.assertEqual(grant.reason, reason)
            self.assertEqual(grant.retry_after_seconds, TurnLock.RETRY_AFTER_SECONDS[reason])

    def test_when_several_are_true_the_most_definitive_one_is_told(self):
        self.assertEqual(lock(busy=[BusyReason.LOCAL_SPEECH, BusyReason.SPEAKING]).try_acquire("c").reason, BusyReason.SPEAKING)
        self.assertEqual(lock(busy=[BusyReason.CHATBOT_BUSY, BusyReason.ANNOUNCING]).try_acquire("c").reason, BusyReason.ANNOUNCING)

    def test_a_pipeline_that_is_free_again_gives_the_turn(self):
        turn_lock = lock(busy=[BusyReason.SPEAKING])
        self.assertFalse(turn_lock.try_acquire("c").granted)
        turn_lock.reasons.clear()
        self.assertTrue(turn_lock.try_acquire("c").granted)

    def test_when_main_is_closing_no_turn_is_given(self):
        turn_lock = lock()
        turn_lock.set_closing()
        self.assertEqual(turn_lock.try_acquire("c").reason, BusyReason.CLOSING)

    def test_without_a_function_main_is_never_busy(self):
        self.assertTrue(TurnLock().try_acquire("c").granted)


class LifeTests(unittest.TestCase):

    def test_releasing_frees_the_pipeline_and_can_be_done_twice(self):
        turn_lock = lock()
        turn = turn_lock.try_acquire("c").turn
        self.assertTrue(turn_lock.release(turn.turn_id))
        self.assertFalse(turn_lock.release(turn.turn_id))
        self.assertTrue(turn_lock.try_acquire("other").granted)

    def test_a_turn_that_is_not_the_active_one_cannot_release_it(self):
        turn_lock = lock()
        turn = turn_lock.try_acquire("c").turn
        self.assertFalse(turn_lock.release("t_other"))
        self.assertTrue(turn_lock.is_active(turn.turn_id))

    def test_the_lease_expires_without_news(self):
        turn_lock = lock(lease=20)
        turn = turn_lock.try_acquire("c").turn
        turn_lock.clock.advance(19)
        self.assertTrue(turn_lock.is_active(turn.turn_id))
        turn_lock.clock.advance(2)
        self.assertFalse(turn_lock.is_active(turn.turn_id))
        self.assertTrue(turn_lock.try_acquire("other").granted)

    def test_touching_renews_the_lease(self):
        turn_lock = lock(lease=20)
        turn = turn_lock.try_acquire("c").turn
        for _ in range(5):
            turn_lock.clock.advance(15)
            self.assertTrue(turn_lock.touch(turn.turn_id))
        self.assertTrue(turn_lock.is_active(turn.turn_id))

    def test_touching_a_turn_that_is_over_says_so(self):
        turn_lock = lock(lease=20)
        turn = turn_lock.try_acquire("c").turn
        turn_lock.clock.advance(30)
        self.assertFalse(turn_lock.touch(turn.turn_id))
        self.assertFalse(turn_lock.touch("t_unknown"))

    def test_the_expired_turn_is_given_once_so_the_pipeline_can_be_reset(self):
        turn_lock = lock(lease=20)
        turn = turn_lock.try_acquire("c").turn
        self.assertIsNone(turn_lock.take_expired())
        turn_lock.clock.advance(25)
        expired = turn_lock.take_expired()
        self.assertEqual(expired.turn_id, turn.turn_id)
        self.assertIsNone(turn_lock.take_expired())

    def test_a_turn_that_expires_while_somebody_else_asks_is_not_lost(self):
        # Whoever owns the pipeline has to reset it: the expired turn waits to be taken, also if another one was granted.
        turn_lock = lock(lease=20)
        first = turn_lock.try_acquire("c").turn
        turn_lock.clock.advance(25)
        second = turn_lock.try_acquire("other").turn
        self.assertIsNotNone(second)
        self.assertEqual(turn_lock.take_expired().turn_id, first.turn_id)
        self.assertIsNone(turn_lock.take_expired())
        self.assertTrue(turn_lock.is_active(second.turn_id))

    def test_several_expired_turns_are_given_in_order(self):
        turn_lock = lock(lease=20)
        ids = []
        for client in ("a", "b", "c"):
            ids.append(turn_lock.try_acquire(client).turn.turn_id)
            turn_lock.clock.advance(25)
            turn_lock.current()
        self.assertEqual([turn_lock.take_expired().turn_id for _ in range(3)], ids)

    def test_closing_does_not_take_the_active_turn_away(self):
        turn_lock = lock()
        turn = turn_lock.try_acquire("c").turn
        turn_lock.set_closing()
        self.assertTrue(turn_lock.is_active(turn.turn_id))


class SequenceTests(unittest.TestCase):

    def setUp(self):
        self.turn_lock = lock()
        self.turn = self.turn_lock.try_acquire("c").turn

    def test_the_chunks_arrive_in_order_from_zero(self):
        self.assertEqual([self.turn_lock.accept_seq(self.turn.turn_id, n) for n in range(4)], [SeqResult.OK] * 4)

    def test_a_chunk_that_was_already_received_is_ignored_not_an_error(self):
        self.turn_lock.accept_seq(self.turn.turn_id, 0)
        self.turn_lock.accept_seq(self.turn.turn_id, 1)
        self.assertEqual(self.turn_lock.accept_seq(self.turn.turn_id, 1), SeqResult.DUPLICATE)
        self.assertEqual(self.turn_lock.accept_seq(self.turn.turn_id, 2), SeqResult.OK)

    def test_a_missing_chunk_is_a_gap(self):
        self.turn_lock.accept_seq(self.turn.turn_id, 0)
        self.assertEqual(self.turn_lock.accept_seq(self.turn.turn_id, 2), SeqResult.GAP)
        self.assertEqual(self.turn_lock.accept_seq(self.turn.turn_id, 0), SeqResult.DUPLICATE)

    def test_the_first_chunk_must_be_zero(self):
        self.assertEqual(self.turn_lock.accept_seq(self.turn.turn_id, 1), SeqResult.GAP)

    def test_a_chunk_of_another_turn_is_unknown(self):
        self.assertEqual(self.turn_lock.accept_seq("t_other", 0), SeqResult.UNKNOWN_TURN)
        self.turn_lock.release(self.turn.turn_id)
        self.assertEqual(self.turn_lock.accept_seq(self.turn.turn_id, 0), SeqResult.UNKNOWN_TURN)

    def test_every_chunk_renews_the_lease(self):
        for n in range(6):
            self.turn_lock.clock.advance(15)
            self.assertEqual(self.turn_lock.accept_seq(self.turn.turn_id, n), SeqResult.OK)
        self.assertTrue(self.turn_lock.is_active(self.turn.turn_id))

    def test_a_chunk_after_the_lease_is_unknown(self):
        self.turn_lock.clock.advance(30)
        self.assertEqual(self.turn_lock.accept_seq(self.turn.turn_id, 0), SeqResult.UNKNOWN_TURN)


class KnowingTests(unittest.TestCase):

    def test_the_owner_is_none_local_or_remote(self):
        turn_lock = lock()
        self.assertEqual(turn_lock.owner(), Owner.NONE)
        turn_lock.reasons.add(BusyReason.SPEAKING)
        self.assertEqual(turn_lock.owner(), Owner.LOCAL)
        turn_lock.reasons.clear()
        turn_lock.try_acquire("c")
        self.assertEqual(turn_lock.owner(), Owner.REMOTE)

    def test_a_turn_has_the_pipeline_even_if_main_says_it_is_busy_later(self):
        turn_lock = lock()
        turn_lock.try_acquire("c")
        turn_lock.reasons.add(BusyReason.SPEAKING)
        self.assertEqual(turn_lock.owner(), Owner.REMOTE)

    def test_the_snapshot_tells_only_what_status_may_tell(self):
        turn_lock = lock()
        self.assertEqual(turn_lock.snapshot(), {"owner": "NONE", "client_id": None, "busy_reason": None})
        turn_lock.reasons.add(BusyReason.CHATBOT_BUSY)
        self.assertEqual(turn_lock.snapshot(), {"owner": "LOCAL", "client_id": None, "busy_reason": "chatbot_busy"})
        turn_lock.reasons.clear()
        turn_lock.try_acquire("zero-1")
        self.assertEqual(turn_lock.snapshot(), {"owner": "REMOTE", "client_id": "zero-1", "busy_reason": None})

    def test_only_one_of_many_simultaneous_requests_gets_the_turn(self):
        turn_lock = TurnLock()
        results, start = [], threading.Barrier(16)

        def ask(n):
            start.wait()
            results.append(turn_lock.try_acquire(f"client-{n}").granted)

        threads = [threading.Thread(target=ask, args=(n,)) for n in range(16)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(results.count(True), 1)


if __name__ == "__main__":
    unittest.main()
