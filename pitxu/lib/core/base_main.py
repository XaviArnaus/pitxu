from pyxavi import Config, Dictionary, Stopwatch, full_stack

from pitxu.lib.abstract.pyxavi import PyXavi
from pitxu.lib.core.doorbell_waiter import DoorbellWaiter
from pitxu.lib.hardware import SystemReader
from pitxu.lib.utils.emoji_stats import EmojiStats
from pitxu.lib.utils.text import Text

import asyncio
import logging
import signal
import sys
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
        except (KeyboardInterrupt, SystemExit):
            self._xlog.info("Pressed Control + C or received termination signal, exiting the run loop.")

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
        sys.exit(0)

    def persist_state(self):

        # The AppState writes the file by itself when something changes.
        self._state.set("tokens_counter", int(self._state.get("tokens_counter", 0)) + self._tokens_counter)
        self._xlog.debug("Persisted state to " + self._xconfig.get("storage.state_file"))
