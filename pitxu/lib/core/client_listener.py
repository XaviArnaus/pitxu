"""
The ears of the Client when it listens by itself (`client.listening: vad`): a voice activity detector (VAD) decides when the
user starts and stops speaking, so no button has to be held.

Threads. The microphone callback must be fast: if it is late, sounddevice drops the audio without a word. So the callback
only calls `feed()`, which checks a flag and queues the block. One worker thread takes the blocks, makes them the size the
VAD wants, feeds it and tells what it found through plain callbacks (they are called from the worker, and must not block
either: they queue or note, they never call the network).

    on_speech_start(pre_buffer: list[bytes])   the user starts speaking; the audio just before the start comes with it
    on_audio(chunk: bytes)                     audio of the speech, in order
    on_speech_end()                            the silence went on long enough: the user finished

The window. Nothing is listened to unless the window is open: `listen()` opens it (with a clean VAD, and without any audio
from before) and `mute()` closes it. That is how the microphone stays deaf while the Client thinks or speaks, so it does
not hear itself. Every window has a generation number, and a block of an older window is thrown away when the worker
reaches it, so nothing of the muted time reaches the VAD, however late the worker is.

The VAD is `rms_vad` (the one that Main uses), imported only when it is needed.
"""
import queue
import threading
import time


class ClientListener:

    DEFAULT_THRESHOLD = 0.7
    DEFAULT_ATTACK_SECONDS = 0.05
    DEFAULT_RELEASE_SECONDS = 1.2
    DEFAULT_CHUNK_SAMPLES = 1024
    # How many blocks may wait for the worker. The microphone gives about 15 per second: this is a few seconds. If it
    #   fills the worker is stuck, and the block is dropped (counted, never waited for).
    DEFAULT_QUEUE_BLOCKS = 100
    THREAD_NAME = "ClientVAD"
    POLL_SECONDS = 0.5
    # A sound that is still below the minimum level after this long is not speech (a fan, a hum): it is dropped.
    MAX_UNCONFIRMED_SECONDS = 4.0

    _RESET = "reset"

    def __init__(self, on_speech_start: callable, on_audio: callable, on_speech_end: callable, sample_rate: int = 16000,
                 threshold: float = DEFAULT_THRESHOLD, attack_seconds: float = DEFAULT_ATTACK_SECONDS,
                 release_seconds: float = DEFAULT_RELEASE_SECONDS, chunk_samples: int = DEFAULT_CHUNK_SAMPLES,
                 queue_blocks: int = DEFAULT_QUEUE_BLOCKS, logger=None, clock: callable = None, vad_factory: callable = None,
                 should_skip: callable = None, guard_seconds: float = 0.0, min_peak_level: float = 0.0,
                 adapt_up_rate: float = None):
        """
        Args:
            on_speech_start, on_audio, on_speech_end: What is told (see the top of this file), from the worker thread.
            sample_rate (int): What the microphone records (16 bit mono).
            threshold, attack_seconds, release_seconds: The VAD settings (see `rms_vad.VADConfig`).
            chunk_samples (int): Samples per chunk that the VAD takes. The blocks of the microphone are cut to this size.
            queue_blocks (int): Blocks that may wait for the worker.
            logger: Something with `debug`, `info`, `warning` and `error`.
            clock (callable): Monotonic seconds. For the tests.
            vad_factory (callable): `factory(threshold, attack, release, sample_rate, chunk_samples)` returns the VAD. For the tests.
            should_skip (callable): Asked by the worker for every block: True while the Client itself makes noise (it speaks), so
                it does not hear itself. The block is dropped, and the guard starts.
            guard_seconds (float): Audio dropped after the Client stopped making noise (the echo of the room), and after the
                window opens (the stream is starting).
            min_peak_level (float): The VAD triggers on any sound a little above the room (its threshold adapts to it down to
                ~0.03). A speech is only told once it gets this loud (0 to 1, the `rms_level` of the VAD); until then it is
                held here, and if it ends (or goes on for `MAX_UNCONFIRMED_SECONDS`) without getting there it is a noise: dropped,
                with no network call. 0: every speech is told at once.
        """
        self._min_peak = max(0.0, float(min_peak_level or 0))
        self._confirmed = True
        self._ignoring = False
        self._held_pre: list = []
        self._held_chunks: list = []
        self._should_skip = should_skip
        self._guard_seconds = max(0.0, float(guard_seconds or 0))
        self._quiet_until = 0.0
        self._on_speech_start, self._on_audio, self._on_speech_end = on_speech_start, on_audio, on_speech_end
        self._chunk_bytes = max(int(chunk_samples), 1) * 2
        self._log = logger
        self._clock = clock or time.monotonic
        self._settings = (float(threshold), float(attack_seconds), float(release_seconds), int(sample_rate), int(chunk_samples))
        self._adapt_up_rate = float(adapt_up_rate) if adapt_up_rate else None
        self._vad_factory = vad_factory or self._build_rms_vad
        self._vad = None

        self._queue: queue.Queue = queue.Queue(maxsize=max(int(queue_blocks), 1))
        self._open = False
        self._generation = 0
        self._dropped = 0
        self._thread: threading.Thread | None = None

        # Only the worker touches these.
        self._pending = bytearray()
        self._speaking = False
        self._peak = 0.0
        self._speech_began = 0.0
        self._last_loud = 0.0
        self._trace, self._trace_at = (float("inf"), 0.0, 0), 0.0
        self._window_began = 0.0
        self._window = {}

    # ------------- What the microphone callback calls -------------

    def feed(self, data) -> None:
        """ A block of audio from the microphone (raw 16 bit mono). Called from the audio thread: it never blocks. """
        if not self._open:
            return
        try:
            self._queue.put_nowait((self._generation, bytes(data)))
        except queue.Full:
            self._dropped += 1

    # ------------- The window and the thread -------------

    def start(self) -> None:
        """ Starts the worker. It sleeps (blocked on the queue) until there is audio. """
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._work, name=self.THREAD_NAME, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """ Closes the window and ends the worker. """
        self._open = False
        thread, self._thread = self._thread, None
        if thread is None:
            return
        self._generation += 1
        self._empty_queue()
        self._queue.put(None)
        thread.join(timeout=2)

    def listen(self) -> None:
        """ Opens the window: from now on the audio is heard, with a clean VAD and nothing from before. """
        self._generation += 1
        self._open = True
        self._post_reset()

    def mute(self) -> None:
        """ Closes the window: the audio is not heard, and what is waiting is thrown away. """
        self._open = False
        self._generation += 1
        self._post_reset()

    def _post_reset(self):
        """ The order to start over. It never waits, not even when the worker itself asks (a callback muting the window). """
        item = (self._generation, self._RESET)
        try:
            self._queue.put_nowait(item)
        except queue.Full:
            # The worker is behind: all that waits is older than this order and is thrown away anyway.
            self._empty_queue()
            try:
                self._queue.put_nowait(item)
            except queue.Full:
                pass

    @property
    def is_listening(self) -> bool:
        return self._open

    def _empty_queue(self):
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                return

    def _work(self):
        while True:
            try:
                item = self._queue.get(timeout=self.POLL_SECONDS)
            except queue.Empty:
                continue
            if item is None:
                return
            try:
                self._handle(*item)
            except Exception as e:   # the worker must not die: the ears would be gone without a word
                self._warn(f"The listener failed with a block: {e!r}")

    # ------------- The worker: blocks into events into callbacks -------------

    def _handle(self, generation: int, block) -> None:
        """ One item of the queue: a block of audio, or the order to start over. Only the worker calls it. """
        if block is self._RESET:
            self._start_over()
            return
        if generation != self._generation or not self._open:
            return          # from a window that is over
        now = self._clock()
        skipping = self._skipping()
        if skipping:
            self._quiet_until = now + self._guard_seconds
        if skipping or now < self._quiet_until:
            self._pending.clear()
            return
        self._pending.extend(block)
        while len(self._pending) >= self._chunk_bytes:
            chunk = bytes(self._pending[:self._chunk_bytes])
            del self._pending[:self._chunk_bytes]
            self._feed_the_vad(chunk)

    def _start_over(self):
        """ A window opens or closes: the VAD and the leftovers of the audio are forgotten, and what the window heard is said. """
        self._report_window()
        self._pending.clear()
        self._speaking = False
        self._confirmed, self._ignoring = True, False
        self._held_pre, self._held_chunks = [], []
        if self._vad is not None:
            self._vad.reset()
        self._window_began = self._clock()
        # The microphone is starting, or the Client just stopped speaking: the first moments are not the user.
        self._quiet_until = self._window_began + self._guard_seconds if self._open else 0.0
        self._window = {"blocks": 0, "utterances": 0, "noise_peak": 0.0}

    def _feed_the_vad(self, chunk: bytes):
        if self._vad is None:
            self._vad = self._vad_factory(*self._settings)
        self._window["blocks"] = self._window.get("blocks", 0) + 1
        for event in self._vad.feed(chunk):
            self._on_event(event)
        # For the log of the end of a speech: when the sound was last above the threshold of the VAD.
        level = getattr(self._vad, "current_level", None)
        threshold = getattr(self._vad, "threshold", None)
        if self._speaking and isinstance(level, (int, float)) and isinstance(threshold, (int, float)) and level >= threshold:
            self._last_loud = self._clock()
        self._trace_level(level, threshold)
        if not self._speaking:
            level = getattr(self._vad, "current_level", None)
            if isinstance(level, (int, float)):
                self._window["noise_peak"] = max(self._window.get("noise_peak", 0.0), float(level))

    TRACE_SECONDS = 0.5

    def _trace_level(self, level, threshold):
        """
        While a speech lasts, one line of the log every `TRACE_SECONDS` with the quietest and the loudest block of that time and the
        threshold of the VAD: it tells whether a speech that is cut had a voice under the threshold, or the threshold went up.
        """
        if not self._speaking or not isinstance(level, (int, float)):
            return
        low, high, count = self._trace
        self._trace = (min(low, level), max(high, level), count + 1)
        now = self._clock()
        if now - self._trace_at >= self.TRACE_SECONDS:
            low, high, count = self._trace
            self._debug(f"Level {low:.3f} to {high:.3f} in {count} blocks, threshold "
                        f"{threshold:.3f}" if isinstance(threshold, (int, float)) else f"Level {low:.3f} to {high:.3f}")
            self._trace, self._trace_at = (float("inf"), 0.0, 0), now

    def _on_event(self, event):
        kind = getattr(event.type, "name", event.type)
        level = float(getattr(event, "rms_level", 0.0) or 0.0)
        if kind == "SPEECH_START":
            self._speaking, self._peak, self._speech_began = True, level, self._clock()
            self._last_loud = self._speech_began
            self._trace, self._trace_at = (float("inf"), 0.0, 0), self._speech_began
            self._ignoring = False
            self._held_pre, self._held_chunks = list(getattr(event, "pre_buffer", None) or []), []
            self._confirmed = self._min_peak <= 0 or level >= self._min_peak
            if self._confirmed:
                self._debug(f"Speech starts (level {level:.2f}, threshold {self._threshold_now()}).")
                self._tell_the_start()
            else:
                self._debug(f"A sound starts (level {level:.2f}, threshold {self._threshold_now()}): it is held until "
                            f"it gets to {self._min_peak:.2f}.")
        elif kind == "AUDIO":
            if not self._speaking or self._ignoring:
                return
            self._peak = max(self._peak, level)
            if self._confirmed:
                self._call(self._on_audio, event.chunk)
                return
            self._held_chunks.append(event.chunk)
            if level >= self._min_peak:
                self._confirmed = True
                self._debug(f"Speech confirmed (level {level:.2f}) after {self._clock() - self._speech_began:.1f}s.")
                self._tell_the_start()
            elif self._clock() - self._speech_began > self.MAX_UNCONFIRMED_SECONDS:
                self._ignoring = True
                self._held_pre, self._held_chunks = [], []
                self._debug(f"A sound that lasts over {self.MAX_UNCONFIRMED_SECONDS:g}s and never reaches "
                            f"{self._min_peak:.2f} (peak {self._peak:.2f}) is not speech: dropped.")
        elif kind in ("SPEECH_END", "SPEECH_TIMEOUT"):
            if not self._speaking:
                return
            self._speaking = False
            took = self._clock() - self._speech_began
            if not self._confirmed or self._ignoring:
                self._window["noises"] = self._window.get("noises", 0) + 1
                self._held_pre, self._held_chunks = [], []
                self._info(f"Noise ignored ({kind}): {took:.1f}s, peak level {self._peak:.2f}, minimum {self._min_peak:.2f}, "
                           f"threshold {self._threshold_now()}.")
                return
            self._window["utterances"] = self._window.get("utterances", 0) + 1
            # `quiet` is how long the sound was below the threshold when the VAD ended the speech: it should be the release.
            quiet = self._clock() - self._last_loud
            self._info(f"Speech ends ({kind}): {took:.1f}s, peak level {self._peak:.2f}, threshold {self._threshold_now()}, "
                       f"quiet for {quiet:.1f}s (release {self._settings[2]:g}s).")
            self._call(self._on_speech_end)

    def _tell_the_start(self):
        """ The speech is confirmed: its start with the pre-buffer, then what was held while it was not (in order). """
        pre, held = self._held_pre, self._held_chunks
        self._held_pre, self._held_chunks = [], []
        self._call(self._on_speech_start, pre)
        for chunk in held:
            self._call(self._on_audio, chunk)

    def _report_window(self):
        window = self._window
        if not window or not window.get("blocks"):
            self._window = {}
            return
        dropped, self._dropped = self._dropped, 0
        line = (f"Listening window over: {self._clock() - self._window_began:.1f}s, {window['blocks']} blocks, "
                f"{window['utterances']} speeches, {window.get('noises', 0)} noises ignored, "
                f"loudest silence {window['noise_peak']:.2f}, threshold {self._threshold_now()}")
        if dropped:
            self._warn(f"{line}. {dropped} blocks were dropped: the listener was too slow.")
        else:
            self._debug(line + ".")

    def _skipping(self) -> bool:
        """ The Client makes noise right now (it is asked for every block, by the worker). """
        if self._should_skip is None:
            return False
        try:
            return bool(self._should_skip())
        except Exception as e:
            self._warn(f"The check of the speaker failed: {e!r}")
            return False

    def _threshold_now(self) -> str:
        value = getattr(self._vad, "threshold", None)
        return f"{value:.2f}" if isinstance(value, (int, float)) else "?"

    def _call(self, callback: callable, *args):
        try:
            callback(*args)
        except Exception as e:
            self._warn(f"A listener callback failed: {e!r}")

    def _build_rms_vad(self, threshold, attack, release, sample_rate, chunk_samples):
        return self._rms_vad(threshold, attack, release, sample_rate, chunk_samples, adapt_up_rate=self._adapt_up_rate)

    @staticmethod
    def _rms_vad(threshold, attack, release, sample_rate, chunk_samples, adapt_up_rate=None):
        from rms_vad import RmsVAD, VADConfig
        extra = {"adapt_up_rate": adapt_up_rate} if adapt_up_rate else {}
        return RmsVAD(VADConfig(threshold=threshold, attack=attack, release=release, sample_rate=sample_rate,
                                chunk_size=chunk_samples, **extra))

    def _debug(self, message: str):
        if self._log is not None:
            self._log.debug(f"🎧 {message}")

    def _info(self, message: str):
        if self._log is not None:
            self._log.info(f"🎧 {message}")

    def _warn(self, message: str):
        if self._log is not None:
            self._log.warning(f"🎧 {message}")
