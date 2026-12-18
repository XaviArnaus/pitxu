"""
The turn lock: who has the speech pipeline of Main. See docs/client_turns.md.

It is only the bookkeeping, with no hardware and no knowledge of how Main works: what Main is busy with is asked to a
function that Main gives (`local_busy_reason`), and the clock can be given too, so everything here is tested without
waiting.

The lock covers the *active* part of an interaction. The hold time after an answer is not part of it.
"""
from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass
from datetime import datetime


class Owner:
    """ Who has the pipeline. """
    NONE = "NONE"
    LOCAL = "LOCAL"
    REMOTE = "REMOTE"


class BusyReason:
    """ Why a turn is refused. They are the vocabulary of the display and the voice of the Client. """
    LOCAL_SPEECH = "local_speech"
    CHATBOT_BUSY = "chatbot_busy"
    SPEAKING = "speaking"
    ANNOUNCING = "announcing"
    CONSOLIDATING = "consolidating"
    ANOTHER_CLIENT = "another_client"
    CLOSING = "closing"


class SeqResult:
    """ What happens with the chunk of audio that a client sends. """
    OK = "ok"
    DUPLICATE = "duplicate"   # Already received (the client retried): ignore it, it is not an error.
    GAP = "gap"               # One or more are missing: the audio is broken.
    UNKNOWN_TURN = "unknown_turn"


@dataclass
class Turn:
    """ A turn of a remote client that has the pipeline. """
    turn_id: str
    client_id: str
    started_at: float
    last_seen_at: float
    next_seq: int = 0


@dataclass
class Grant:
    """ The answer to the request of a turn: granted (with the turn), or refused (with the reason). """
    granted: bool
    turn: Turn | None = None
    reason: str | None = None
    retry_after_seconds: int | None = None

    def to_dict(self) -> dict:
        if self.granted:
            return {"status": "ok", "turn_id": self.turn.turn_id}
        return {"status": "busy", "reason": self.reason, "retry_after_seconds": self.retry_after_seconds}


class TurnLock:
    """
    One remote turn at a time, with a lease: if the client sends nothing for `lease_seconds`, the turn is over.

    Thread safe: the endpoints (the Server's thread) and Main (its event loop) use it at the same time.
    """

    # When it makes sense to ask again, by reason.
    RETRY_AFTER_SECONDS = {
        BusyReason.LOCAL_SPEECH: 2,
        BusyReason.CHATBOT_BUSY: 5,
        BusyReason.SPEAKING: 5,
        BusyReason.ANNOUNCING: 10,
        BusyReason.CONSOLIDATING: 60,
        BusyReason.ANOTHER_CLIENT: 5,
        BusyReason.CLOSING: 30,
    }

    # What is checked first wins, when several are true: the most definitive ones go first.
    LOCAL_REASONS_ORDER = (
        BusyReason.CLOSING,
        BusyReason.ANNOUNCING,
        BusyReason.SPEAKING,
        BusyReason.CHATBOT_BUSY,
        BusyReason.CONSOLIDATING,
        BusyReason.LOCAL_SPEECH,
    )

    def __init__(self, lease_seconds: float = 20, local_busy_reasons: callable = None, clock: callable = None):
        """
        Args:
            lease_seconds (float): How long a turn lives without news of its client.
            local_busy_reasons (callable): Called with no arguments, returns the set (or list) of `BusyReason` values that
                are true in Main right now. Without it, Main is never busy.
            clock (callable): Seconds, monotonic. For the tests.
        """
        self._lease_seconds = float(lease_seconds)
        self._local_busy_reasons = local_busy_reasons or (lambda: ())
        self._clock = clock or time.monotonic
        self._lock = threading.RLock()
        self._turn: Turn | None = None
        # The turns that expired and nobody collected yet: whoever owns the pipeline has to reset it (see take_expired()).
        self._expired: list[Turn] = []
        self._closing = False

    @property
    def lease_seconds(self) -> float:
        return self._lease_seconds

    # ------------- Asking for the turn -------------

    def try_acquire(self, client_id: str) -> Grant:
        """ Gives the turn to the client, or tells why not. """
        with self._lock:
            self._drop_if_expired()

            if self._turn is not None:
                return self._refuse(BusyReason.ANOTHER_CLIENT)

            reason = self._first_local_reason()
            if reason is not None:
                return self._refuse(reason)

            now = self._clock()
            self._turn = Turn(turn_id=self._new_turn_id(), client_id=client_id, started_at=now, last_seen_at=now)
            return Grant(granted=True, turn=self._turn)

    def _refuse(self, reason: str) -> Grant:
        return Grant(granted=False, reason=reason, retry_after_seconds=self.RETRY_AFTER_SECONDS.get(reason))

    def _first_local_reason(self) -> str | None:
        reasons = set(self._local_busy_reasons() or ())
        if self._closing:
            reasons.add(BusyReason.CLOSING)
        for reason in self.LOCAL_REASONS_ORDER:
            if reason in reasons:
                return reason
        return None

    @staticmethod
    def _new_turn_id() -> str:
        return f"t_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(2)}"

    # ------------- Living the turn -------------

    def touch(self, turn_id: str) -> bool:
        """ The client is alive: the lease starts again. False if that turn is not the active one (it was released or expired). """
        with self._lock:
            self._drop_if_expired()
            if not self._is_current(turn_id):
                return False
            self._turn.last_seen_at = self._clock()
            return True

    def accept_seq(self, turn_id: str, seq: int) -> str:
        """
        Checks the number of the chunk of audio that arrives and, if it is the next one, takes it. It also renews the lease.

        Returns:
            str: A `SeqResult`.
        """
        with self._lock:
            self._drop_if_expired()
            if not self._is_current(turn_id):
                return SeqResult.UNKNOWN_TURN
            self._turn.last_seen_at = self._clock()
            if seq < self._turn.next_seq:
                return SeqResult.DUPLICATE
            if seq > self._turn.next_seq:
                return SeqResult.GAP
            self._turn.next_seq += 1
            return SeqResult.OK

    def release(self, turn_id: str) -> bool:
        """ The turn is over (answered, cancelled...). It does nothing if it is not the active one, so it can be called twice. """
        with self._lock:
            if not self._is_current(turn_id):
                return False
            self._turn = None
            return True

    def take_expired(self) -> Turn | None:
        """
        Gives, one by one, the turns that expired, so who owns the pipeline can reset it. Main calls it from its every-second
        tick. An expired turn is kept until it is taken, also if somebody asked for the turn in between and got it. None if
        nothing expired.
        """
        with self._lock:
            self._drop_if_expired()
            return self._expired.pop(0) if self._expired else None

    def _drop_if_expired(self):
        if self._turn is not None and self._clock() - self._turn.last_seen_at > self._lease_seconds:
            self._expired.append(self._turn)
            self._turn = None

    def _is_current(self, turn_id: str) -> bool:
        return self._turn is not None and self._turn.turn_id == turn_id

    # ------------- Knowing -------------

    def is_active(self, turn_id: str) -> bool:
        with self._lock:
            self._drop_if_expired()
            return self._is_current(turn_id)

    def current(self) -> Turn | None:
        with self._lock:
            self._drop_if_expired()
            return self._turn

    def owner(self) -> str:
        """ `REMOTE` with a turn, `LOCAL` if Main is busy, `NONE` if nobody. """
        with self._lock:
            self._drop_if_expired()
            if self._turn is not None:
                return Owner.REMOTE
            return Owner.LOCAL if self._first_local_reason() is not None else Owner.NONE

    def snapshot(self) -> dict:
        """ What `/status` tells about the turn. It has no more than this. """
        with self._lock:
            self._drop_if_expired()
            turn = self._turn
            return {
                "owner": Owner.REMOTE if turn is not None else (Owner.LOCAL if self._first_local_reason() else Owner.NONE),
                "client_id": turn.client_id if turn is not None else None,
                "busy_reason": None if turn is not None else self._first_local_reason(),
            }

    def set_closing(self):
        """ Main is closing: no turn is given from now on. The active one, if any, is not touched: closing resets it. """
        with self._lock:
            self._closing = True
