from pyxavi import Config, Dictionary, Stopwatch, TerminalColor, full_stack

from pitxu.lib.abstract.pyxavi import PyXavi
from pitxu.lib.core.doorbell_waiter import DoorbellWaiter
from pitxu.lib.hardware import SystemReader
from pitxu.lib.utils.emoji_stats import EmojiStats
from pitxu.lib.utils.string_similarity import StringSimilarity
from pitxu.lib.utils.text import Text
from pitxu.lib.utils.xtime import Xtime

import asyncio
import logging
import signal
import sys
import time
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

# Only for the annotations: what is heavy or needs the hardware is imported where it is used, so this class stays light.
if TYPE_CHECKING:
    from pitxu.lib.gpio.buttons import Buttons
    from pitxu.lib.interaction.interaction import Interaction
    from pitxu.lib.speech_to_text.input_stream import InputStream
    from pitxu.lib.utils.app_state import AppState
    from pitxu.lib.utils.maintenance import Maintenance
    from apscheduler.schedulers.background import BackgroundScheduler
    from pitxu.lib.interaction.reactions import Reactions


class BaseMain(PyXavi):
    """
    What the applications that run Pitxu have in common: the application (`Main`), that does everything in the
    device, and the `MainClient`, an extension of it that runs in another device.

    It owns the life cycle: the state and the language, the signals, the closing, the language statics (greeting,
    goodbye, trigger and exit words) and the buttons. What differs is asked to the subclasses through hooks.

    ⚠️ Keep it light: it is imported by the Client, that runs in a very small device. Whatever is heavy, or needs the
    hardware, is imported inside the method that uses it.
    """

    _state: "AppState" = None
    # Counts the failed calls to Main (see ConnectionHealth). Created with the core.
    _connection_health = None
    _stopwatch: Stopwatch = None
    _maintenance: "Maintenance" = None
    _interaction: "Interaction" = None
    _buttons: "Buttons" = None
    # The microphone. The application that listens to it creates it with `_instantiate_input_stream()`.
    _input_stream: "InputStream" = None
    _scheduler: "BackgroundScheduler" = None
    _reactions: "Reactions" = None
    # The one that watches the shared memory flags. The application that has it creates it; it is closed in the last block.
    _shared_memory_monitor = None
    # The RGB LED that tells in one look how the application is (see StatusLed). Only the application that has one creates it.
    _status_led = None
    # A step of the closing failed (see `_safe_step`).
    _closing_failed: bool = False

    # When (and how long paused by the speech) the user last interacted, and where the countdown bar is.
    _last_interaction_datetime: datetime = None
    _last_interaction_paused_seconds: int = 0
    _last_processed_interaction_percentage: int = -1
    # How long the user has to go on talking after an answer, without the trigger words.
    _seconds_to_hold_interaction_answer: int = 15
    # How long the last transcription took: it is not time of the user, so it is discounted from the hold time.
    _last_stt_processing_time: int = 0
    _answer_count: int = 0
    _last_processed_minute: int = -1
    _last_processed_second: int = -1

    _is_pitxu_active: bool = True
    _tokens_counter: int = 0
    _idle_minutes_to_show_status: int = 2

    _supported_languages: list[str] = []
    _greeting_sentence: str = None
    _goodbye_sentence: str = None
    _trigger_answers: list[str] = []
    # What Pitxu says (randomly one of them) when the chatbot understood that the user ends the conversation.
    _end_of_conversation_answers: list[str] = []
    _exit_words: list[str] = []
    _trigger_words: list[str] = []

    # Closing because of a signal: the handler only asks (`_exit_requested`) and the run loop closes, outside the handler.
    #   Before the loop is running (start up) the handler closes by itself. A second signal while closing sets
    #   `_skip_summary_wait`: do not wait for the summary any more (its copy is kept for the nightly consolidation).
    _exit_requested: bool = False
    _run_loop_active: bool = False
    _skip_summary_wait: bool = False

    ENGLISH: str = "en"
    CATALAN: str = "ca"
    GERMAN: str = "de"
    SPANISH: str = "es"

    # What close_nicely() releases, in this order. A subclass gives what it has in `_closing_steps()` under these names.
    #   The ones that go through `_common_closing_steps()` are common to every application.
    CLOSING_SEQUENCE: tuple = (
        "remote turns",
        "buttons",
        "device monitor",
        "input stream",
        "state persistence",
        "emoji stats",
        "reminders database",
        "lists database",
        "idle mode",
        "displays clearing",
        "chatbot session manager",
        "server",
        "capture handler",
        "speech to text",
        "processes and queues",
        "support",
    )

    VERBOSE_DEBUG: bool = True

    SCHEDULER_LIB_LOGLEVEL = logging.WARNING
    TZLOCAL_LIB_LOGLEVEL = logging.INFO

    def __init__(self, config: Config = None, params: Dictionary = None):

        super(BaseMain, self).init_pyxavi(config=config, params=params)

        # Handle SIGTERM for graceful shutdown
        signal.signal(signal.SIGTERM, self._handle_signal)
        signal.signal(signal.SIGINT, self._handle_signal)

        self._instantiate()

    # ------------- Initializations -------------

    def _instantiate(self):
        """
        The initialization of the application itself, what you would include in __init__(): the state, the language,
        the maintenance and the stopwatch. A subclass calls it first and then creates what is its own.
        """
        from pitxu.lib.utils.app_state import AppState
        from pitxu.lib.utils.maintenance import Maintenance

        # Initialize State
        self._state = AppState(config=self._xconfig, params=self._xparams)

        # Initial Language. 1st from the state, then from the config, and last default to Catalan.
        language = self._state.get("language", self._xconfig.get("app.default_language", self.CATALAN))
        self._xparams.set("language", language)

        # Initialize Maintenance utility
        self._maintenance = Maintenance(config=self._xconfig, params=Dictionary({
            "maintenance_logger_name": self._xconfig.get("json_logger.name", "system_log"),
            "maintenance_logger_directory": self._xconfig.get("json_logger.path", "log"),
            # The Memory preload that Maintenance executes needs it.
            "api_key": self._xparams.get("api_key"),
        }))

        # Supported Languages
        self._supported_languages = self._xconfig.get("app.supported_languages")

        # Initialize some timings.
        self._idle_minutes_to_show_status = self._xconfig.get("timings.idle_minutes", 2)

        # Check and complain if the initial language is not supported
        if self._xparams.get("language") not in self._supported_languages:
            self._xlog.error(f"🛑 Initial language [{self._xparams.get('language')}] is not in the supported languages list: {self._supported_languages}")
            self._xlog.error("🛑 Please change the initial language in the state file or the default language in the config file to one of the supported languages.")
            self._xlog.error("🛑 Supported languages are: " + ", ".join(self._supported_languages))
            self._xlog.error("🛑 Exiting now.")
            sys.exit(1)

        self.log_summary("Application Init", [
            ("Execution Mode", self._xparams.get("execution_mode")),
            ("Initial Language", self._xparams.get("language")),
            ("state file", self._xconfig.get("storage.state_file")),
            ("OS:", "linux" if SystemReader.is_linux() else "mac" if SystemReader.is_macos() else "windows" if SystemReader.is_windows() else "other"),
        ])

        # Stopwatch to measure times
        self._stopwatch = Stopwatch()

    def _instantiate_input_stream(self, audio_parameters, callback: callable) -> "InputStream":
        """
        Creates the input stream for the microphone, that feeds `callback` with audio chunks (it is not started here).
        In test mode it is a mocked one that captures nothing.

        Args:
            audio_parameters: The audio parameters (`input_samplerate`, `input_device`...) the stream opens with.
            callback: Receives the chunks of audio, as sounddevice calls it.
        """
        from pitxu.lib.speech_to_text.input_stream import InputStream, MockedInputStream

        if self._xparams.get("execution_mode") not in ["test"]:
            self._input_stream = InputStream(config=self._xconfig, params=Dictionary({
                "audio_parameters": audio_parameters,
                "capture_handler_callback": callback,
            }))
        else:
            self._input_stream = MockedInputStream(config=self._xconfig, params=Dictionary())
        return self._input_stream

    def _initialize_buttons(self) -> "Buttons":
        """
        Creates and initializes the buttons that the config defines. What a press does is for the subclass to set.
        Both applications use them: the main one to wake up and to cut the speech, the Client to start and end the recording.
        """
        from pitxu.lib.gpio.buttons import Buttons

        self._buttons = Buttons(config=self._xconfig, params=self._xparams)
        self._buttons.initialize_buttons()

        # A press that gpiozero did not report and the poll fallback had to cover: show it, to notice how often it happens.
        self._buttons.set_fallback_notifier(
            lambda count, button_name, event: self._interaction.add_new_status_line(
                f"🕹️ Button event missed (#{count}), poll covered it", color="red"))

        return self._buttons

    # ------------- The status LED -------------

    def _initialize_status_led(self):
        """
        Creates the LED, if `gpio.leds.enabled`, and starts it as `starting`: the application is loading. It is meant to be the
        first thing that the application does, so the LED says something as soon as it can (systemd painted it before).
        What it shows from the shared memory is wired when the monitor exists (`_wire_status_led`). A LED that fails is never a
        reason not to start.
        """
        if not self._xconfig.get("gpio.leds.enabled", False):
            return None
        try:
            from pitxu.lib.gpio.status_led import StatusLed

            self._status_led = StatusLed(config=self._xconfig, params=self._xparams)
            self._status_led.set_input("starting", True)
        except Exception as e:
            self._status_led = None
            self._xlog.warning(f"🟠 The status LED could not start, the application goes on without it: {e}")
        return self._status_led

    # Exit code of an application whose closing had a step that failed (0 otherwise). It is not 1, that systemd takes as a success.
    CLOSING_FAILED_EXIT_CODE: int = 2

    def _release_status_led(self):
        """
        The last thing of the closing: the LED has said `closing` all along. A closing that went well leaves it off and releases
        its pins (what shows next is systemd's); one that failed leaves it as it is (red, blinking) until the process ends.
        """
        if self._status_led is None:
            return
        if self._closing_failed:
            self._xlog.warning("🟠 A step of the closing failed: the LED stays red until the process ends.")
            return
        self._safe_step("status led", self._status_led.close)

    def _led_input(self, name: str, active: bool) -> None:
        """ An input of the LED (see StatusLed.INPUTS). Nothing if there is no LED, and never an error. """
        if self._status_led is None:
            return
        try:
            self._status_led.set_input(name, active)
        except Exception as e:
            self._xlog.warning(f"🟠 The status LED could not take [{name}]: {e}")

    def _wire_status_led(self):
        """
        The inputs of the LED that live in the shared memory: the chatbot and the network working, the idle mode, and the failed
        calls to Main (the connection health). The monitor tells the changes, so nothing polls. Called when the monitor exists.
        """
        if self._status_led is None or self._shared_memory_monitor is None:
            return
        from definitions import SHARED_CHATBOT_BUSY, SHARED_CONNECTION_FAILURES, SHARED_DSI_LCD_IDLE_MODE, SHARED_LAST_ERROR_AT, SHARED_NETWORK_BUSY

        monitor = self._shared_memory_monitor
        for flag, input_name in ((SHARED_CHATBOT_BUSY, "chatbot"), (SHARED_NETWORK_BUSY, "network"), (SHARED_DSI_LCD_IDLE_MODE, "idle")):
            for activation in (True, False):
                monitor.set_callback_for_shared_memory_flag(
                    f"led {input_name} {'on' if activation else 'off'}", flag, activation,
                    lambda name=input_name, active=activation: self._led_input(name, active))

        def connection_changed():
            failures = monitor.shared_memory.read_shared_memory_value(SHARED_CONNECTION_FAILURES)
            self._led_input("connection", bool(failures) and failures > 0)

        monitor.set_callback_for_shared_memory_value("led connection", SHARED_CONNECTION_FAILURES, connection_changed)

        # Something failed and recovered by itself in any process: `error` for a while. The first time the monitor sees the value
        #   counts as a change, so what was there before this run (it is 0 in a new memory) is not an error.
        seen = {"at": None}

        def error_reported():
            at = monitor.shared_memory.read_shared_memory_value(SHARED_LAST_ERROR_AT)
            first_time, seen["at"] = seen["at"] is None, at
            if not first_time and at:
                self._status_led.report_error()

        monitor.set_callback_for_shared_memory_value("led error", SHARED_LAST_ERROR_AT, error_reported)

    # ------------- Language statics and exit words -------------

    def _load_language_statics(self):

        # Load the greeting sentence
        self._xlog.debug("Load Greeting with language [" + self._xparams.get("language") + "]")
        self._greeting_sentence = self._xconfig.get("language.greeting." + self._xparams.get("language"))

        # Load the goodbye sentence
        self._xlog.debug("Load Goodbye with language [" + self._xparams.get("language") + "]")
        self._goodbye_sentence = self._xconfig.get("language.goodbye." + self._xparams.get("language"))

        # Load the sentences to say when the conversation ends. The goodbye is the fallback.
        self._end_of_conversation_answers = self._xconfig.get("language.end_of_conversation_answers." + self._xparams.get("language"), [])
        if not self._end_of_conversation_answers:
            self._xlog.warning("🟠 No language.end_of_conversation_answers for [" + self._xparams.get("language") + "] in the config, using the goodbye sentence.")
            self._end_of_conversation_answers = [self._goodbye_sentence]

        # Load trigger words
        self._xlog.debug("Load Trigger words with language [" + self._xparams.get("language") + "] with chatbot name [" + self._xconfig.get("chatbot.name") + "]")
        self._trigger_words = [trigger_words % self._xconfig.get("chatbot.name") for trigger_words in self._xconfig.get("language.trigger_words." + self._xparams.get("language"))]

        # Add more trigger words based on the name variations, if specified in the config.
        if self._xconfig.get("chatbot.name_variations"):
            name_variations = self._xconfig.get("chatbot.name_variations", [])
            self._xlog.debug("Adding trigger words based on name variations: " + ", ".join(name_variations))
            for name_variation in name_variations:
                for trigger_words in self._xconfig.get("language.trigger_words." + self._xparams.get("language")):
                    new_trigger_word = trigger_words % name_variation
                    if new_trigger_word not in self._trigger_words:
                        self._trigger_words.append(new_trigger_word)
        self._xlog.debug("Added trigger words based on name variations: " + ", ".join(self._trigger_words))

        # Load trigger answers
        self._xlog.debug("Load Trigger answers with language [" + self._xparams.get("language") + "]")
        self._trigger_answers = self._xconfig.get("language.trigger_answers." + self._xparams.get("language"))

        # Compile exit words
        all_possible_exit_words = []
        for language, exit_words in dict(self._xconfig.get("language.exit_words")).items():
            for word in exit_words:
                # Normalized once here, because the text is normalized the same way when compared.
                normalized_word = self._normalize_for_matching(word)
                if normalized_word != "" and normalized_word not in all_possible_exit_words:
                    all_possible_exit_words.append(normalized_word)
        self._xlog.debug("Load ALL possible exit words " + ", ".join(all_possible_exit_words))
        self._exit_words = all_possible_exit_words

        # Idle mode after some minutes of inactivity
        self._idle_minutes_to_show_status = self._xconfig.get("maintenance.idle_minutes", self._idle_minutes_to_show_status)

    @staticmethod
    def _normalize_for_matching(text: str) -> str:
        """ Lowercase, without accents nor punctuation, and with single spaces. For comparing what the STT heard. """
        return " ".join(Text.remove_punctuation(Text.remove_accents(text.lower())).split())

    def _text_has_exit_intention(self, text: str) -> bool:
        """
        Does the text mean to exit? The text and the exit words are compared normalized (see _normalize_for_matching()),
          so "Adéu!" matches "adeu".

        `app.exit_words_match`:
          - "exact" (default): the whole text is an exit word.
          - "edge": a short text (up to `app.exit_max_words` words) that starts or ends with an exit word, like "ok bye".
        """
        cleaned_text = self._normalize_for_matching(text)
        if cleaned_text == "":
            return False

        if self._xconfig.get("app.exit_words_match", "exact") == "edge":
            words = cleaned_text.split()
            has_exit_intention = False
            if len(words) <= int(self._xconfig.get("app.exit_max_words", 3)):
                for exit_word in self._exit_words:
                    exit_word_parts = exit_word.split()
                    if words[:len(exit_word_parts)] == exit_word_parts or words[-len(exit_word_parts):] == exit_word_parts:
                        has_exit_intention = True
                        break
        else:
            has_exit_intention = cleaned_text in self._exit_words

        self._log_debug(f"Checking if text has exit intention: '{text}' -> '{cleaned_text}': {has_exit_intention}")
        return has_exit_intention

    # ------------- Signals -------------

    def _handle_signal(self, sig, frame):
        """
        Handle signals for graceful shutdown.
        This is set to handle SIGTERM, that is the signal sent by systemctl stop and reboot commands.

        This allows the service to stop gracefully when receiving a termination signal,
        that happens with systemctl stop or reboot commands.
        """

        signal_name = signal.Signals(sig).name if sig in signal.Signals.__members__.values() else str(sig)

        if not self._is_pitxu_active:
            # Already closing: a new signal means "stop waiting for the summary". Its raw copy is kept.
            self._skip_summary_wait = True
            if self._run_loop_active:
                # It was closed by something else than a signal (a reaction: shutdown, reboot, restart) and the process is waiting
                #   for the system to end it. This is that signal: the run loop leaves, and the process with it. Without this the
                #   loop sleeps for ever, and the system has to kill the process after its timeout (a minute and a half for systemd).
                self._exit_requested = True
            self._xlog.warning(f"🔪 Signal [{signal_name}] received while closing: not waiting for the conversation summary any more.")
            return

        if self._run_loop_active:
            # The run loop closes, so the closing does not run inside the signal handler.
            self._exit_requested = True
            self._xlog.warning(f"🔪 Signal [{signal_name}] received in {type(self).__name__}, the run loop closes nicely now...")
            return

        self._xlog.warning(f"🔪 Signal [{signal_name}] received in {type(self).__name__}, closing nicely now...")
        try:
            self.close_nicely()
        except (Exception, RuntimeError) as e:
            # An exception escaping from here would end up in the event loop, and the process would leave without finishing.
            self._xlog.error(f"🛑 Error while closing nicely after the signal [{signal_name}]: {type(e).__name__}: {e}")
            sys.exit(1)

    # ------------- Closing -------------

    def _safe_step(self, name: str, step: callable):
        """
        Runs one step of a sequence (the closing, the night tasks), logging (not raising) any error, so the next steps still run.
        """
        try:
            return step()
        except (Exception, RuntimeError) as e:
            self._xlog.error(f"🛑 Error in [{name}]: {type(e).__name__}: {e}")
            self._log_debug(full_stack())
            if not self._is_pitxu_active:
                # It failed while closing: the LED says so (red, blinking) and the exit code will not be 0.
                self._closing_failed = True
                self._led_input("closing_failed", True)
            return None

    def _finish_processes_and_queues(self):
        """
        Finish all the sub processes and their queues.
        Take in account that a Control + C may have killed some of the processes already,
          so check somehow if any of them is still alive before sending a FINISH to a queue that does not exist anymore.
        """
        except_queue_names = []
        for name in self._interaction.get_process_pool().list_of_processes():
            process = self._interaction.get_process_pool().get_process(name)
            if process is None or not process.is_alive():
                self._xlog.warning(f"Process [{name}] is not alive (killed by Control+C ?). Skipping their Queue Finishing to avoid errors.")
                except_queue_names.append(name)
        self._interaction.get_process_pool().finish_processes_and_queues(except_queue_names=except_queue_names)

    # ------------ Who has the turn: the listening phases, the countdown and the ticks -------------

    def get_seconds_since_last_interaction(self) -> int:
        if self._last_interaction_datetime is None:
            return None
        
        # This is:
        #   Current time
        #       minus last interaction time
        #       minus the amount of seconds that VAD detection paused the counter.
        #
        # - The self._last_interaction_paused_seconds is maintained in the on_every_second_tasks(), 
        #       in the block of the holding interaction time.
        secs = (datetime.now() \
                - self._last_interaction_datetime).total_seconds() \
                - self._last_interaction_paused_seconds
        return secs if secs >= 0 else 0
    
    def reset_last_interaction_event_mark(self):
        self._last_interaction_datetime = datetime.now()
        self._last_interaction_paused_seconds = 0

    def _holding_percentage_for(self, seconds_since_last_interaction: float) -> int:
        """ Percentage (100 -> 0) of the time left to hold the interaction. """
        return int(100 - (seconds_since_last_interaction / self._seconds_to_hold_interaction_answer * 100))

    def _wake_up(self, reason: str, reset_mark: bool = True):
        """
        Wakes the system up for an interaction that is certain: the screen leaves the idle mode and the
          interaction is marked, so the hold time starts counting and the idle mode does not come back before it is done.
        It does not touch the microphone: this is the part that a trigger can ask on its own (like the wake up button),
          because the flow that follows takes care of muting and unmuting the microphone.
        It is also the first part of _start_listening_phase().
        Idempotent. Not for the wake up by voice before the transcription is known, as the VAD can be triggered by plain noise.

        Args:
            reason (str): Who asks, for the logs.
            reset_mark (bool): False to keep the hold time counting, for example when nothing was recognised.
        """
        self._log_debug(f"☀️ Waking up [{reason}] (reset mark: {reset_mark}).")
        self._interaction.set_idle_mode_off()
        if reset_mark:
            self.reset_last_interaction_event_mark()

    def _start_listening_phase(self, reason: str, reset_mark: bool = True):
        """
        The single control point to hand the turn over to the user: leaves the system ready to listen.
        Its counterpart is _end_listening_phase().

        TRANSITION FIX (bugfix/transition-fails-when-user-interacts-too-quickly):
        These steps used to be scattered (and the countdown bar was only drawn by the one-second tick), which meant
          a delay of up to a second after the pipeline finished talking, and, if the user started to speak before
          that first tick, the bar was never drawn: the top left area stayed blank during the whole turn.
        Now everything that has to happen when the turn goes to the user happens here, in this order:
          1. The system is awake (see _wake_up()): idle mode off and the hold time starts counting now
             (reset_mark=False to keep counting, for example when nothing was recognised and the user is retrying
             within the same hold time). Listening is never idle.
          2. The microphone is unmuted.
          3. The countdown bar is shown right away. The tick only keeps the countdown going afterwards.
        All steps are idempotent, calling it twice does no harm. New features that need to prepare something for
          the user's turn should hook here.

        Not meant for the idle recovery of the every-minute task: that one unmutes the microphone but must NOT wake the screen up.
        """
        self._log_debug(f"👂 Starting listening phase [{reason}] (reset mark: {reset_mark}).")

        # 1. Awake.
        self._wake_up(reason, reset_mark=reset_mark)

        # 2. Ready to hear.
        self._interaction.unmute_microphone(input_stream=self._input_stream)

        # 3. Show it.
        self._show_holding_bar_now(reason)

    def _listen_again_after_outcome(self, answer_was_delivered: bool):
        """
        The turn is the user's again after an outcome was delivered (see _start_listening_phase()), except for one case:
          speech that was heard while the system was idle and that was not meant for it (a call, the TV, a person talking
          near it, a client's user, noise that was transcribed) is ignored, and it must NOT wake the screen up. The microphone
          is unmuted again (the outcome step muted it) and the system stays idle, as it was.

        Args:
            answer_was_delivered (bool): False when the transcript was ignored (there was no answer).
        """
        if not answer_was_delivered and self._interaction.is_idle_mode_on():
            self._log_debug("💤 Transcript ignored while idle: staying idle, the screen is not woken up.")
            self._interaction.unmute_microphone(input_stream=self._input_stream)
            return
        self._start_listening_phase("answer delivered" if answer_was_delivered else "transcript ignored",
                                    reset_mark=answer_was_delivered)

    def _end_listening_phase(self, reason: str, mute: bool = True, clear_bar: bool = False):
        """
        The single control point to take the turn away from the user. Counterpart of _start_listening_phase().

        It is used when the user finished speaking (so the system does not listen to itself while it
          processes and answers), when the system is about to speak by its own, and when the hold time is over.

        Args:
            reason (str): Who asks, for the logs.
            mute (bool): Mute the microphone, stopping the input stream. The hold time over case decides it by the wake up mode.
            clear_bar (bool): Take the countdown bar away and reset its counters. Only when the hold time is over,
                otherwise the bar stays on screen until the thinking starts (the Visualizer takes it away then) or the
                speaking effect takes its place, or until the next listening phase draws it again.
        """
        self._log_debug(f"🚥 Ending listening phase [{reason}] (mute: {mute}, clear bar: {clear_bar}).")

        if clear_bar:
            self._last_processed_interaction_percentage = -1
            self._last_interaction_paused_seconds = 0
            self._interaction.end_interaction_holding_percentage()

        if mute:
            self._interaction.mute_microphone(input_stream=self._input_stream)

        self._after_listening_phase_ended(reason)

    def _after_listening_phase_ended(self, reason: str):
        """ Hook: what the application does once the turn was taken away from the user (the Client by voice closes its listening). """

    def _go_idle_now(self, reason: str):
        """
        Nobody is expected to speak after what was just said (the conversation is over and the ending sentence was said,
          or the reminders were announced): instead of handing the turn to the user with the hold time countdown,
          the app goes idle right away.

        The hold time is expired, so what comes next needs the trigger words (or the wake up button), as if the
          countdown had ended by itself. Its counterpart, _start_listening_phase(), is what the next interaction uses.
        """
        self._log_debug(f"💤 {reason}: going idle without waiting for the hold time.")

        # Expired hold time: the next text is not a continuation of this conversation (see _text_continues_ongoing_interaction()).
        #   That check discounts the transcription time of the NEXT text, so the margin on top of the hold time is generous.
        self._last_interaction_datetime = datetime.now() - timedelta(seconds=self._seconds_to_hold_interaction_answer + 30)
        self._last_interaction_paused_seconds = 0

        # Keeps listening for the trigger words, unless only the wake up button is wanted.
        wake_up_button_only = self._interaction.is_wake_up_button_wanted_exclusively()
        if not wake_up_button_only:
            self._interaction.unmute_microphone(input_stream=self._input_stream)

        # Same order as when the countdown ends: idle first, then the listening phase ends and the bar is cleared.
        self._interaction.set_idle_mode_on()
        self._end_listening_phase(reason.lower(), mute=wake_up_button_only, clear_bar=True)

    # ------------ What the application announces by itself (the reminders) ------------

    def _announcement_layout(self, announcement: dict) -> dict:
        """
        How the reminders look on the foreground: a list has its title and reads from the top left, a single
        reminder is big and centered.
        """
        if announcement["count"] > 1:
            return {"icon": "📝", "header": announcement["title"], "font_header_size": self._interaction.get_canvas_from_foreground_display().FONT_SIZE_BIG,
                    "text": announcement["screen"], "align": "left", "valign": "top"}
        return {"icon": "📝", "text": announcement["screen"],
                "font_size": self._interaction.get_canvas_from_foreground_display().FONT_SIZE_BIG}

    def _hold_announcement_on_screen(self) -> bool:
        """
        After the reminders were said, waits `reminders.screen_hold_seconds` (0 for not waiting) while they stay on the
        screen: the announcement flag is still up, the caller lowers it afterwards.

        Returns:
            bool: True if someone woke Pitxu up meanwhile (the button, the trigger words...) or the application is closing,
                so the caller must not go idle.
        """
        seconds = float(self._xconfig.get("reminders.screen_hold_seconds", 5))
        if seconds <= 0:
            return False
        # Whoever wakes Pitxu up marks a new interaction.
        mark = self._last_interaction_datetime
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self._announcement_interrupted(mark):
                self._log_debug("📝 Reminders held on screen, but something started: not going idle.")
                return True
            time.sleep(0.25)
        return False

    def _announcement_interrupted(self, mark) -> bool:
        """
        While an announcement is held on the screen: somebody took Pitxu over (the button, the trigger words, a turn of a Client,
        somebody speaking or the chatbot answering) or the application is closing.

        The speaker alone is not that: a Client that announces the same reminder asks Main for its voice, and that makes the
        speaker busy for a moment. Taking it for a wake up left the screen as it was, with no idle mode to clear it.
        """
        if not self._is_pitxu_active or self._last_interaction_datetime != mark or self._remote_turn_active():
            return True
        return any(flag != "speaker" for flag in self._interaction.get_busy_interaction_flags())

    def _show_holding_bar_now(self, reason: str):
        """
        Draws the countdown bar right now, without waiting for the next one-second tick.
        Part of _start_listening_phase(). The Painter queues the paint, so it is safe to call it while the
          previous background effect (speaking) is still finishing.

        It draws nothing if the bar does not apply: no interaction yet, microphone muted, hold time over,
          or the transcriber is already busy (the bar was drawn before and it stays on screen, frozen).
        """
        if self._last_interaction_datetime is None or self._interaction.is_microphone_muted():
            self._log_debug(f"⏳ Listening phase [{reason}]: bar not shown, no interaction yet or the microphone is muted.")
            return

        if self._interaction.is_transcriber_busy():
            self._log_debug(f"⏳ Listening phase [{reason}]: bar not shown, the transcriber is busy.")
            return

        seconds_since_last_interaction = self.get_seconds_since_last_interaction()
        if seconds_since_last_interaction > self._seconds_to_hold_interaction_answer:
            self._log_debug(f"⏳ Listening phase [{reason}]: bar not shown, the hold time is over.")
            return

        self._last_processed_interaction_percentage = self._holding_percentage_for(seconds_since_last_interaction)
        self._log_debug(f"⏳ Listening phase [{reason}]: showing the holding bar at {self._last_processed_interaction_percentage}% right away.")
        self._interaction.show_interaction_holding_percentage(self._last_processed_interaction_percentage)

    # ------------ Delivering what the system says -------------

    def deliver_outcome(self, question:str, answer: str, exit_requested: bool = None) -> bool:
        """
        This method abstracts the Pipeline for the interaction for an outcome.
        It was directly in the main_execution_on_vad_detected_finished() method, contained as an Output step

        Args:
            question (str): The question that was recognized from the user, that may be used for the interaction.
            answer (str): The answer that was generated for the user, that may be used for the interaction.
            exit_requested (bool): If the user asked to exit. The caller already analysed the text, so it tells.
                None analyses the question here.

        Returns:
            bool: True if the interaction intends to end the interaction normaly, False otherwise (for example, a close_nicely() request).

        """

        # Do we actually have any answer?
        if answer is not None and answer.strip() != "":

            known_text_replacements = self._xconfig.get("language.text_replacements." + self._xparams.get("language"), {})
        
            # Clean the answer first, just in case
            answer = Text.remove_emojis(answer)
            # For the voice: no syntax, no line breaks, and the tables spoken as the config says
            answer = Text.markdown_for_speech(answer, tables=self._xconfig.get("text-to-speech.tables", "rows"))
            answer = Text.replace_known_text(answer, known_text_replacements)

            # Answer
            sw_answer = self._stopwatch.start(name="answer" + str(self._answer_count))

            # Maybe the user said a looooong sentence, and the chatbot also has a looong answer.
            # Just in case, update the last interaction time before saying, to avoid showing the idle mode during the TTS.
            self.reset_last_interaction_event_mark()

            self._before_saying()
            self._interaction.say(answer)
            self._after_saying()
            self._xlog.debug("⏱️  Answer " + str(self._answer_count) + ": " + str(self._stopwatch.stop(sw_answer)))
            self._answer_count += 1

            # If we were communicating an error, it's over and start new
            if self._interaction.is_chatbot_error():
                self._interaction.unset_chatbot_error()

            # COMMENTED: Remembering this as the last interaction, and the rest of the hand-over to the user,
            #   is now done by the caller via _start_listening_phase().
            # self.reset_last_interaction_event_mark()

        # The exit does not depend on having an answer to say.
        if exit_requested if exit_requested is not None else self._text_has_exit_intention(question):
            self._xlog.info("Exit intention detected in the recognized text, so now just finishing the app.")

            # The conversation is summarized into the memory by close_nicely(), that the caller invokes.
            # So whatever the way of closing is (this one, a signal, a shutdown...), it happens in one place.
            return False

        return True

    def _before_saying(self):
        """ Hook: what the application prepares right before the answer is said. """

    def _after_saying(self):
        """ Hook: what the application does once the answer was said. """

    # ------------ What the text of the user means -------------

    def _text_continues_ongoing_interaction(self, question: str) -> bool:
        # We may be in an ongoing interaction, so let's check the last interaction time
        # We must take in account the time spent in stt and tts.
        if self._last_interaction_datetime is not None and \
            self.get_seconds_since_last_interaction() - self._last_stt_processing_time <= self._seconds_to_hold_interaction_answer:
                return True
        
        # No ongoing interaction
        return False
    
    def _text_initial_words_intend_to_trigger_interaction(self, question: str) -> bool:
        # Let's consider that from what the user said, the first 5 words need to be one of the trigger words
        # first_words = Text.remove_accents(" ".join(question.lower().strip().split(" ")[0:5]))
        first_words = " ".join(self._normalize_name_mishearings(question).split(" ")[0:5])
        for trigger_word in self._trigger_words:
            if Text.remove_accents(trigger_word).replace(".", "").lower().strip() in first_words:
                return True
        
        # No trigger word found
        return False

    def _normalize_name_mishearings(self, text: str, threshold: float = 0.8) -> str:
        """Cleans the text and replaces words in the first 3 that sound like the chatbot name by the real name."""
        name = self._xconfig.get("chatbot.name").lower()
        names = {n.lower() for n in [self._xconfig.get("chatbot.name")] + (self._xconfig.get("chatbot.name_variations") or [])}
        words = Text.remove_punctuation(Text.remove_accents(text.lower())).split()
        return " ".join(
            name if i < 3 and len(w) >= 4 and w not in names
            and any(StringSimilarity.compareTwoStringsBySequence(w, n) >= threshold for n in names) else w
            for i, w in enumerate(words))
    
    def _text_is_only_trigger_words(self, question: str) -> bool:
        """
        Everything what the user said i one or more trigger words, and nothing else.
        """

        # Clean minimally the user input
        # all_user_input = Text.remove_accents(question)
        # all_user_input = Text.remove_punctuation(all_user_input)
        # all_user_input = all_user_input.lower().strip()
        all_user_input = self._normalize_name_mishearings(question)
        # Once cleaned, if there is nothing, there's nothing to analyze, so it may have been a transcription error.
        if all_user_input == "":
            return False
        # Now check the trigger words we have
        for trigger_word in self._trigger_words:
            # Same cleaning for same comparison.
            cleaned_trigger_word = Text.remove_accents(trigger_word)
            cleaned_trigger_word = Text.remove_punctuation(cleaned_trigger_word)
            cleaned_trigger_word = cleaned_trigger_word.lower().strip()
            # If the cleaned trigger word is in the cleaned user input, we remove it from the user input and keep checking.
            all_user_input = all_user_input.replace(cleaned_trigger_word, "")
            # If after removing the trigger words we don't have any text, then the user only said trigger words.
            if len(all_user_input.strip()) == 0:
                return True
        
        # No trigger word found
        return False

    # ------- Ticks -------

    def announce_due_reminders(self):
        """ Hook: announces the reminders that are due (every minute). """

    def _reset_transcription_context(self):
        """ Hook: what the transcription needs when the microphone is opened again in idle. """

    def _ongoing_transcription(self) -> str:
        """ Hook: the partial transcription that is going on, for the logs. """
        return ""

    def _every_second_extras(self):
        """ Hook: what the application does every second besides the countdown. """

    def do_every_minute_tasks(self, input_stream: "InputStream" = None):
        current_minute = time.localtime().tm_min
        if current_minute != self._last_processed_minute:
            self._last_processed_minute = current_minute
            self._log_debug("🕐 New minute detected: " + str(current_minute) + ".")

            # Import something for the FasterWhisperStream.
            # TODO: Should be in a more generic way, look at this when we refactor STT to be really multimodel.
            # COMMENTED: Idea unfinished.
            # from pitxu.lib.speech_to_text.faster_whisper_stream import TrascriptionState

            # The reminders whose time has come. It includes the ones that should have been announced before.
            self.announce_due_reminders()
            
            # Every minute, log a bunch of metrics defined internally.
            # It also accepts a dict, that will be merged with the internal metrics.
            self._maintenance.log_metrics()

            # Have we been inactive for more than the idle minutes? Also, if we never interacted, asume we are.
            inactive_long_enough = self._last_interaction_datetime == None or \
                Xtime.now_minus_seconds_as_milliseconds(seconds=self._idle_minutes_to_show_status * 60) > self._last_interaction_datetime.timestamp() * 1000

            # If so, start the idle mode (if the countdown ending didn't do it already, which is the usual way).
            if self._last_interaction_datetime == None or \
                (inactive_long_enough and not self._interaction.is_chatbot_busy() and not self._interaction.is_speaker_busy()):

                if not self._interaction.is_idle_mode_on():
                    self._log_debug(f"User has been inactive for more than {self._idle_minutes_to_show_status} minutes (or was never active), starting idle mode.")
                    self._interaction.set_idle_mode_on()

            # In idle mode the display is blank. After the idle minutes, show some basic status information in the screen, every minute.
            # ⚠️ The idle mode starts when the countdown ends, so being idle is not enough: it also needs to be inactive long enough.
            if self._interaction.is_idle_mode_on() and inactive_long_enough:

                self._log_debug(f"User is in idle mode, showing status information.")

                try:
                    wifi = self._maintenance.get_last_gathered_metrics().get("network", {}).get("wifi_ssid", "SSID: Not connected")
                    network = self._maintenance.get_last_gathered_metrics().get("network", {}).get("ip", "IP: Not connected")
                    text = wifi.replace("N/A", "SSID: Not connected") + "\n" + \
                        network.replace("N/A", "IP: Not connected")
                    if self._xconfig.get("app.execution_mode", "") in ["client"]:
                        server_status = self._maintenance.get_last_gathered_metrics().get("pitxu_server_alive", "unreachable")
                        text = text + "\n" + ("✅ Connected" if server_status == "alive" else f"❌ Not Connected:\n{server_status}")
                    
                    self._interaction.show_arbitrary_text_on_foreground_while_idle(
                        icon="💤",
                        text=text,
                        font_size=self._interaction.get_canvas_from_foreground_display().FONT_SIZE_SMALL,
                        header="Idle",
                        font_header_size=self._interaction.get_canvas_from_foreground_display().FONT_SIZE_BIG,
                        show_for_seconds=15)
                
                    # If we're in a state of waiting for a transcription to happen,
                    #   - Mic is off
                    # then put the Mic on, and reset the transcription (if streaming), so at leat the user can try
                    #   to trigger the interaction again.
                    # ⚠️ Still... it shouldn't happen!
                    if self._interaction.is_microphone_muted() and not self._interaction.is_wake_up_button_wanted_exclusively() \
                            and not self._remote_turn_active():
                        self._log_debug("Microphone is muted while in idle mode, unmuting it to allow the user to trigger an interaction.")
                        self._interaction.unmute_microphone(input_stream=input_stream)
                        self._reset_transcription_context()

                except (Exception, RuntimeError) as e:
                    self._xlog.error("🛑 Error while showing idle status information: " + str(e))
                    self._xlog.debug(full_stack())
            
            # COMMENTED: Idea unfinished.
            # # If we're in idle mode and the dictation is in a weird state, force a reset.
            # if self._interaction.is_idle_mode_on() and not self._interaction.is_transcriber_busy():
            #     self._log_debug("Dictation is in progress while in idle mode, resetting it to avoid being stuck in a weird state.")
            #     self._dictate.reset_context()

                

            # Pollute the logs with VAD stats every minute, as they are interesting to check from time to time.
            # COMMENTED: Not that interesting... Unless we're debugging the VAD.
            # if self._xconfig.get("speech-to-text.vad.enabled", False):
            #     vad_stats = self._capture_handler.get_vad_handler().get_stats()
            #     self.log_summary("VAD stats", [(key.replace("_", " ").title(), value) for key, value in vad_stats.items()])

    def do_every_second_tasks(self):

        current_second = int(time.time())
        if current_second > self._last_processed_second:
            self._last_processed_second = current_second
            # COMMENTING: This log is too much verbose, as it happens every second.
            # self._log_debug("🕐 New second detected: " + str(time.localtime(current_second).tm_sec) + f".")

            # What only the application does every second.
            self._every_second_extras()

            # The countdown of the hold time of the interaction (and its cleanup when it is over).
            self._tick_interaction_countdown()

    def _tick_interaction_countdown(self):
        """
        Every second: the countdown of the hold time of the interaction (the time that the user has to go on talking
        after an answer), and its cleanup when it is over. See _start_listening_phase() and _end_listening_phase().
        """
        # Show the interaction holding percentage if we're expecting an interaction
        if self._last_interaction_datetime is not None and not self._interaction.is_microphone_muted():
            
            # Calculate how much left in percentages the time to hold the interaction
            seconds_since_last_interaction = self.get_seconds_since_last_interaction()
            # dd(f"since last interaction: {seconds_since_last_interaction}, secs to hold: {self._seconds_to_hold_interaction_answer}")
        
            if seconds_since_last_interaction <= self._seconds_to_hold_interaction_answer:
                # We are meant to show the holding percentage.

                # The is_vad_detected should manage the *non-streaming* Faster Whisper
                # The is_transcriber_busy should manage the *streaming* Faster Whisper
                if self._interaction.is_transcriber_busy() or self._interaction.is_vad_detected():
                    # The transcriber still didn't finish inferring the speech.
                    self._xlog.debug("🎤 Speech-to-Text is processing, pausing interaction holding time counter.")
                    self._last_interaction_paused_seconds += 1
                else:
                    # No transcription is happening or VAD did not detect anything, and we're in the time window to show the holding percentage
                    # Calculate it.
                    self._last_processed_interaction_percentage = self._holding_percentage_for(seconds_since_last_interaction)
                
                if not self._interaction.is_transcriber_busy():
                    # Display it.
                    if not self._interaction.is_background_display_busy() and self._last_processed_interaction_percentage >= 0:
                        self._xlog.debug(f"⏳ Waiting for an user interaction. {self._last_processed_interaction_percentage}% (paused {self._last_interaction_paused_seconds}s) time left.")
                        self._interaction.show_interaction_holding_percentage(self._last_processed_interaction_percentage)
                    else:
                        self._xlog.debug("🤖 Background display is busy, not showing interaction holding percentage.")
                else:
                    # If the transcriber is busy, we don't show the percentage, show something else.
                    current_partial = self._ongoing_transcription()
                    self._xlog.debug(f"🎤 STT processing: ongoing transcription: {TerminalColor.ORANGE}{current_partial}{TerminalColor.END}")
                    # dd(current_partial)
                    # most likely this is not the way of showing it...
                    # the *_while_* is meant to be called once and stay until the flag is over...
                    # Here we're calling it for every second, which it's not designed for it.
                    # TODO: Here we have to think how to do so.
                    # self._interaction.show_arbitrary_icon_on_foreground_while_user_speaking(
                    #     icon="🎙️", 
                    #     text="", 
                    #     color=self._interaction.get_canvas_from_foreground_display().COLOR_GREEN,
                    # )

            elif self._last_processed_interaction_percentage > 0 and \
                    (self._interaction.is_transcriber_busy() or self._interaction.is_vad_detected()):
                # (Only while the countdown has not shown its 0% yet: once it did (0), or it was cleaned (-1), the app is idle,
                #   and speech heard in idle mode must not bring an expired countdown back, nor keep it on screen during
                #   the whole transcription. It needs the trigger words, like any other idle speech.)
                # The hold time ran out, but the user started to speak before the 0% (the countdown was in its last second).
                #   Ending now would mute the microphone in the middle of the sentence: the speech would
                #   be cut, and the transcription context would stay open for ever, as no more audio arrives to close it.
                # So it keeps pausing, exactly like it does inside the hold time, until the transcription is over.
                self._xlog.debug("🎤 Hold time is over, but the user is speaking or the transcription is running: pausing the end of the countdown.")
                self._last_interaction_paused_seconds += 1

            elif self._last_processed_interaction_percentage > 0:
                # The hold time is over but the bar still shows its last LED(s).
                # Make the 0% explicit first, so the bar visibly empties. The cleanup comes in the next tick.
                self._last_processed_interaction_percentage = 0
                if not self._interaction.is_background_display_busy():
                    self._xlog.debug("⏳ Waiting for an user interaction. 0% time left (hold time is over).")
                    self._interaction.show_interaction_holding_percentage(0)

                # If only the wake up button is wanted, the microphone is not needed anymore: it stops right now, not in
                #   the next tick, so a sound in between can not start a transcription that nobody is waiting for.
                #   (Nobody is speaking at this point: that case is the branch above.) The voice modes keep it open
                #   for the trigger words.
                # ⚠️ Known small gap: speech that starts in the few milliseconds between the busy check above and this
                #   mute would be cut in the middle of the sentence, and the transcription context could stay open
                #   (no more audio arrives to close it). Closing it needs a lock around the check and the mute. If it is
                #   ever seen (a transcription that never ends right after the 0%), this is the place.
                if self._interaction.is_wake_up_button_wanted_exclusively():
                    self._interaction.mute_microphone(input_stream=self._input_stream)

            elif self._last_processed_interaction_percentage == 0:
                # We are meant to clean the display.
                self._finish_interaction_countdown()

        elif self._last_interaction_datetime is not None and self._last_processed_interaction_percentage == 0 and \
                self.get_seconds_since_last_interaction() > self._seconds_to_hold_interaction_answer:
            # The microphone was stopped by the 0% (only the wake up button is wanted), so the countdown above does not run
            #   anymore, but its cleanup is still pending. (If the hold time is not over, somebody woke Pitxu up
            #   meanwhile: the flow of that interaction takes care.)
            self._finish_interaction_countdown()

    def _finish_interaction_countdown(self):
        """
        The time to hold the interaction is over and the 0% was shown: the display goes blank, and this is where the idle mode starts.
        """
        # The idle screen shows only after some minutes of inactivity (see do_every_minute_tasks()), but the
        #   app is idle from the moment that nothing is being shown.
        # ⚠️ It goes BEFORE ending the listening phase, which is what asks to end the countdown: in idle mode
        #   the painter blanks the screen when the countdown paint is removed, instead of drawing the layout again.
        if not self._interaction.is_chatbot_busy() and not self._interaction.is_speaker_busy():
            self._interaction.set_idle_mode_on()

        # The listening phase ends: we clear the background display and reset the counters.
        # If the Wake up button is wanted exclusively, the microphone is muted (the 0% did it already, unless this
        #   is a new start of the app), as the user is not speaking and we don't want to react to anything else.
        self._end_listening_phase(
            "hold time over",
            mute=self._interaction.is_wake_up_button_wanted_exclusively() and not self._interaction.is_microphone_muted(),
            clear_bar=True)

    # ------------ Core, schedulers, reactions and the wait for the end -------------

    def _initialize_core(self):
        """
        Initialisation of the Core classes, that manages all base functionalities.
        This mostly for Shared Memory, Xprocess Pool and Interactions.
        What differs is asked to the hooks `_flags_to_control()` and `_after_core_initialized()`.
        """
        from pitxu.lib.core.shared_memory_manager import SharedMemoryManager
        from pitxu.lib.core.shared_memory_monitor import SharedMemoryMonitor
        from pitxu.lib.core.xprocess_pool import XprocessPool
        from pitxu.lib.interaction.interaction import Interaction

        # Start the Shared Memory Manager, that manages the shared memory between processes and threads.
        # It may be promoted to a class attribute, if we need the same instance in other parts of the app.
        # At the moment it can instantiate separately and load existing flags.
        shared_memory_manager = SharedMemoryManager(config=self._xconfig, params=Dictionary({
            "language": self._xparams.get("language"),
        }))
        shared_memory_manager.initialize_new_shared_memory_flags()
        shared_memory_manager.initialize_new_shared_memory_values()

        # The calls to Main that fail are counted (see ConnectionHealth): published for the others, summed per day in the state.
        from definitions import SHARED_CONNECTION_FAILURES
        from pitxu.lib.microservice.connection_health import ConnectionHealth
        from pitxu.lib.microservice.microservice_base import MicroserviceBase
        self._connection_health = ConnectionHealth(
            write_failures=lambda failures: shared_memory_manager.write_shared_memory_value(SHARED_CONNECTION_FAILURES, failures),
            state=self._state,
            logger=self._xlog)
        MicroserviceBase.set_connection_health(self._connection_health)

        # Start the Xprocess Pool, that manages the processes and queues for the different components of the app.
        # Needs the Shared Memory Manager to be passed.
        process_pool = XprocessPool(config=self._xconfig, params=Dictionary({
            "language": self._xparams.get("language"),
            "shared_memory_manager": shared_memory_manager,
        }))

        self._interaction = Interaction(config=self._xconfig, params=Dictionary({
            "app_version": self._xparams.get("app_version"),
            "execution_mode": self._xparams.get("execution_mode"),
            "language": self._xparams.get("language"),
            "process_pool": process_pool,
        }))

        # And now let's start monitoring the shared flags changes at app level.
        # Remember that by now there's another almost exact functionality at Painter level,
        #   that we want to merge eventually in one.
        self._shared_memory_monitor = SharedMemoryMonitor(config=self._xconfig, params=Dictionary({
            "shared_memory": shared_memory_manager,
            "shared_memory_list_to_control": self._flags_to_control(),
        }))

        self._after_core_initialized()
        self._wire_status_led()

        # We start with the microphone muted.
        # At this point we don't have the Input Stream yet, just making sure that we start muted.
        self._interaction.mute_microphone()

    def _flags_to_control(self) -> list:
        """
        The shared flags that the application reacts to, as `(name, flag, value, callback, dependant)` for the monitor.
        A subclass adds its own to these (the order matters: when several flags change within the same monitor iteration,
        the callbacks run in this order).
        """
        from definitions import SHARED_DSI_LCD_IDLE_MODE, SHARED_VAD_DETECTED

        # Transcriber and chatbot busy states are not listed here: the status buttons show them.
        return [
            # Callback for when the app goes idle
            ("idle mode ON", SHARED_DSI_LCD_IDLE_MODE, True, lambda: self._interaction.add_new_status_line("💤 Idle mode"), False),
            # Callback for when the app goes out of idle
            # Dependant: the monitor considers that a flag already at the activation value "just changed" the first
            #   time it sees it, so without this the app would announce "out of idle" at boot, without ever being in idle.
            ("idle mode OFF", SHARED_DSI_LCD_IDLE_MODE, False, lambda: self._interaction.add_new_status_line("💤 Out of idle mode"), True),
            # The first time the user speaks, the startup screen ("Ready") leaves the status area.
            # It does nothing if a status line already replaced it, or after the first time.
            ("vad detected ON", SHARED_VAD_DETECTED, True, lambda: self._interaction.clear_status_startup_screen(), False),
        ]

    def _remote_turn_active(self) -> bool:
        """ Hook: a client has the speech pipeline right now. Main says it; the Client never has one. """
        return False

    def _after_core_initialized(self):
        """ Hook: what the application sets up once the core exists (the Interaction and the monitor). """

    def _initialize_schedulers(self):
        """
        Initialisation of the schedulers for the tasks that need to be executed by time, like the reminders.
        What every application schedules is here; the application adds its own in `_schedule_jobs()`.
        """
        if self._xparams.get("execution_mode") in ["test"]:
            self._xlog.info("Execution mode is 'test', skipping schedulers initialization.")
            return

        from apscheduler.schedulers.background import BackgroundScheduler
        from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_EXECUTED

        self._xlog.info("Initialising Schedulers")

        self._log_debug(f"Setting 'apscheduler' library log level to {self.SCHEDULER_LIB_LOGLEVEL}")
        logging.getLogger("apscheduler").setLevel(self.SCHEDULER_LIB_LOGLEVEL)
        self._log_debug(f"Setting 'tzlocal' library log level to {self.TZLOCAL_LIB_LOGLEVEL}")
        logging.getLogger("tzlocal").setLevel(self.TZLOCAL_LIB_LOGLEVEL)

        def job_listener(event):
            if event.exception:
                self._xlog.error("🛑 Error in scheduled job: " + str(event.exception))

        self._scheduler = BackgroundScheduler(
            job_defaults={
                "coalesce": True
            }
        )
        self._scheduler.add_listener(job_listener, EVENT_JOB_EXECUTED | EVENT_JOB_ERROR)

        # EVERY MINUTE
        self._scheduler.add_job(self.do_every_minute_tasks, 'interval', seconds=60, kwargs={
            "input_stream": self._input_stream})

        # EVERY SECOND
        self._scheduler.add_job(self.do_every_second_tasks, 'interval', seconds=1)

        # EVERY NIGHT, at the time of `night_tasks` in the config (3:00 by default). All the night tasks are in one job.
        self._scheduler.add_job(
            self.do_at_night_tasks, 'cron',
            hour=int(self._xconfig.get("night_tasks.hour", 3)),
            minute=int(self._xconfig.get("night_tasks.minute", 0)))

        # EVERY HOUR: the emoji stats, so a power loss does not take the whole day with it.
        self._scheduler.add_job(EmojiStats.flush, 'interval', hours=1)

        self._schedule_jobs()
        self._scheduler.start()

    def _schedule_jobs(self):
        """ Hook: the jobs that only the application has, added to `self._scheduler` before it starts. """

    def _initialize_reactions(self, input_stream: "InputStream" = None):
        """
        Initialisation of the Reactions class, that manages the reactions to the Chatbot answers and tool calls.
        The application adds its own params (callbacks) in `_reactions_params()`.
        """
        from pitxu.lib.interaction.reactions import Reactions

        self._xlog.info("Initialising Reactions class")

        params: Dictionary = Dictionary({
            "interaction": self._interaction,
            "client_callbacks": self._chatbot_client_callbacks,
            "tool_roles": getattr(self, "_chatbot_tool_roles", None) or {},
            "close_nicely_callback": self.close_nicely,
            "input_stream": input_stream,
            "language": self._xparams.get("language"),
            "state": self._state,
            **self._reactions_params(),
        })
        self._reactions = Reactions(config=self._xconfig, params=params)

    def _reactions_params(self) -> dict:
        """ Hook: the params that only the application gives to the Reactions. """
        return {}

    async def _wait_until_exit(self):
        """
        Holds the application until a signal asks to close it (in test mode it does not wait), and then leaves the displays
        in their final state.
        """
        # Wait indefinitely until a signal is received (like SIGTERM for graceful shutdown)
        # Here it was a signal.pause() before, but it fails to hold the application when the APscheduler triggers and
        #   executes any System.* function that uses a subprocess.run(). Feels like the subprocess.run() sends any SIGINT or SIGTERM or any other
        #   and the signal.pause() gets it and releases the pause, and the app finishes.
        # I've tried to catch all possible signals and no avail. I surrended to end up using a while-loop, but I really don't like it.
        if self._xparams.get("execution_mode") in ["test"]:
            self._xlog.info("Running in TEST mode, skipping infinite wait and allowing the test to execute.")
            return

        try:
            self._run_loop_active = True
            while not self._exit_requested:
                await asyncio.sleep(0.5)
            # A signal asked to close: it is done here and not inside the signal handler.
            self._xlog.info("🏁 Closing was requested by a signal.")
            self.close_nicely()
            # Everything is released now (shared memory included): the steps below would read what is not there anymore.
            return
        except (KeyboardInterrupt, SystemExit):
            self._xlog.info("Pressed Control + C or received termination signal, exiting the run loop.")

        # close_nicely() ends with sys.exit(): it arrives here as a SystemExit, with everything released already
        #   (shared memory included), so there is nothing left to leave in a final state.
        if not self._is_pitxu_active:
            return

        # Now that the pause has resumed, means that we are meant to close.
        # Make sure we leave the state properly
        self._xlog.debug("🏁 Exit signal detected.")
        self._interaction.set_idle_mode_off()
        self._interaction.wait_for_foreground_display_queue_to_empty()
        self._interaction.wait_for_busy_foreground_display_to_idle()

    def _before_closing_resources(self):
        """ What an application does first when it closes, right after the scheduler stops (the conversation summary). Nothing by default. """
        pass

    def _common_closing_steps(self) -> dict:
        """ What every application releases, by the name that CLOSING_SEQUENCE gives it. """
        steps = {
            "state persistence": self.persist_state,
            "emoji stats": EmojiStats.flush,
            "idle mode": self._interaction.set_idle_mode_off,
            # COMMENTED: ⚠️ It does nothing. Maybe we should simply access directly the display devices and clear them.
            "displays clearing": self._interaction.clear_device,
            "processes and queues": self._finish_processes_and_queues,
        }
        # (The LED is not here: it says "closing" until the very end, see `_release_status_led()`.)
        # Nothing should react to a button while everything else is released.
        if self._buttons is not None:
            steps["buttons"] = self._buttons.close
        if self._input_stream is not None:
            steps["input stream"] = self._input_stream.close
        return steps

    def _closing_steps(self) -> dict:
        """
        What the application releases, by the name that CLOSING_SEQUENCE gives it (the ones it does not have are left out).
        A subclass overrides it, adding what it owns to what `_common_closing_steps()` gives.
        """
        return self._common_closing_steps()

    def close_nicely(self, avoid_final_exit=False):
        """
        Close the application nicely, cleaning up resources and saving state.

        Args:
            avoid_final_exit (bool): If True, avoids calling sys.exit() at the end. Useful when we want to shutdown or reboot after this method.
        """

        if not self._is_pitxu_active:
            self._log_debug("Already closed nicely, skipping.")
            return
        
        # Mark as not active anymore, so the rest of the app can see the state
        self._is_pitxu_active = False

        # Something is happening, and it may take a while (the summary of the conversation): the LED says it. It goes on
        #   until the last step, so a closing that gets stuck is a LED that never stops blinking.
        self._led_input("closing", True)

        sw_closing = self._stopwatch.continue_or_start(name="closing")
        self._log_debug("Closing nicely...")

        # Every step is isolated: a failing one (typically a broken pipe against a process that is already gone)
        #   must never prevent the next ones, and especially not the release of the shared memory at the end.
        # ⚠️ Any new feature that needs to release something, needs to do it here, through `_safe_step`:
        #   in `_closing_steps()` of the application that owns it, with its name in CLOSING_SEQUENCE.

        # First of all no scheduled job (nightly consolidation, deferred retries, reminders...) may start from now on.
        if self._scheduler is not None:
            self._safe_step("scheduler", self._scheduler.shutdown)

        # Whatever the reason of closing is (exit words, signal, shutdown, reboot, restart, language change...),
        #   what the application has to do before anything it needs is closed (the Main summarizes the conversation).
        self._before_closing_resources()

        # The chatbot may be in "Thinking" mode, unset it anyways.
        self._safe_step("chatbot busy flag", self._interaction.unset_chatbot_busy)

        # Reactivate the microphone because it keeps the state on shutdowns / reboots.
        # We never want it to be muted when starting.
        self._safe_step("microphone mute state", self._interaction.unmute_microphone)

        # In case that the user was speaking, clear the flag to avoid waiting forever.
        self._safe_step("VAD detected flag", self._interaction.unset_vad_detected)

        try:
            # Release what the application has, in the order of CLOSING_SEQUENCE.
            steps = self._closing_steps()
            for name in self.CLOSING_SEQUENCE:
                if steps.get(name) is not None:
                    self._safe_step(name, steps[name])

        finally:
            # These two must always run, whatever happened before: otherwise the shared memory stays
            #   registered, and the Manager of the queues is never shut down.
            # The monitor reads the shared memory in its own thread, so it must stop before the memory is closed.
            if self._shared_memory_monitor is not None:
                self._safe_step("shared memory monitor", self._shared_memory_monitor.close)

            self._xlog.debug("Closing Shared Memory Manager")
            self._safe_step("shared memory", lambda: self._interaction.get_process_pool().get_memory_manager().close())

            # Finish interactions and related processes
            self._safe_step("interaction", self._interaction.close)

            # The waits of Main listen to the doorbell until here. From now on they poll, and the socket file goes away.
            self._safe_step("doorbell waiter", DoorbellWaiter.close)

        # ------ Final logs ------

        self._xlog.debug("⏱️  Closed: " + str(self._stopwatch.stop(sw_closing)))

        # Everything is released: now the LED, the last thing to say anything.
        self._release_status_led()

        # Here comes anything that we want to do before leaving
        try:
            self._xlog.info("⏱️  Final Stopwatch report:\n" + self._stopwatch.stop_and_report())
            self._xlog.info("💡  Memory used: " + str(SystemReader.process_rss(scale=SystemReader.MEGABYTES)) + " MB")
            self._xlog.info("💰  Tokens used: " + str(self._tokens_counter))
        except (Exception, RuntimeError) as e:
            self._xlog.error("🛑 Error while logging final stats: " + str(e))

        # If requested, avoid the final sys.exit()
        if avoid_final_exit:
            self._xlog.info("Exiting nicely avoided final sys.exit() as requested.")
            return

        # And now, simply exit
        self._xlog.info("Exiting now. Goodbye!")
        sys.exit(self.CLOSING_FAILED_EXIT_CODE if self._closing_failed else 0)

    def persist_state(self):

        # A streak of failed calls in course is added to its day.
        health = getattr(self, "_connection_health", None)
        if health is not None:
            health.close()

        # The AppState writes the file by itself when something changes.
        self._state.set("tokens_counter", int(self._state.get("tokens_counter", 0)) + self._tokens_counter)
        self._xlog.debug("Persisted state to " + self._xconfig.get("storage.state_file"))
