"""
The turn of the Client, from its trigger button to the answer. See docs/client_turns.md.

Push to talk:
    press (idle)          asks Main for the turn and starts sending the audio
    release               the user finished: the audio ends, Main transcribes
    press (after release, audio not ended yet, or thinking)   cancels the turn (the answer is not wanted)
    press (speaking)      skips the speech, as the button does in Main

Voice (the listener decides when the user speaks, see client_listener.py; the button is not held):
    speech_started(pre_buffer)   the user started speaking: the turn is asked and the audio is kept from this very moment,
                                 so a slow or failing `start` loses nothing (until the queue is full)
    speech_ended()               the silence went on long enough: the audio ends, Main transcribes (no tail: the silence is the tail)
    press (while speaking, thinking)   cancels the turn; (speaking the answer) skips the speech. Idle presses are for the caller.
    Main hears nothing (`empty`): it is not an error. `turn_empty()` and the turn ends quietly, the caller goes on listening.

It is the state machine only: no hardware, no screen and no network of its own. The microservice `Client` (the calls to Main)
and the `ui` (what is shown, said, muted) are given, and the clock too, so everything is tested without a device.

Threads: the button callback and the audio callback are fast and never block (they only note what happened, or queue
audio). One worker thread per turn does the calls to Main, in order. The only call made out of that thread is the
cancel of a turn that waits for Main, so Main is free at once and the blocked call comes back by itself.

The `ui` has these methods:
    turn_starting()                      the button was pressed: the turn is being asked
    turn_connection_lost(kind, reply)    the turn could not be asked (the link is down) and the button is held: tell it now,
                                         the turn is asked again every second (no end of the turn: turn_failed comes at the release)
    turn_connection_back()               the link is back while the button is held: show it for a moment, the turn goes on
    turn_language(language)              (optional) the language that Main reports in its replies: follow it
    turn_started()                       granted: start listening (unmute the microphone, "speak now")
    turn_partial(text)                   what Main understands so far
    turn_audio_ended()                   the button was released: show at once that it was noticed (called from the
                                         button callback, so it must not block; the microphone is still open for the tail)
    turn_processing()                    the audio is over: stop listening, show the network
    turn_transcribed(question)           what Main understood
    turn_exit_requested(question)->bool  the text asks to close the application: it is not sent to the chatbot
    turn_goodbye(question)               say goodbye and close
    turn_answered(question, answer)->bool  react to the answer, say it. True if the conversation ended
    turn_interrupt_speech()              the button while it speaks
    turn_empty()                         voice only: Main heard nothing in what the listener took for speech. Nothing to show
    turn_failed(kind, reply)             something went wrong (`kind` is the error, or `busy`, `nothing_heard`, `network_slow`...)
    turn_over(outcome, conversation_ended)   the turn is done: `finished`, `cancelled`, `failed`, `empty` (voice) or `exit`
"""
from __future__ import annotations

import queue
import threading
import time


class TurnState:
    IDLE = "IDLE"
    STARTING = "STARTING"          # asking Main for the turn
    STREAMING = "STREAMING"        # the user speaks, the audio goes
    TRANSCRIBING = "TRANSCRIBING"  # the audio is over, Main transcribes
    ANSWERING = "ANSWERING"        # Main asks the chatbot
    SPEAKING = "SPEAKING"          # the answer is on its way to the user


class ButtonAction:
    START = "start"
    END = "end"
    CANCEL = "cancel"
    SKIP_SPEECH = "skip_speech"
    IGNORED = "ignored"


class _Stop(Exception):
    """ Unwinds the turn with its outcome. """
    def __init__(self, outcome: str):
        self.outcome = outcome


class ClientTurn:

    DEFAULT_QUEUE_SECONDS = 8
    DEFAULT_TAIL_SECONDS = 0.5
    # How long the worker sleeps waiting for audio.
    POLL_SECONDS = 0.05
    # A chunk that takes longer than this to send is logged.
    SLOW_CHUNK_SECONDS = 1.0
    # The longest audio of a turn.
    DEFAULT_MAX_SECONDS = 120
    # How long the pin must read "not held" before we believe the release event got lost: the event itself comes some
    #   tens of milliseconds after the pin changes (debounce), and it is the normal way to end the audio.
    DEFAULT_RELEASE_GRACE_SECONDS = 1.0
    # The errors of the link (see Client.TRANSPORT_ERRORS): only these are worth asking the turn again while the button is held.
    TRANSPORT_ERRORS = ("timeout", "unreachable")
    # While the button is held and the link is down: every how many seconds the turn is asked again, and how long the user
    #   sees that the link is back before the microphone opens.
    DEFAULT_START_RETRY_SECONDS = 1.0
    DEFAULT_CONNECTED_SECONDS = 1.0
    # When the audio waits because a call was slow, the backlog goes in fewer, bigger chunks (see `_next_chunk_size`). The most
    #   audio in one of them, and the most that Main takes in one chunk (RemoteTurnController.max_chunk_bytes).
    DEFAULT_BATCH_SECONDS = 1.5
    MAX_BATCH_BYTES = 64 * 1024
    # By voice, when the speech ended and the turn is still not granted (the link is down): how long it is still asked, as a
    #   last try to get the conversation through. The audio waits meanwhile. With the button it is asked while it is held.
    DEFAULT_SPEECH_RETRY_SECONDS = 5.0
    # The most tools that Main may ask this device for in one answer (a chatbot that loops must not keep the turn forever).
    MAX_TOOL_CALLS = 12

    def __init__(self, client, ui, sample_rate: int = 16000, queue_seconds: float = DEFAULT_QUEUE_SECONDS,
                 tail_seconds: float = DEFAULT_TAIL_SECONDS, logger=None, clock: callable = None, spawn: callable = None,
                 is_held: callable = None, max_seconds: float = DEFAULT_MAX_SECONDS,
                 release_grace_seconds: float = DEFAULT_RELEASE_GRACE_SECONDS,
                 start_retry_seconds: float = DEFAULT_START_RETRY_SECONDS, connected_seconds: float = DEFAULT_CONNECTED_SECONDS,
                 batch_seconds: float = DEFAULT_BATCH_SECONDS, speech_retry_seconds: float = DEFAULT_SPEECH_RETRY_SECONDS,
                 tool_host=None):
        """
        Args:
            client: The microservice `Client` (its turn calls).
            ui: What shows, says and mutes (see the top of this file).
            sample_rate (int): What the microphone records. It must be what Main asks for.
            queue_seconds (float): How much audio may wait to be sent. If the network is so slow that it fills, the turn is cancelled.
            tail_seconds (float): Audio kept after the user pressed to end, so the end of the sentence is not cut.
            logger: Something with `debug`, `info`, `warning` and `error`.
            clock (callable): Monotonic seconds. For the tests.
            spawn (callable): Runs a function in a thread. For the tests.
            is_held (callable): Tells if the button is down right now. While the audio goes it is read, so a release
                event that never arrived does not leave the turn hanging. None: only the release event ends it.
            max_seconds (float): The audio never goes longer than this. 0 or less: no limit.
            release_grace_seconds (float): The pin must read "not held" this long, without a release event, to end the audio.
            start_retry_seconds (float): With the link down and the button held, every how many seconds the turn is asked again.
            connected_seconds (float): When it works again, how long the user sees it before the microphone opens.
            batch_seconds (float): When audio waits (the link is slow), it goes in chunks of up to this many seconds instead of
                one by one. With nothing waiting nothing changes. 0 or less: always one chunk at a time.
            speech_retry_seconds (float): By voice, how long the turn is still asked after the speech ended without the turn
                being granted (a last try). 0: it fails at the end of the speech, as with the button.
            tool_host: The `ClientToolHost` that runs the tools of this device that Main's chatbot asks for (None: it offers none).
        """
        self._tool_host = tool_host
        self._speech_retry_seconds = max(0.0, float(speech_retry_seconds))
        self._last_try_until: float | None = None
        self._max_batch_bytes =min(int(self._bytes_of(batch_seconds, sample_rate)), self.MAX_BATCH_BYTES)
        self._start_retry_seconds = max(0.01, float(start_retry_seconds))
        self._connected_seconds = max(0.0, float(connected_seconds))
        self._is_held = is_held
        self._release_grace_seconds = float(release_grace_seconds or 0)
        self._not_held_since: float | None = None
        self._max_seconds = float(max_seconds or 0)
        self._client = client
        self._ui = ui
        self._sample_rate = int(sample_rate)
        self._max_queued_bytes = int(self._sample_rate * 2 * float(queue_seconds))
        self._tail_seconds = float(tail_seconds)
        self._log = logger
        self._clock = clock or time.monotonic
        self._spawn = spawn or self._spawn_thread

        self._lock = threading.RLock()
        self._state = TurnState.IDLE
        self._turn_id: str | None = None
        self._cancel_requested = False
        self._end_requested = False
        self._accepting = False
        self._overflow = False
        self._queue: queue.Queue = queue.Queue()
        self._queued_bytes = 0
        self._wakeup = threading.Event()
        self._thread: threading.Thread | None = None
        # The button is down and its press started the turn: only its release ends the audio.
        self._holding_button = False
        # The turn was started by the listener (speech), not by the button.
        self._voice = False

    def set_tool_host(self, tool_host) -> None:
        """ The host of the tools of this device, when it exists after the turn was created. Applies from the next turn. """
        self._tool_host = tool_host

    # ------------- What the callbacks tell -------------

    @property
    def state(self) -> str:
        return self._state

    def is_active(self) -> bool:
        return self._state != TurnState.IDLE

    def on_button(self) -> str:
        """ The trigger button was pressed. It does not block. Returns what it meant (`ButtonAction`). """
        with self._lock:
            state = self._state
            if state == TurnState.IDLE:
                self._reset_for_new_turn()
                self._state = TurnState.STARTING
                self._holding_button = True
                action = ButtonAction.START
            elif state in (TurnState.STARTING, TurnState.STREAMING):
                if not self._end_requested and not self._voice:
                    # Push to talk: the user is holding the button already, what ends the audio is its release.
                    self._debug(f"Button pressed while [{state}]: ignored (the release ends the audio).")
                    return ButtonAction.IGNORED
                # The user already let go, but the audio did not end yet (a stalled network blocks the worker), or the
                # turn is by voice and no button ends it: this press means "forget it". Without it the button would
                # look dead until the network answers.
                self._cancel_requested = True
                turn_id = self._turn_id
                action = ButtonAction.CANCEL
            elif state in (TurnState.TRANSCRIBING, TurnState.ANSWERING):
                self._cancel_requested = True
                turn_id = self._turn_id
                action = ButtonAction.CANCEL
            elif state == TurnState.SPEAKING:
                action = ButtonAction.SKIP_SPEECH
            else:
                self._debug(f"Button pressed while [{state}]: ignored.")
                return ButtonAction.IGNORED

        if action == ButtonAction.START:
            self._spawn(self._run)
        elif action == ButtonAction.CANCEL:
            # Main is waiting for the audio, the transcription or the chatbot: free now, the blocked call comes back by itself.
            self._debug("Button pressed while waiting for Main: cancelling the turn.")
            self._cancel_on_main(turn_id)
            self._wakeup.set()
        elif action == ButtonAction.SKIP_SPEECH:
            self._ui.turn_interrupt_speech()
        return action

    def on_button_released(self) -> str:
        """
        The trigger button was released. It does not block. Only the release of the press that started the turn counts:
        the audio ends (after the tail). A release that arrives while the turn is still being asked is remembered, so a
        quick tap ends the audio as soon as it starts.
        """
        with self._lock:
            if not self._holding_button:
                return ButtonAction.IGNORED
            self._holding_button = False
            if self._state not in (TurnState.STARTING, TurnState.STREAMING):
                return ButtonAction.IGNORED
            self._end_requested = True
            self._wakeup.set()
        # Out of the lock and before the worker does anything: the user sees at once that the release was noticed,
        # even if the worker is blocked in a call to a network that does not answer.
        try:
            self._ui.turn_audio_ended()
        except Exception as e:
            self._warn(f"turn_audio_ended failed: {e}")
        return ButtonAction.END

    def speech_started(self, pre_buffer=()) -> str:
        """
        Voice: the listener heard the user start to speak. It does not block. The turn is asked, and the audio (the
        `pre_buffer`, then what `feed` brings) is kept from now on, even before Main grants the turn.
        Returns `ButtonAction.START`, or `IGNORED` if a turn is in course (the listener should be muted then).
        """
        with self._lock:
            if self._state != TurnState.IDLE:
                self._debug(f"Speech heard while [{self._state}]: ignored.")
                return ButtonAction.IGNORED
            self._reset_for_new_turn(voice=True)
            self._state = TurnState.STARTING
            self._accepting = True
            for block in pre_buffer or ():
                self._enqueue(bytes(block))
        self._spawn(self._run)
        return ButtonAction.START

    def speech_ended(self) -> str:
        """
        Voice: the listener heard the user stop speaking. It does not block. The audio ends (without tail). If the turn
        is still being asked, it is remembered: the audio waiting goes as soon as the turn starts.
        """
        with self._lock:
            if not self._voice or self._state not in (TurnState.STARTING, TurnState.STREAMING) or self._end_requested:
                return ButtonAction.IGNORED
            self._end_requested = True
            self._wakeup.set()
        try:
            self._ui.turn_audio_ended()
        except Exception as e:
            self._warn(f"turn_audio_ended failed: {e}")
        return ButtonAction.END

    def feed(self, data) -> None:
        """ A block of audio from the microphone (raw 16 bit mono). Called from the audio thread: it never blocks. """
        if not self._accepting:
            return
        with self._lock:
            self._enqueue(bytes(data))
        self._wakeup.set()

    def _enqueue(self, data: bytes) -> None:
        """ Queues a block if the network keeps up (the lock is held by the caller). Otherwise the turn is over. """
        if self._queued_bytes + len(data) > self._max_queued_bytes:
            # The network does not keep up. What is lost cannot be recovered: the turn is over.
            self._overflow = True
            return
        self._queued_bytes += len(data)
        self._queue.put(data)

    def close(self, timeout: float = 5):
        """ The application closes: a turn in course is cancelled, so Main is not left waiting for it. """
        with self._lock:
            if self._state == TurnState.IDLE:
                return
            self._cancel_requested = True
            self._accepting = False
            turn_id = self._turn_id
        self._cancel_on_main(turn_id)
        self._wakeup.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)

    # ------------- The turn -------------

    def _reset_for_new_turn(self, voice: bool = False):
        self._voice = voice
        self._last_try_until = None
        self._turn_id = None
        self._cancel_requested = False
        self._end_requested = False
        self._accepting = False
        self._overflow = False
        self._queue = queue.Queue()
        self._queued_bytes = 0
        self._wakeup.clear()

    def _spawn_thread(self, target: callable):
        self._thread = threading.Thread(target=target, name="client-turn", daemon=True)
        self._thread.start()

    def _run(self):
        outcome, ended = "failed", False
        try:
            try:
                ended, outcome = self._turn()
            except _Stop as stop:
                outcome = stop.outcome
            except Exception as e:
                self._error(f"The turn failed: {e}")
                turn_id = self._turn_id
                if turn_id is not None and not self._cancel_requested:
                    self._cancel_on_main(turn_id)
                if not self._cancel_requested:
                    self._safely(self._ui.turn_failed, "internal_error", {"error": str(e)})
                outcome = "cancelled" if self._cancel_requested else "failed"
        finally:
            with self._lock:
                self._accepting = False
            try:
                self._ui.turn_over(outcome, ended)
            except Exception as e:
                self._error(f"turn_over failed: {e}")
            with self._lock:
                self._state = TurnState.IDLE
                self._turn_id = None

    def _turn(self) -> tuple[bool, str]:
        self._ui.turn_starting()

        # 1. The turn
        reply = self._start()
        self._report_language(reply)
        turn_id = reply["turn_id"]
        audio = reply.get("audio") or {}
        with self._lock:
            self._turn_id = turn_id
        if int(audio.get("sample_rate", self._sample_rate)) != self._sample_rate:
            self._error(f"Main asks for {audio.get('sample_rate')} Hz and the microphone is at {self._sample_rate} Hz.")
            self._fail({"status": "error", "error": "format_mismatch"}, turn_id)
        chunk_bytes = max(int(audio.get("chunk_bytes") or 4000) // 2 * 2, 2)

        # 2. The audio, while the user speaks
        with self._lock:
            if self._cancel_requested:
                self._cancel_on_main(turn_id)
                raise _Stop("cancelled")
            self._state = TurnState.STREAMING
            self._accepting = True
        self._ui.turn_started()
        sent = self._stream(turn_id, chunk_bytes)

        # 3. The audio is over: the transcription
        with self._lock:
            self._accepting = False
            if self._cancel_requested:
                raise _Stop("cancelled")
            self._state = TurnState.TRANSCRIBING
        if sent == 0:
            self._ignore_empty(turn_id)
            self._fail({"status": "empty"}, turn_id)
        self._ui.turn_processing()
        began = self._clock()
        reply = self._client.end_turn(turn_id, sent - 1)
        self._debug(f"⏱️ end_turn: {reply.get('status')} in {self._clock() - began:.2f}s ({sent} chunks sent)")
        self._stop_if_cancelled()
        if reply.get("status") == "empty":
            # Main is free already: nothing to cancel.
            self._ignore_empty()
            self._fail(reply)
        if reply.get("status") != "ok":
            self._fail(reply, turn_id)
        question = reply.get("transcription") or ""
        self._ui.turn_transcribed(question)

        # The text may ask to close the application: then the chatbot is not asked.
        if self._ui.turn_exit_requested(question):
            self._cancel_on_main(turn_id)
            with self._lock:
                self._state = TurnState.SPEAKING
            self._ui.turn_goodbye(question)
            return True, "exit"

        # 4. The answer
        with self._lock:
            self._state = TurnState.ANSWERING
        began = self._clock()
        reply = self._client.answer(turn_id)
        self._debug(f"⏱️ answer: {reply.get('status')} in {self._clock() - began:.2f}s")
        self._stop_if_cancelled()
        reply = self._run_tool_calls(turn_id, reply)
        if reply.get("status") != "ok":
            self._fail(reply, turn_id)
        self._report_language(reply)

        # 5. To the user
        with self._lock:
            if self._cancel_requested:
                raise _Stop("cancelled")
            self._state = TurnState.SPEAKING
        ended = bool(self._ui.turn_answered(question, reply))
        return ended, "finished"

    def _report_language(self, reply: dict) -> None:
        """ Main tells its language in the replies. The application follows it (`turn_language`, optional in the UI). """
        language = reply.get("language")
        hook = getattr(self._ui, "turn_language", None)
        if isinstance(language, str) and language and callable(hook):
            self._safely(hook, language)

    def _run_tool_calls(self, turn_id: str, reply: dict) -> dict:
        """
        While the chatbot of Main needs a tool of this device, the answer is a `tool_call`: it is run here, its result goes
        back, and the reply to that is the next event (another call or the answer). Whatever happens to the tool, the result
        is sent (as a failure) so Main never waits for nothing. A call that came twice is answered twice with the same result.
        """
        done: dict = {}
        calls = 0
        while reply.get("status") == "tool_call":
            calls += 1
            if calls > self.MAX_TOOL_CALLS:
                self._warn(f"Main asked for more than {self.MAX_TOOL_CALLS} tools in one turn: giving up.")
                self._fail({"status": "error", "error": "too_many_tool_calls"}, turn_id)
            call_id, name = reply.get("call_id"), reply.get("name")
            if not isinstance(call_id, str):
                self._fail({"status": "error", "error": "bad_tool_call"}, turn_id)
            if call_id not in done:
                if self._tool_host is None:
                    done[call_id] = (False, None, "not_offered")
                else:
                    began = self._clock()
                    done[call_id] = self._tool_host.run(name, reply.get("args"))
                    self._debug(f"⏱️ tool {name}: {'ok' if done[call_id][0] else done[call_id][2]} in {self._clock() - began:.2f}s")
            ok, result, error = done[call_id]
            self._stop_if_cancelled()
            reply = self._client.tool_result(turn_id, call_id, ok, result, error)
            self._stop_if_cancelled()
        return reply

    def _ignore_empty(self, turn_id: str = None):
        """
        Voice: what the listener took for speech was only noise, or Main understood nothing. It is not an error: the turn
        (given back to Main if it was granted and is still open) ends quietly and the caller goes on listening.
        The button does not get here: its user asked for the turn, and is told that nothing was heard.
        """
        if not self._voice:
            return
        if self._cancel_requested:
            raise _Stop("cancelled")
        if turn_id is not None:
            self._cancel_on_main(turn_id)
        self._debug("Nothing was heard in what the listener took for speech: ignored.")
        self._safely(self._ui.turn_empty)
        raise _Stop("empty")

    def _start_call(self) -> dict:
        """ The call to Main for the turn, with the tools that this device offers (if it offers any). """
        offered = self._tool_host.offered() if self._tool_host is not None else []
        return self._client.start_turn(tools=offered) if offered else self._client.start_turn()

    @staticmethod
    def _granted(reply: dict) -> bool:
        return reply.get("status") == "ok" and bool(reply.get("turn_id"))

    def _start(self) -> dict:
        """
        Asks Main for the turn. If the link is down while the user holds the button, the user is told at once (not at the
        release) and the turn is asked again every second while the button stays down: when the link comes back
        the user sees it and goes on without pressing again. Anything that Main says is final, as always.
        """
        began = self._clock()
        reply = self._start_call()
        self._debug(f"⏱️ start_turn: {reply.get('status')} in {self._clock() - began:.2f}s")
        if self._granted(reply):
            return reply
        if reply.get("error") not in self.TRANSPORT_ERRORS or not self._is_held_for_the_turn():
            self._fail(reply)

        if self._voice:
            self._warn(f"The turn could not be asked [{reply.get('error')}]: it is asked again while the speech goes on "
                       f"and for {self._speech_retry_seconds:g} s after it ends.")
        else:
            self._warn(f"The turn could not be asked [{reply.get('error')}]: the button is held, so it is asked again until it is released.")
        self._safely(self._ui.turn_connection_lost, reply.get("error"), reply)
        while True:
            self._check_the_button_still_asks(reply)
            self._wakeup.wait(timeout=self._start_retry_seconds)
            self._wakeup.clear()
            self._check_the_button_still_asks(reply)
            reply = self._start_call()
            if self._granted(reply):
                self._debug("The connection is back while the button is held: the turn goes on.")
                self._safely(self._ui.turn_connection_back)
                # So the user sees it before the "speak now". A release or a cancel ends the wait.
                self._wakeup.wait(timeout=self._connected_seconds)
                self._wakeup.clear()
                return reply
            if reply.get("error") not in self.TRANSPORT_ERRORS:
                self._fail(reply)

    def _is_held_for_the_turn(self) -> bool:
        """
        The user still asks for the turn: the button is held, or (voice) the speech goes on, and after its end for the
        `speech_retry_seconds` of the last try.
        """
        with self._lock:
            if self._cancel_requested:
                return False
            if self._voice:
                if not self._end_requested:
                    return True
                if self._last_try_until is None:
                    self._last_try_until = self._clock() + self._speech_retry_seconds
                return self._clock() < self._last_try_until
            return self._holding_button and not self._end_requested

    def _check_the_button_still_asks(self, last_reply: dict):
        """
        Between the attempts to start: a cancel ends the turn, a release (or a pin that is up, or the end of the speech)
        fails it as it always did. By voice the audio waits meanwhile, and if the queue fills the turn fails too.
        """
        if self._cancel_requested:
            raise _Stop("cancelled")
        if self._overflow:
            self._fail({"status": "error", "error": "network_slow"})
        self._end_if_not_held_or_too_long(self._clock())
        if not self._is_held_for_the_turn():
            self._fail(last_reply)

    def _stream(self, turn_id: str, chunk_bytes: int) -> int:
        """ Sends the audio as it comes until the user releases the button. Returns how many chunks were sent. """
        buffer, seq, last_partial, end_deadline = bytearray(), 0, "", None
        began = self._clock()
        self._not_held_since = None
        while True:
            if self._cancel_requested:
                raise _Stop("cancelled")
            if self._overflow:
                self._fail({"status": "error", "error": "network_slow"}, turn_id)
            if not self._end_requested:
                self._end_if_not_held_or_too_long(began)

            if self._end_requested and end_deadline is None:
                # By voice the silence that ended the speech is the tail.
                end_deadline = self._clock() + (0 if self._voice else self._tail_seconds)
            finishing = end_deadline is not None and self._clock() >= end_deadline

            drained = self._drain_into(buffer)
            while len(buffer) >= chunk_bytes:
                size = self._next_chunk_size(len(buffer), chunk_bytes)
                seq, last_partial = self._send(turn_id, seq, bytes(buffer[:size]), last_partial)
                del buffer[:size]
                # What waited while the call took its time is in the queue now.
                self._drain_into(buffer)

            if finishing:
                # What is left of the last block goes too (whole samples only).
                drained = self._drain_into(buffer)
                rest = bytes(buffer[:len(buffer) // 2 * 2])
                if rest:
                    seq, last_partial = self._send(turn_id, seq, rest, last_partial)
                return seq

            if not drained:
                self._wakeup.wait(timeout=self.POLL_SECONDS)
                self._wakeup.clear()

    @staticmethod
    def _bytes_of(seconds: float, sample_rate: int) -> int:
        """ Bytes of whole samples (16 bit mono) in some seconds. """
        return max(int(float(seconds or 0) * int(sample_rate)), 0) * 2

    def _next_chunk_size(self, waiting: int, chunk_bytes: int) -> int:
        """
        How many bytes go in the next chunk. Normally the size that Main asks (`chunk_bytes`). When more than that is waiting
        the link was slow, and sending the backlog one chunk per call would only make it slower (every call costs a round
        trip): it goes in one call, in whole chunks of Main's size, up to `batch_seconds`. Main takes any size up to its limit.
        """
        fits = self._max_batch_bytes // chunk_bytes
        return chunk_bytes * max(min(waiting // chunk_bytes, fits), 1)

    def _end_if_not_held_or_too_long(self, began: float):
        """ The safety nets of the release: the button is read (its event may be lost), and the audio has a limit. """
        reason = None
        if self._is_held is not None and not self._voice:
            try:
                held = bool(self._is_held())
            except Exception as e:
                self._warn(f"Could not read the button: {e}")
                held = True
            if held:
                self._not_held_since = None
            else:
                now = self._clock()
                if self._not_held_since is None:
                    self._not_held_since = now
                # The release event normally arrives within a few tens of ms: only a pin that stays up is a lost event.
                if now - self._not_held_since >= self._release_grace_seconds:
                    reason = "The button is not held anymore but its release did not arrive: ending the audio."
        if reason is None and self._max_seconds > 0 and self._clock() - began > self._max_seconds:
            reason = f"The audio reached the limit of {self._max_seconds:g}s: ending it."
        if reason is not None:
            self._warn(reason)
            with self._lock:
                self._holding_button = False
                self._end_requested = True

    def _drain_into(self, buffer: bytearray) -> bool:
        got = False
        while True:
            try:
                data = self._queue.get_nowait()
            except queue.Empty:
                return got
            with self._lock:
                self._queued_bytes -= len(data)
            buffer.extend(data)
            got = True

    def _send(self, turn_id: str, seq: int, data: bytes, last_partial: str) -> tuple[int, str]:
        began = self._clock()
        reply = self._client.send_audio(turn_id, seq, data)
        took = self._clock() - began
        if took > self.SLOW_CHUNK_SECONDS:
            # A chunk is 1/8 s of audio: if sending it takes long the queue grows, and the network is the suspect.
            self._warn(f"The chunk {seq} took {took:.2f}s to send ({reply.get('status')}).")
        if self._cancel_requested:
            raise _Stop("cancelled")
        if reply.get("status") != "ok":
            self._fail(reply, turn_id)
        partial = reply.get("partial") or ""
        if partial and partial != last_partial:
            self._safely(self._ui.turn_partial, partial)
            last_partial = partial
        return seq + 1, last_partial

    # ------------- Failing and cancelling -------------

    def _stop_if_cancelled(self):
        if self._cancel_requested:
            raise _Stop("cancelled")

    def _fail(self, reply: dict, turn_id: str = None):
        """ Tells the user what went wrong, gives the turn back to Main if it was granted, and unwinds. """
        if self._cancel_requested:
            raise _Stop("cancelled")
        if turn_id is not None:
            self._cancel_on_main(turn_id)
        status = reply.get("status")
        kind = {"busy": "busy", "empty": "nothing_heard"}.get(status) or reply.get("error") or "unknown"
        self._warn(f"The turn failed: [{kind}] {reply}")
        self._safely(self._ui.turn_failed, kind, reply)
        raise _Stop("failed")

    def _cancel_on_main(self, turn_id: str | None):
        if turn_id is None:
            return
        try:
            self._client.cancel(turn_id)
        except Exception as e:
            self._error(f"The cancel of the turn [{turn_id}] failed: {e}")

    def _safely(self, function: callable, *args):
        try:
            function(*args)
        except Exception as e:
            self._error(f"The screen failed in {getattr(function, '__name__', function)}: {e}")

    # ------------- Logging -------------

    def _debug(self, message: str):
        if self._log is not None:
            self._log.debug(message)

    def _warn(self, message: str):
        if self._log is not None:
            self._log.warning("🟠 " + message)

    def _error(self, message: str):
        if self._log is not None:
            self._log.error("🛑 " + message)
