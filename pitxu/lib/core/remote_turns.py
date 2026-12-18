"""
The turns of the remote clients, from the side of Main. See docs/client_turns.md.

It owns the flow of a turn (start, audio, end, answer, cancel), the lease, and what to do with the transcriptions that the
speech-to-text delivers while a client has the pipeline (the router). What it does not know is how Main works: the queue of
the speech-to-text, the way to ask the chatbot and what to do with the screens and the microphone are given to it.

Calls come from two sides: the endpoints of the Server (another thread) call `start`, `audio` and `cancel`, and run `end`
and `answer` in the event loop of Main. The speech-to-text delivers its results in the event loop of Main too.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from dataclasses import dataclass, field

from pitxu.lib.core.turn_lock import BusyReason, SeqResult, Turn, TurnLock
from pitxu.lib.speech_to_text.state_machine import SttMarker
from pitxu.lib.tooling.remote_tools import RemoteToolBroker, normalize_tools
from pitxu.lib.tooling.tool_context import TurnContext, turn_context


class Phase:
    STREAMING = "STREAMING"            # The client sends audio.
    AWAITING_FINAL = "AWAITING_FINAL"  # The end was sent: the final transcription is on its way.
    TRANSCRIBED = "TRANSCRIBED"        # The text is known: the client may ask for the answer.
    ANSWERING = "ANSWERING"            # The chatbot works.


class Outcome:
    """ How a turn ended, for whoever has to tidy up (see RemoteTurnHost.end_remote_turn). """
    ANSWERED = "answered"
    EMPTY = "empty"
    CANCELLED = "cancelled"
    EXPIRED = "expired"
    FAILED = "failed"


@dataclass
class _TurnState:
    turn: Turn
    phase: str = Phase.STREAMING
    transcription: str | None = None
    final: asyncio.Future | None = field(default=None, repr=False)
    # What `end` was told (the same last_seq is the same request) and the task of the chatbot: a repeated call joins them.
    end_last_seq: int | None = None
    end_reply: dict | None = None
    answer_task: asyncio.Future | None = field(default=None, repr=False)
    answer_reply: dict | None = None
    # When the chatbot has to be done (the tools that the client runs for it are part of its time).
    answer_deadline: float = 0.0


@dataclass
class _Remembered:
    """ What a turn that is over told in its last calls, for the client that did not get it and asks again. """
    client_id: str
    expires: float
    end_last_seq: int | None = None
    end: dict | None = None
    answer: dict | None = None


def clean_display_name(raw) -> str | None:
    """
    The name that a client wants the chatbot to use for its device (it can differ from its id, that is the key of its
    token). It ends up in the text that the model reads, so it is a short line of plain characters: no control characters,
    no quotes nor brackets (they would break the line it goes in), single spaces, 40 characters at most. None if nothing
    is left, or it is not a text.
    """
    if not isinstance(raw, str):
        return None
    # Any kind of white space (a line break, a tab) is a space: two words never get glued together by cleaning.
    text = "".join(" " if c.isspace() else c for c in raw)
    text = "".join(c for c in text if c.isprintable() and c not in '"[]\\')
    text = " ".join(text.split())[:40].strip()
    return text or None


class RemoteTurnController:

    # The audio that the clients have to send: what the speech-to-text expects in its queue.
    DEFAULT_AUDIO_FORMAT = {"format": "pcm_s16le", "sample_rate": 16000, "channels": 1, "chunk_bytes": 4000}

    def __init__(self, lock: TurnLock, stt_queue, host, audio_format: dict = None, make_item: callable = None,
                 transcription_timeout: float = 20, answer_timeout: float = 60, discard_seconds: float = None,
                 clock: callable = None, logger: logging.Logger = None, max_chunk_bytes: int = 64 * 1024,
                 reply_retention_seconds: float = 60, broker: RemoteToolBroker = None):
        """
        Args:
            lock (TurnLock): Who has the pipeline.
            stt_queue: The capture queue of the speech-to-text (`put()`).
            host: What Main does (see RemoteTurnHost): `begin_remote_turn(turn)`, `end_remote_turn(turn, outcome)`,
                `async ask_chatbot(text, client_id) -> dict` and `partial_transcription() -> str`.
            audio_format (dict): What the clients are told to send.
            make_item (callable): Builds what goes in the queue from a chunk of audio (bytes) or from the end of the
                utterance (None). The queue may want timestamps with it. By default, the same value.
            transcription_timeout (float): How long to wait for the final transcription after the end.
            answer_timeout (float): How long to wait for the chatbot.
            discard_seconds (float): After a turn was dropped while its final transcription was on its way, for how long what
                arrives is dropped too. By default, as much as the transcription timeout.
            clock (callable): Monotonic seconds. For the tests.
            reply_retention_seconds (float): After a turn is over, for how long its empty `end` and its `answer` are kept, so a
                client that lost the reply gets the same one when it asks again.
            broker (RemoteToolBroker): The tools that the clients run for the chatbot. Without it the clients are not asked for
                any: what they declare is ignored, and the answer is always the answer of the chatbot.
        """
        self._lock = lock
        self._queue = stt_queue
        self._host = host
        self._audio_format = dict(audio_format or self.DEFAULT_AUDIO_FORMAT)
        self._make_item = make_item or (lambda data: data)
        self._transcription_timeout = float(transcription_timeout)
        self._answer_timeout = float(answer_timeout)
        self._discard_seconds = float(discard_seconds if discard_seconds is not None else transcription_timeout)
        self._clock = clock or time.monotonic
        self._log = logger or logging.getLogger(__name__)
        self._max_chunk_bytes = max_chunk_bytes
        self._reply_retention = float(reply_retention_seconds)
        self._broker = broker

        self._mutex = threading.RLock()
        self._states: dict[str, _TurnState] = {}
        self._remembered: dict[str, _Remembered] = {}
        self._discard_until: float = 0.0
        # What each client wants to be called, as it said in its last turn (see `clean_display_name`).
        self._names: dict[str, str] = {}

    def _language(self) -> str | None:
        """ The language of Main, if the host says it (`current_language()`). Never raises: a turn does not depend on it. """
        try:
            language = getattr(self._host, "current_language", None)
            language = language() if callable(language) else None
            return language if isinstance(language, str) and language else None
        except Exception:
            return None

    def name_of(self, client_id: str) -> str | None:
        """ The name that the client gave to its device in its last turn, None if it gave none. """
        with self._mutex:
            return self._names.get(client_id)

    # ------------- The calls of the endpoints -------------

    def start(self, client_id: str, tools=None, name=None) -> dict:
        """
        Gives the turn to the client, or tells why not.

        `tools` are the names of the tools that the client can run on its device (see RemoteToolBroker). The reply tells which
        of them Main will ask for: none if Main does not route tools. A client that declares nothing is never asked.
        `name` is how the client wants its device to be called by the chatbot (optional, see `clean_display_name`).
        """
        with self._mutex:
            cleaned_name = clean_display_name(name)
            if cleaned_name is None:
                self._names.pop(client_id, None)
            else:
                self._names[client_id] = cleaned_name
            grant = self._lock.try_acquire(client_id)
            if not grant.granted:
                return grant.to_dict()

            turn = grant.turn
            try:
                self._host.begin_remote_turn(turn)
                self._queue.put(SttMarker.START)
            except Exception as e:
                self._log.error(f"🛑 Could not start the turn of [{client_id}]: {e}")
                self._lock.release(turn.turn_id)
                self._safely(lambda: self._host.end_remote_turn(turn, Outcome.FAILED))
                return {"status": "error", "error": "start_failed"}

            self._states[turn.turn_id] = _TurnState(turn=turn)
            reply = {**grant.to_dict(), "audio": dict(self._audio_format), "lease_seconds": self._lock.lease_seconds}
            language = self._language()
            if language:
                # The clients follow the language of Main (their fixed sentences are spoken with Main's voice).
                reply["language"] = language
            if self._broker is not None:
                self._broker.open(turn.turn_id, client_id, tools)
                reply["tools"] = sorted(name for name in normalize_tools(tools))
            return reply

    def audio(self, turn_id: str, seq: int, data: bytes) -> dict:
        """ A chunk of audio of the client. """
        with self._mutex:
            state = self._states.get(turn_id)
            if state is None or not self._lock.is_active(turn_id):
                return {"status": "error", "error": "unknown_turn"}
            if state.phase != Phase.STREAMING:
                return {"status": "error", "error": "wrong_phase"}
            if not data or len(data) % 2 != 0 or len(data) > self._max_chunk_bytes:
                # What is not audio (16 bits) is not taken, but the turn goes on.
                self._lock.touch(turn_id)
                return {"status": "error", "error": "bad_audio"}

            result = self._lock.accept_seq(turn_id, seq)
            if result == SeqResult.OK:
                self._queue.put(self._make_item(bytes(data)))
            elif result == SeqResult.GAP:
                # Audio with a hole is not audio: it would be transcribed as something that nobody said.
                self._drop(turn_id, Outcome.FAILED)
                return {"status": "error", "error": "turn_gap"}
            elif result == SeqResult.UNKNOWN_TURN:
                return {"status": "error", "error": "unknown_turn"}
            # A DUPLICATE is a retry of the client: it is told it is fine.
            return {"status": "ok", "partial": self._partial()}

    async def end(self, turn_id: str, last_seq: int) -> dict:
        """
        The client finished speaking: waits for the transcription.

        The same call again (same turn, same last_seq) is a retry of a client that did not get the reply: it gets the same
        reply, waiting for the same transcription if it is not there yet. A different last_seq is another request.
        """
        with self._mutex:
            state = self._states.get(turn_id)
            if state is None or not self._lock.is_active(turn_id):
                return self._remembered_reply(turn_id, "end", last_seq) or {"status": "error", "error": "unknown_turn"}
            if state.phase == Phase.STREAMING:
                received = state.turn.next_seq
                if received == 0:
                    # Nothing was said: the context that was opened is closed, and there is nothing to wait for.
                    self._remember(state, end={"status": "empty"}, end_last_seq=last_seq)
                    self._drop(turn_id, Outcome.EMPTY)
                    return {"status": "empty"}
                if last_seq != received - 1:
                    self._lock.touch(turn_id)
                    return {"status": "error", "error": "missing_chunks", "received": received}

                state.phase = Phase.AWAITING_FINAL
                state.end_last_seq = last_seq
                state.final = asyncio.get_running_loop().create_future()
                self._queue.put(self._make_item(None))
                self._lock.touch(turn_id)
            elif state.phase in (Phase.AWAITING_FINAL, Phase.TRANSCRIBED) and last_seq == state.end_last_seq:
                self._log.info("🔁 The client repeats the end of its audio: it gets the same reply.")
                self._lock.touch(turn_id)
                if state.phase == Phase.TRANSCRIBED:
                    return state.end_reply
                # Else it joins the wait of the first call.
            else:
                return {"status": "error", "error": "wrong_phase"}

        # Shielded: when one of the calls that wait gives up, the others still have the future.
        text = await self._wait_for(state, asyncio.shield(state.final), self._transcription_timeout)

        with self._mutex:
            if state.end_reply is not None:
                # Another call of the same end got here first.
                return state.end_reply
            if not self._lock.is_active(turn_id):
                # It was cancelled or expired meanwhile: whoever did it tidied up.
                return {"status": "error", "error": "cancelled"}
            if text is _TIMEOUT:
                state.end_reply = {"status": "error", "error": "transcription_timeout"}
                self._drop(turn_id, Outcome.FAILED, final_pending=True)
                return state.end_reply
            if not text:
                state.end_reply = {"status": "empty"}
                self._remember(state, end=state.end_reply, end_last_seq=last_seq)
                self._finish(turn_id, Outcome.EMPTY)
                return state.end_reply
            state.phase = Phase.TRANSCRIBED
            state.transcription = text
            state.end_reply = {"status": "ok", "transcription": text}
            return state.end_reply

    async def answer(self, turn_id: str) -> dict:
        """
        Asks the chatbot with what the client said, and gives the turn back.

        The same call again is a retry of a client that did not get the reply: it waits for the same chatbot task, or gets
        the answer that the turn gave (kept for a while after the turn is over).
        """
        with self._mutex:
            state = self._states.get(turn_id)
            if state is None or not self._lock.is_active(turn_id):
                return self._remembered_reply(turn_id, "answer") or {"status": "error", "error": "unknown_turn"}
            if state.phase == Phase.TRANSCRIBED:
                state.phase = Phase.ANSWERING
                self._lock.touch(turn_id)
                state.answer_deadline = self._clock() + self._answer_timeout
                state.answer_task = asyncio.ensure_future(self._ask_for_turn(state))
            elif state.phase == Phase.ANSWERING:
                self._log.info("🔁 The client asks again for the answer: it waits for the same one.")
                self._lock.touch(turn_id)
            else:
                return {"status": "error", "error": "wrong_phase"}
            task = state.answer_task

        return await self._answer_step(turn_id, state, task)

    async def tool_result(self, turn_id: str, call_id: str, ok: bool, result=None, error: str = None) -> dict:
        """
        The client gives the result of a tool that it ran for the chatbot (see RemoteToolBroker). The reply is what `answer`
        gives: the next tool to run, or the answer. The same call again is a retry of a client that did not get the reply: the
        result is not taken twice, and it gets what comes next (the same call, if it was not answered yet).
        """
        with self._mutex:
            state = self._states.get(turn_id)
            if state is None or not self._lock.is_active(turn_id):
                return self._remembered_reply(turn_id, "answer") or {"status": "error", "error": "unknown_turn"}
            if state.phase != Phase.ANSWERING or self._broker is None:
                return {"status": "error", "error": "wrong_phase"}
            self._lock.touch(turn_id)
            task = state.answer_task

        status = self._broker.deliver(turn_id, call_id, ok, result, error)
        if status == "unknown":
            # It took too long and the chatbot went on without it: nothing to do with the result, but the client waits for the rest.
            self._log.warning(f"🟠 The result of the call [{call_id}] came when nobody waited for it: dropped.")
        return await self._answer_step(turn_id, state, task)

    async def _ask_for_turn(self, state: _TurnState):
        """ The chatbot answers for the client. The tools see whose turn it is (see RemoteToolBroker). """
        with turn_context(TurnContext(client_id=state.turn.client_id, turn_id=state.turn.turn_id)):
            return await self._host.ask_chatbot(state.transcription, state.turn.client_id)

    async def _wait_for_answer_or_call(self, state: _TurnState, task: asyncio.Future):
        """
        Waits for the answer of the chatbot or for a tool that it wants the client to run, keeping the lease alive.
        Gives ("call", the call) or ("result", what the chatbot gave: `_TIMEOUT` if it took too long, None if the turn was
        dropped). If the chatbot failed it raises, as `_wait_for` does.
        """
        turn_id = state.turn.turn_id
        timeout = max(0.0, state.answer_deadline - self._clock())
        # Shielded: when one of the calls that wait gives up, the others still have the task.
        if self._broker is None or not self._broker.is_open(turn_id):
            return "result", await self._wait_for(state, asyncio.shield(task), timeout)

        shield = asyncio.ensure_future(asyncio.shield(task))
        step = min(1.0, max(0.05, self._lock.lease_seconds / 4))
        try:
            call = await self._broker.wait_for_call(
                turn_id, until=shield, timeout=timeout, on_wait=lambda: self._lock.touch(turn_id), step=step)
            if call is not None:
                return "call", call
            if shield.done():
                # The answer, or the failure of the chatbot (raised here).
                return "result", None if shield.cancelled() else shield.result()
            return "result", (_TIMEOUT if self._lock.is_active(turn_id) else None)
        finally:
            if not shield.done():
                shield.cancel()

    async def _answer_step(self, turn_id: str, state: _TurnState, task: asyncio.Future) -> dict:
        """ What the client gets for `answer` or `tool_result`: a tool to run, or the answer of the chatbot (that ends the turn). """
        try:
            kind, result = await self._wait_for_answer_or_call(state, task)
        except Exception as e:
            with self._mutex:
                if state.answer_reply is None:
                    self._log.error(f"🛑 The chatbot failed answering a remote turn: {e}")
                    state.answer_reply = {"status": "error", "error": "chatbot_error"}
                    self._finish(turn_id, Outcome.FAILED)
                return state.answer_reply

        if kind == "call":
            # The chatbot wants the device to run a tool. The turn goes on: the client runs it and gives the result back.
            with self._mutex:
                if state.answer_reply is not None:
                    return state.answer_reply
                if not self._lock.is_active(turn_id):
                    return {"status": "error", "error": "cancelled"}
                self._lock.touch(turn_id)
            return {"status": "tool_call", **result}

        with self._mutex:
            if state.answer_reply is not None:
                # Another call of the same answer got here first.
                return state.answer_reply
            if not self._lock.is_active(turn_id):
                task.cancel()
                return {"status": "error", "error": "cancelled"}
            if result is _TIMEOUT:
                task.cancel()
                state.answer_reply = {"status": "error", "error": "answer_timeout"}
                self._finish(turn_id, Outcome.FAILED)
                return state.answer_reply
            if not isinstance(result, dict):
                state.answer_reply = {"status": "error", "error": "chatbot_error"}
                self._finish(turn_id, Outcome.FAILED)
                return state.answer_reply
            state.answer_reply = {"status": "ok", **result}
            self._remember(state, answer=state.answer_reply)
            self._finish(turn_id, Outcome.ANSWERED)
            return state.answer_reply

    def cancel(self, turn_id: str) -> dict:
        """ Always allowed, can be repeated. """
        with self._mutex:
            cancelled = turn_id in self._states and self._lock.is_active(turn_id)
            if cancelled:
                self._drop(turn_id, Outcome.CANCELLED)
            return {"status": "ok", "cancelled": cancelled}

    # ------------- The calls of Main -------------

    def tick(self):
        """ Every second: the turns of the clients that went silent are over. """
        with self._mutex:
            self._forget_old_replies()
            while True:
                expired = self._lock.take_expired()
                if expired is None:
                    return
                if expired.turn_id in self._states:
                    self._log.warning(f"🟠 The turn of [{expired.client_id}] expired: no news for too long.")
                    self._drop(expired.turn_id, Outcome.EXPIRED, already_released=True)

    def on_transcription_finished(self, text: str) -> bool:
        """
        The speech-to-text has a final transcription. Returns True if it was taken here (it is of a remote turn, or it is
        what is left of one that ended), False if it is for the local flow.
        """
        with self._mutex:
            state = self._current_state()
            if state is not None:
                if state.phase == Phase.AWAITING_FINAL and state.final is not None and not state.final.done():
                    state.final.set_result(text)
                else:
                    self._log.warning("🟠 A transcription arrived in the middle of a remote turn, but it is not its own: dropped.")
                return True
            return self._in_discard_window("transcription")

    def on_transcription_empty(self) -> bool:
        """ The same for a context that ended with nothing to process. """
        with self._mutex:
            state = self._current_state()
            if state is not None:
                if state.phase == Phase.AWAITING_FINAL and state.final is not None and not state.final.done():
                    state.final.set_result("")
                return True
            return self._in_discard_window("empty notice")

    def client_of(self, turn_id: str) -> str | None:
        """
        The client that has this turn (None if it is not the active one, nor one that is over and whose last replies are
        kept). Whoever is not that client cannot touch it.
        """
        with self._mutex:
            state = self._states.get(turn_id)
            if state is not None and self._lock.is_active(turn_id):
                return state.turn.client_id
            self._forget_old_replies()
            remembered = self._remembered.get(turn_id)
            return remembered.client_id if remembered is not None else None

    @property
    def transcription_timeout(self) -> float:
        return self._transcription_timeout

    @property
    def answer_timeout(self) -> float:
        return self._answer_timeout

    def has_turn(self) -> bool:
        with self._mutex:
            return self._current_state() is not None

    def snapshot(self) -> dict:
        return self._lock.snapshot()

    def close(self):
        """ Main is closing: the turn that is on is over, and no other starts. """
        with self._mutex:
            self._lock.set_closing()
            current = self._lock.current()
            if current is not None and current.turn_id in self._states:
                self._drop(current.turn_id, Outcome.CANCELLED)

    # ------------- Inside -------------

    def _current_state(self) -> _TurnState | None:
        current = self._lock.current()
        return self._states.get(current.turn_id) if current is not None else None

    def _in_discard_window(self, what: str) -> bool:
        if self._clock() < self._discard_until:
            self._log.info(f"🗑️ A {what} that belongs to a remote turn that is over: dropped.")
            return True
        return False

    MAX_REMEMBERED = 8

    def _remember(self, state: _TurnState, **replies):
        """ Keeps what the turn replied that ends it (an empty end, the answer), for a client that lost the reply. """
        self._forget_old_replies()
        entry = self._remembered.setdefault(
            state.turn.turn_id, _Remembered(client_id=state.turn.client_id, expires=self._clock() + self._reply_retention))
        for name, value in replies.items():
            setattr(entry, name, value)
        while len(self._remembered) > self.MAX_REMEMBERED:
            self._remembered.pop(next(iter(self._remembered)))

    def _forget_old_replies(self):
        now = self._clock()
        for turn_id in [t for t, entry in self._remembered.items() if entry.expires <= now]:
            del self._remembered[turn_id]

    def _remembered_reply(self, turn_id: str, call: str, last_seq: int = None) -> dict | None:
        """ The reply that a turn that is over gave to this call, if it was kept (and for `end`, to the same last_seq). """
        self._forget_old_replies()
        entry = self._remembered.get(turn_id)
        if entry is None:
            return None
        if call == "end":
            return entry.end if entry.end is not None and entry.end_last_seq == last_seq else None
        return entry.answer

    def _partial(self) -> str | None:
        try:
            return self._host.partial_transcription() or None
        except Exception:
            return None

    def _finish(self, turn_id: str, outcome: str):
        """ The turn ended by its own way: answered, or nothing was said. The pipeline is free, Main is told. """
        state = self._states.pop(turn_id, None)
        self._lock.release(turn_id)
        self._close_tools(turn_id)
        if state is not None:
            self._safely(lambda: self._host.end_remote_turn(state.turn, outcome))

    def _drop(self, turn_id: str, outcome: str, final_pending: bool = False, already_released: bool = False):
        """
        The turn ends before its own end (cancelled, expired, broken): the speech-to-text is reset, so what it had is not
        taken as the start of the next one. A final transcription that may still arrive is dropped by the router.
        """
        state = self._states.pop(turn_id, None)
        if state is None:
            return
        if not already_released:
            self._lock.release(turn_id)
        self._close_tools(turn_id)

        if state.phase == Phase.AWAITING_FINAL or final_pending:
            self._discard_until = self._clock() + self._discard_seconds
        if state.phase in (Phase.STREAMING, Phase.AWAITING_FINAL):
            self._safely(lambda: self._queue.put(SttMarker.RESET))
        if state.final is not None and not state.final.done():
            self._cancel_future(state.final)
        self._safely(lambda: self._host.end_remote_turn(state.turn, outcome))

    def _close_tools(self, turn_id: str):
        """ The turn is over: the tool that waits for the device (if any) is told that it is gone, so the chatbot is not left waiting. """
        if self._broker is not None:
            self._safely(lambda: self._broker.close(turn_id))

    @staticmethod
    def _cancel_future(future: asyncio.Future):
        """ The future belongs to the event loop of Main, and the cancel may come from the thread of the server: it is asked to the loop. """
        try:
            loop = future.get_loop()
            if loop.is_running() and not loop.is_closed():
                loop.call_soon_threadsafe(future.cancel)
                return
        except Exception:
            pass
        future.cancel()

    async def _wait_for(self, state: _TurnState, awaitable, timeout: float):
        """
        Waits for the future or the task, keeping the lease of the turn alive: the client is waiting for us, it is not
        silent. Returns `_TIMEOUT` if it takes more than `timeout`; None if the future was cancelled (the turn was dropped).
        """
        deadline = self._clock() + timeout
        # Often enough for the lease not to run out: a quarter of it, at most every second.
        step = min(1.0, max(0.05, self._lock.lease_seconds / 4))
        future = asyncio.ensure_future(awaitable)
        try:
            while not future.done():
                remaining = deadline - self._clock()
                if remaining <= 0:
                    return _TIMEOUT
                await asyncio.wait({future}, timeout=min(step, remaining))
                self._lock.touch(state.turn.turn_id)
            if future.cancelled():
                return None
            return future.result()
        finally:
            if not future.done():
                future.cancel()

    def _safely(self, action: callable):
        try:
            action()
        except Exception as e:
            self._log.error(f"🛑 Error tidying up a remote turn: {e}")


class _Timeout:
    def __repr__(self): return "<timeout>"
    def __bool__(self): return False


_TIMEOUT = _Timeout()
