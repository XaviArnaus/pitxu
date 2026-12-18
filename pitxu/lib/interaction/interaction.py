import importlib
import threading
import time

from pyxavi import Config, Dictionary
from pitxu.lib.abstract.pyxavi import PyXavi

from pitxu.lib.core.xprocess_pool import XprocessPool
from pitxu.lib.objects import XprocAction

from pitxu.lib.text_to_speech.text_to_speech import TextToSpeech
from pitxu.lib.dsi_lcd.dsi_lcd import DsiLcd
from pitxu.lib.utils.text import Text
from pitxu.lib.utils.latency_timeline import LatencyTimeline
from pitxu.lib.speech_to_text.input_stream import InputStream

from pitxu.lib.interaction.shortcuts.animations import Animations
from pitxu.lib.interaction.shortcuts.background import Background
from pitxu.lib.interaction.shortcuts.foreground import Foreground
from pitxu.lib.interaction.shortcuts.status import Status

from multiprocessing import JoinableQueue

from definitions import (
    QUEUE_SPEAKER,
    QUEUE_EINK,
    QUEUE_MATRIX,
    QUEUE_LCD,
    QUEUE_DSI_LCD,
    QUEUE_SUPPORT,
    SHARED_SPEAKER_BUSY,
    SHARED_NETWORK_BUSY,
    SHARED_VAD_DETECTED,
    SHARED_ANNOUNCEMENT_BUSY,
    SHARED_MICROPHONE_MUTED,
    SHARED_CHATBOT_BUSY,
    SHARED_CHATBOT_ANSWER_IS_ERROR,
    SHARED_DSI_LCD_IDLE_MODE,
    SHARED_SUPPORT_BUSY,
    SHARED_STT_BUSY,
    SHARED_TRANSCRIBER_BUSY,
    SHARED_WAKE_UP_BUTTON_PRESSED,
    SHARED_SPEECH_INTERRUPT_REQUESTED,
)

class Interaction(PyXavi):
    """
    Class to manage the interaction states of the system, including
    foreground and background interactions, and busy flags.

    The concept is the following:

    - Main decides to perform an interaction (foreground interaction)
        - This can be, for example, showing a message on the display, or speaking a text.
        - Therefore, Main calls Interaction.communicate() so it gets executed.
        - While this happen, busy state changes may happen, for example, the speaker
          becomes busy because it is speaking the text.
        - The Painter of the display listens to the busy flags (shared memory) and adds / removes the background
          interactions in its queues whenever a flag changes to the state that the interaction waits for
          (for example, showing the "speaking" effect while the speaker flag is busy).
        - The SharedMemoryMonitor reacts to the flag transitions that need something else, like a status line.
    """

    # Shortcuts to trigger interactions in all queues.
    # TODO: Review this, we want to
    #   1. Abstract the code, so this class is not 1K lines.
    #   2. Make it easy to use, that's why it has all these methods and became so big.
    foreground: Foreground = None
    background: Background = None
    animations: Animations = None
    status: Status = None

    # Subprocess control. Needs to be passed to the shortcuts
    process_pool: XprocessPool = None

    # Be aware what to trigger in each case
    # foreground_display_queue: str = None
    # background_display_queue: str = None
    # status_display_queue: str = None
    speech_queue: str = QUEUE_SPEAKER

    # Output queue for the speech, to allow the server to generate the audio bytes and return them through the endpoint.
    speech_output_queue: JoinableQueue = None
    speech_output_queue_sentinel: object = None

    # Map display names to their classes and queues, for initialization
    # This should probably go anyhow in the configs.
    # Also. the display name IS ASSUMED TO BE THE SAME AS THE device_config_prefix passed to the display process.
    # The legacy displays are given as "module:Class" and imported only if they are used, so the main pipeline
    #   does not depend on them (nor on their drivers) unless they are configured.
    # ⚠️ The legacy displays (eink, matrix_led) are DEPRECATED: they are behind the current implementation
    #   (for example, they know nothing about the Animations area). They need to be updated according to the
    #   current implementation before using them.
    map_display_name_to_instance_data = {
        "eink": ("pitxu.lib.legacy.eink.display:Display", QUEUE_EINK),
        "matrix_led": ("pitxu.lib.legacy.matrix_led:MatrixLed", QUEUE_MATRIX),
        # The SPI LCD (ST7789): a Canvas V2 display, as the DSI one. Imported only if it is used, as its driver is for the Raspberry Pi.
        "lcd": ("pitxu.lib.spi_lcd.spi_lcd:SpiLcd", QUEUE_LCD),
        "dsi_lcd": (DsiLcd, QUEUE_DSI_LCD),
    }

    # Interaction delays according to the device configs, initializing with defaults
    DEFAULT_DELAY_BETWEEN_FRAMES: float = 0.05
    map_actions_to_delays: dict[str, float] = {
        XprocAction.SHOW_ARBITRARY_TEXT_FOREGROUND: 3.0,
        XprocAction.STARTUP: 3.0,
        XprocAction.THINKING: 0.05,
        XprocAction.SAY: 0.05,
    }

    VERBOSE_DEBUG: bool = True

    def __init__(self, config: Config = None, params: Dictionary = None):
        super(Interaction, self).init_pyxavi(config=config, params=params)

        self._xlog.info("Initializing Interaction.")

        # All interactions will be done via processes
        # self.process_pool = XprocessPool(config=config, params=params)
        if self._xparams.get("process_pool") is not None:
            self.process_pool = self._xparams.get("process_pool")
        else:
            raise RuntimeError("Interaction class requires a process_pool to be passed in the params.")

        # Load the TTS client if we're in "client" mode
        if self._xparams.get("execution_mode") == "client":
            self._xlog.info("Execution mode is 'client', initializing a generic remote TTS.")
            self.process_pool.new_and_start(self.speech_queue, target=TextToSpeech, params=Dictionary({
                "initialize_from_main": False,
            }))
        else:
            # Text to speech is the main interaction.
            # We initialize it without wanting initializations from the main Process.
            # We also grab the output queue details for the audio bytes,
            #   so we allow the server to generate the audio bytes and return them through the endpoint.
            self._xlog.debug("Initialising the Text-to-Speech with language [" + self._xparams.get("language") + "]")
            # Imported here: Piper brings onnxruntime (~15 MB) and the Client speaks through the remote TextToSpeech.
            from pitxu.lib.text_to_speech.piper import Piper
            output_queue_params = self.process_pool.new_and_start(self.speech_queue, target=Piper, params=Dictionary({
                "initialize_from_main": False,
                "use_output_queue": True
            }))
            if output_queue_params is not None:
                self._log_debug("Initialized speech queue output and sentinel output queues")
                self.speech_output_queue = output_queue_params.get("output_queue", None)
                self.speech_output_queue_sentinel = output_queue_params.get("sentinel_output_queue", None)
            else:
                self._xlog.warning("🟠 No output queue params returned from initializing the speech queue. Output queue for audio bytes will not be available.")

        # Initialize the required displays
        self._initialize_displays()
    
    def _initialize_displays(self):
        """
        Initialize the displays used for interaction.

        This depends on what is defined in the configs.
        """

        # Calculate which display to initialize
        available_displays = self._xconfig.get("displays.available_displays", [])
        displays_to_use = []
        foreground_display = self._xconfig.get("displays.foreground_display", None)
        background_display = self._xconfig.get("displays.background_display", None)
        # The animations display is the one that shows the emojis. Unless said otherwise, it is the background one.
        animations_display = self._xconfig.get("displays.animations_display", None) or background_display
        status_display = self._xconfig.get("displays.status_display", None)
        # Now that we're here, just remember which queues to use for foreground and background
        # self.foreground_display_queue = self.map_display_name_to_instance_data.get(foreground_display, (None, None))[1]
        # self.background_display_queue = self.map_display_name_to_instance_data.get(background_display, (None, None))[1]
        # self.status_display_queue = self.map_display_name_to_instance_data.get(status_display, (None, None))[1]

        # Initialize the shortcuts, passing the process pool and the display queues
        self.foreground = Foreground(config=self._xconfig, params=Dictionary({
            "process_pool": self.process_pool,
            "display_queue": self.map_display_name_to_instance_data.get(foreground_display, (None, None))[1]
        }))
        self.background = Background(config=self._xconfig, params=Dictionary({
            "process_pool": self.process_pool,
            "display_queue": self.map_display_name_to_instance_data.get(background_display, (None, None))[1]
        }))
        self.animations = Animations(config=self._xconfig, params=Dictionary({
            "process_pool": self.process_pool,
            "display_queue": self.map_display_name_to_instance_data.get(animations_display, (None, None))[1]
        }))
        self.status = Status(config=self._xconfig, params=Dictionary({
            "process_pool": self.process_pool,
            "display_queue": self.map_display_name_to_instance_data.get(status_display, (None, None))[1]
        }))

        # Add them to the list of displays to use
        if foreground_display is not None\
            and foreground_display in available_displays\
            and foreground_display not in displays_to_use:
            displays_to_use.append(foreground_display)
        if background_display is not None\
            and background_display in available_displays\
            and background_display not in displays_to_use:
            displays_to_use.append(background_display)
        if animations_display is not None\
            and animations_display in available_displays\
            and animations_display not in displays_to_use:
            displays_to_use.append(animations_display)
        if status_display is not None\
            and status_display in available_displays\
            and status_display not in displays_to_use:
            displays_to_use.append(status_display)
        
        # Initialize each display
        for display_name in displays_to_use:

            # Initialize the parameters that we'll inject into the display process
            params = Dictionary({"device_config_prefix": display_name})

            # Load interaction delays from the device configs
            if self._xconfig.key_exists(f"{display_name}.delays"):
                # Foreground display
                if display_name == foreground_display:
                    if self._xconfig.key_exists(f"{display_name}.delays.startup_splash"):
                        self.map_actions_to_delays[XprocAction.STARTUP] = self._xconfig.get(f"{display_name}.delays.startup_splash")
                # Background display
                if display_name == background_display:
                    if self._xconfig.key_exists(f"{display_name}.delays.default_delay_between_frames"):
                        self.DEFAULT_DELAY_BETWEEN_FRAMES = self._xconfig.get(f"{display_name}.delays.default_delay_between_frames")
                    if self._xconfig.key_exists(f"{display_name}.delays.speaking"):
                        self.map_actions_to_delays[XprocAction.SAY] = self._xconfig.get(f"{display_name}.delays.speaking", self.DEFAULT_DELAY_BETWEEN_FRAMES)
                # Animations display
                if display_name == animations_display:
                    if self._xconfig.key_exists(f"{display_name}.delays.thinking"):
                        self.map_actions_to_delays[XprocAction.THINKING] = self._xconfig.get(f"{display_name}.delays.thinking", self.DEFAULT_DELAY_BETWEEN_FRAMES)
                    if self._xconfig.key_exists(f"{display_name}.delays.idle"):
                        self.map_actions_to_delays[XprocAction.SHOW_IDLE] = self._xconfig.get(f"{display_name}.delays.idle", self.DEFAULT_DELAY_BETWEEN_FRAMES)
                # Status display
                if display_name == status_display:
                    # None by now.
                    pass
                
                # Add these parameters to the display process params
                # ⚠️ This double mapping is a mess.
                params.set("interaction_delays", {
                    "default_delay_between_frames": self.DEFAULT_DELAY_BETWEEN_FRAMES,
                    "startup_splash": self.map_actions_to_delays.get(XprocAction.STARTUP),
                    "thinking": self.map_actions_to_delays.get(XprocAction.THINKING),
                    "speaking": self.map_actions_to_delays.get(XprocAction.SAY),
                    "idle": self.map_actions_to_delays.get(XprocAction.SHOW_IDLE),
                    **self._extra_frame_delays(display_name),
                })

                # Don't forget the parameters that the display process needs to know about the execution mode and language, so it can load the correct resources.
                params.set("execution_mode", self._xparams.get("execution_mode"))
                params.set("language", self._xparams.get("language"))
                params.set("app_version", self._xparams.get("app_version"))

            # Initialize the displays via the process pool
            display_class, display_queue = self.map_display_name_to_instance_data.get(display_name, (None, None))
            if isinstance(display_class, str):
                module_name, class_name = display_class.split(":")
                display_class = getattr(importlib.import_module(module_name), class_name)
            if display_class is not None:
                self._xlog.info(f"Initialising [{display_name}] with queue [{display_queue}] for Display Interaction.")
                self.process_pool.new_and_start(display_queue, target=display_class, params=params)
            else:
                self._xlog.error(f"Display class for {display_name} not found. Cannot initialize it. Stopping.")
                raise RuntimeError(f"Display class for {display_name} not found.")
    
    def initialize_animations(self):
        """
        Initializes the animations in the Visualizer.

        This is meant to be called through a XprocessAction, so it can be called after the display is initialized and shows something on the screen,
        otherwise it may take time and let the user with a black screen meanwhile.
        """
        # This is a clear candidate to be moved to the display class, but for now we keep it here because it's the only interaction we have that needs to be triggered after the initialization.
        self._xlog.info("Initializing animations in Visualizer through Interaction.")
        self.animations.initialize_animations()
    
    def is_wake_up_voice_wanted(self) -> bool:
        """
        Check if the wake up voice interaction is wanted.

        Returns:
            bool: True if the wake up voice interaction is wanted, False otherwise.
        """
        return self._xconfig.get("app.wake_up_method", "both") in ["voice", "both"]
    
    def is_wake_up_button_wanted(self) -> bool:
        """
        Check if the wake up button interaction is wanted.

        Returns:
            bool: True if the wake up button interaction is wanted, False otherwise.
        """
        return self._xconfig.get("app.wake_up_method", "both") in ["button", "both"]
    
    def is_speech_interrupt_by_button_wanted(self) -> bool:
        """
        Check if the button can cut the speech while it is being said.
        It does not depend on the wake up method: the button may exist only for this.

        Returns:
            bool: True if the button interrupts the speech, False otherwise.
        """
        return bool(self._xconfig.get("app.button_interrupts_speech", True))
    
    def is_wake_up_button_wanted_exclusively(self) -> bool:
        """
        Check if the wake up button interaction is wanted.

        Returns:
            bool: True if the wake up button interaction is wanted, False otherwise.
        """
        return self._xconfig.get("app.wake_up_method", "both") == "button"
        
    
    def displays_are_combined(self) -> bool:
        """
        Check if the foreground and background displays are the same.

        Returns:
            bool: True if both displays are the same, False otherwise.
        """
        return self.foreground.get_queue() == self.background.get_queue()
    
    def get_delay_for_action(self, action: XprocAction) -> float:
        return self.map_actions_to_delays.get(action)
    
    def get_delay_between_frames(self) -> float:
        return self.DEFAULT_DELAY_BETWEEN_FRAMES
    
    def get_status_shortcuts(self) -> XprocessPool:
        return self.status
    
    def close(self):
        """
        Close the Interaction.
        """
        self._xlog.debug("Closing Interaction.")

        self.foreground.close()
        self.background.close()
        self.animations.close()
        self.status.close()

        self.process_pool.get_memory_manager().force_all_flags_to_idle(is_closing=True)
    
    # --------- (Proxy) Functions to trigger interactions ---------
    
    def say(self, message: str, networking_animation: bool = True):
        """
        Triggers a speech interaction via Text-To-Speech, with any side effect like
        showing the "speaking" icon on the background display.

        Keep in mind that nothing actually should continue until the speech is done.

        Args:
            message (str): The message to speak.
            networking_animation (bool): In client mode, False gathers the TTS with the network effect alone, without its
                animation (thinking): for the greeting, where the animation of the startup stays.
        """

        self._xlog.debug(f"🗣️ Triggering speech interaction: {message}")
        LatencyTimeline.mark("say_start")

        # If we're in client mode, this is going to the server, so it may take time.
        # Show the thinking effect while grabbing the TTS response from the server.
        if self._xparams.get("execution_mode") == "client":
            self._log_debug(f"🗣️ Execution mode is 'client', the speech flow is different")

            # Gathering the TTS response from the server may take time.
            # We do it in a split step, so we can show the thinking animation while waiting for the server 
            # to respond with the TTS audio bytes.
            self.show_networking(with_animation=networking_animation)

            self._log_debug(f"🗣️ Gatehring TTS from the server")
            tts_message = Text.replace_known_text(message, self._xconfig.get("language.tts_text_replacements." + self._xparams.get("language"), {}))
            self.process_pool.send(QUEUE_SPEAKER, XprocAction.GATHER_TTS, tts_message)

            self.wait_for_server_to_start_and_finish_networking()

            # Now the TTS class has the audio bytes, now we do the "normal" flow.

            # The background display depends on the configuration.
            self._log_debug(f"🗣️ Sending SAY command to Background display")
            self.process_pool.send(self.background.get_queue(), XprocAction.SAY, message)

            # Speech is a direct process command.
            self._log_debug(f"🗣️ Sending PLAY_TTS command to Speaker")
            LatencyTimeline.mark("speaker_sent")
            self.process_pool.send(QUEUE_SPEAKER, XprocAction.PLAY_TTS)

            # We want that the main thread waits until the actions finished in the subprocesses
            self._log_debug(f"🗣️ Waiting for Speaker and Display to start and finish speaking")
            self.wait_for_speaker_to_start_and_finish_speaking()
            self.wait_for_busy_background_display_to_idle()

        else:

            # The background display depends on the configuration.
            self._log_debug(f"🗣️ Sending SAY command to Background display")
            self.process_pool.send(self.background.get_queue(), XprocAction.SAY, message)
            # We need to wait until it's processed, otherwise it starts speaking before the display is ready to react.
            self.process_pool.wait_for_queue_to_empty(self.background.get_queue())
            self.wait_for_busy_background_display_to_idle()

            # Speech is a direct process command.
            self._log_debug(f"🗣️ Sending SAY command to Speaker")
            tts_message = Text.replace_known_text(message, self._xconfig.get("language.tts_text_replacements." + self._xparams.get("language"), {}))
            LatencyTimeline.mark("speaker_sent")
            self.process_pool.send(QUEUE_SPEAKER, XprocAction.SAY, tts_message)

            # We want that the main thread waits until the actions finished in the subprocesses
            self._log_debug(f"🗣️ Waiting for Speaker and Display to start and finish speaking")
            self.wait_for_speaker_to_start_and_finish_speaking()
            self.wait_for_busy_background_display_to_idle()
            # COMMENTED: This should not be needed. Display is not busy, no elements waiting FOR THIS INTERACTION.
            # self.wait_for_background_display_queue_to_empty()
    
    def generate_speech_audio_bytes(self, message: str) -> dict:
        """
        Generates the audio bytes for a given message via Text-To-Speech, and returns them.

        This is useful for example for the server endpoint, to generate the audio bytes and return them through the endpoint.

        Args:
            message (str): The message to generate the audio bytes for.
        Returns:
            dict: A dictionary containing the generated audio bytes and the sample rate.
        """

        from numpy import ndarray

        self._xlog.debug(f"*️⃣ Generating speech audio bytes for message: {message}")
        self._last_speech_synthesis_at = time.monotonic()

        # Speech is a direct process command.
        self._log_debug(f"*️⃣ Sending SAY_OUTPUT_QUEUE command to Speaker with output queue")
        self.process_pool.send(QUEUE_SPEAKER, XprocAction.SAY_OUTPUT_QUEUE, message)

        # We wait for the output queue to be filled with the audio bytes, and then we return them.
        self._log_debug(f"*️⃣ Waiting for audio bytes to be generated and returned through the output queue")
        self.wait_for_busy_speech_to_idle()
        self.wait_for_speech_queue_to_empty()

        self._log_debug(f"*️⃣ Retrieving audio bytes from the output queue")
        audio_bytes = []
        sample_rate = 0
        while True:
            audio_chunk_data = self.speech_output_queue.get()
            # Apparently we can't simply compare the item with the sentinel value.
            # The value in item is an array of bytes, so we better check types first.
            if isinstance(audio_chunk_data, dict) and \
                    audio_chunk_data.get("audio_bytes") is not None and \
                    audio_chunk_data.get("sample_rate") is not None and \
                    isinstance(audio_chunk_data.get("audio_bytes"), ndarray):
                
                self._log_debug(f"*️⃣ Got a chunk of audio bytes: {len(audio_chunk_data.get('audio_bytes'))} bytes at sample rate {audio_chunk_data.get('sample_rate')}")
                audio_bytes.append(audio_chunk_data.get("audio_bytes"))
                sample_rate = audio_chunk_data.get("sample_rate")

            elif audio_chunk_data is self.speech_output_queue_sentinel:
                self._log_debug(f"*️⃣ Received sentinel value from output queue, finished receiving audio bytes")
                break

            else:
                self._log_debug(f"*️⃣ Received unknown item from output queue: {audio_chunk_data}, ignoring it")
                if self.speech_output_queue.empty():
                    self._log_debug(f"*️⃣ Output queue is empty after receiving unknown item, breaking the loop")
                    break

        self._log_debug(f"*️⃣ Audio bytes generation completed, returning the bytes")
        self._last_speech_synthesis_at = time.monotonic()

        return {
            "audio_bytes": b"".join(audio_bytes),
            "sample_rate": sample_rate
        }

    # When the audio of a client was last asked for (time.monotonic()), None if never. Main waits for the clients to be done with
    #   its voice before it restarts to change the language.
    _last_speech_synthesis_at: float | None = None

    def seconds_since_last_speech_synthesis(self) -> float | None:
        """ Seconds since the audio for a client was last generated (or its generation began). None if it never was. """
        at = self._last_speech_synthesis_at
        return None if at is None else time.monotonic() - at

    def set_language(self, language: str) -> None:
        """ The language of the application changed: what this class takes from it (texts to replace for the voice) follows. """
        self._xparams.set("language", language)

    def show_thinking(self):
        """
        Triggers a "thinking" interaction on the animations display.

        This needs the SHARED_CHATBOT_BUSY flag to be set by the Chatbot/Main process.
        """
        self.animations.show_thinking()

    # The last animation requested with show_animation_while_speaking(), so whoever decides on the animation of an answer
    #   (see Reactions) knows if someone else, like the callback of a tool, already did. None if nobody did since the last reset.
    _animation_requested: str | None = None

    def show_animation_while_speaking(self, animation: str):
        """
        Shows an animation (one of `animations.map`) on the animations display, while the answer is spoken.
        """
        self._animation_requested = animation
        self.animations.show_animation_while_speaking(animation)

    def show_animation_while_announcing(self, animation: str):
        """
        Shows an animation (one of `animations.map` or `animations.composites`) on the animations display, only while
        the announcement flag is up. Same rule as the text: register it, wait for the queue, and then raise the flag
        (see wait_for_animation_display_queue_to_empty()).
        """
        self.animations.show_animation_while_announcing(animation)

    def show_animation_for_seconds(self, animation: str, seconds: float):
        """
        Shows an animation (one of `animations.map` or `animations.composites`) on the animations display for the given
        time, taking the place of what was there. For a notice that has no flag to live by, like "the connection is back".
        """
        self.animations.show_animation_for_seconds(animation, seconds)

    def get_animation_requested(self) -> str | None:
        """ The last animation requested to be shown while speaking, None if nothing was requested since the last reset. """
        return self._animation_requested

    def reset_animation_requested(self):
        """ Forgets the animation requested. It is called when a new answer starts to be handled. """
        self._animation_requested = None

    def show_networking(self, with_animation: bool = True):
        """
        Triggers a "networking" interaction on the background display.

        This needs the SHARED_NETWORK_BUSY flag to be set by the Communication/Main process.
        `with_animation` False: the effect alone, the animation that goes with it (thinking) is left out.
        """
        self.background.show_networking(with_animation=with_animation)

    def show_startup(self):
        """
        Show the startup splash screen on the Foreground display.
        """
        self.foreground.show_startup()
    
    def show_error(self, text: str):
        """
        Show the error screen on the Foreground display. All the errors stay the same time: `<display>.delays.error`.
        """
        self.foreground.show_error(text)

    def show_init_phases(self, step: int, text: str = None):
        """
        Show the initialization phases on the Foreground display.
        """
        self.status.mark_startup_screen_shown()
        self.foreground.show_init_phases(step, text)

    def show_idle(self):
        """
        Show the idle mode on the Foreground display.
        """
        self._xlog.debug("👀 Starting idle mode from Interaction class")
        self.foreground.show_idle()
    
    def show_arbitrary_text_on_foreground(
            self,
            icon: str = None,
            text: str = None,
            font_size: int = 24,
            header: str = None,
            font_header_size: int = 32,
            padding = 5,
            show_for_seconds = None,
            align: str = "center",
            valign: str = "center"

        ):
        """
        Shows arbitrary text on the foreground display.
        """
        self.foreground.show_arbitrary_text_on_foreground(icon, text, font_size, header, font_header_size, padding, show_for_seconds, align=align, valign=valign)
    
    def show_arbitrary_text_on_foreground_while_idle(
            self,
            icon: str = None,
            text: str = None,
            font_size: int = 24,
            header: str = None,
            font_header_size: int = 32,
            padding = 5,
            show_for_seconds = None,
            align: str = "center",
            valign: str = "center"

        ):
        """
        Shows arbitrary text on the foreground display.
        """
        self.foreground.show_arbitrary_text_on_foreground_while_idle(icon, text, font_size, header, font_header_size, padding, show_for_seconds, align=align, valign=valign)
    
    def show_arbitrary_icon_on_foreground(
            self,
            icon: str = None,
            text: str = None,
            color: str = None
        ):
        """
        Shows arbitrary icon on the foreground display.
        """
        self.foreground.show_arbitrary_icon_on_foreground(icon, text, color)

    def show_arbitrary_text_on_foreground_while_speaking(
            self,
            icon: str = None,
            text: str = None,
            font_size: int = 24,
            header: str = None,
            font_header_size: int = 32,
            padding = 5,
            align: str = "center",
            valign: str = "center"
        ):
        """
        Shows arbitrary text on the foreground display only while speaking.
        """
        self.foreground.show_arbitrary_text_on_foreground_while_speaking(icon, text, font_size, header, font_header_size, padding, align=align, valign=valign)
    
    def show_arbitrary_text_on_foreground_while_announcing(
            self,
            icon: str = None,
            text: str = None,
            font_size: int = 24,
            header: str = None,
            font_header_size: int = 32,
            padding = 5,
            align: str = "center",
            valign: str = "center"
        ):
        """
        Shows arbitrary text on the foreground display only while the announcement flag is up
        (set_announcement_busy() / unset_announcement_busy()), whatever happens with the speech.

        It only registers it, so it has to be processed BEFORE raising the flag: the painter reacts to the
        flag changing, not to it being up already (see wait_for_foreground_display_queue_to_empty()).
        """
        self.foreground.show_arbitrary_text_on_foreground_while_announcing(icon, text, font_size, header, font_header_size, padding, align=align, valign=valign)

    def show_arbitrary_icon_on_foreground_while_user_speaking(
            self,
            icon: str = None,
            text: str = None,
            color: str = None
        ):
        """
        Shows arbitrary icon on the foreground display only while the user is speaking.
        """
        self.foreground.show_arbitrary_icon_on_foreground_while_user_speaking(icon, text, color)
    
    def show_arbitrary_text_on_foreground_while_thinking(
            self,
            icon: str = None,
            text: str = None,
            font_size: int = 24,
            header: str = None,
            font_header_size: int = 32,
            padding = 5,
            align: str = "center",
            valign: str = "center"
        ):
        """
        Shows arbitrary text on the foreground display only while thinking.
        """
        self.foreground.show_arbitrary_text_on_foreground_while_thinking(icon, text, font_size, header, font_header_size, padding, align=align, valign=valign)
    
    def show_arbitrary_text_on_foreground_while_networking(
            self,
            icon: str = None,
            text: str = None,
            font_size: int = 24,
            header: str = None,
            font_header_size: int = 32,
            padding = 5,
            align: str = "center",
            valign: str = "center"
        ):
        """
        Shows arbitrary text on the foreground display only while networking.
        """
        self.foreground.show_arbitrary_text_on_foreground_while_networking(icon, text, font_size, header, font_header_size, padding, align=align, valign=valign)
    
    def show_code_block_on_foreground(self, code: str, for_seconds: float = 10.0):
        """
        Shows a code block on the foreground display.

        Args:
            code (str): The code block to show.
        """
        self.foreground.show_code_block_on_foreground(code, for_seconds)
    
    def show_code_block_on_foreground_while_speaking(self, code: str, for_seconds: float = 10.0):
        """
        Shows a code block on the foreground display while speaking.

        Args:
            code (str): The code block to show.
        """
        self.foreground.show_code_block_on_foreground_while_speaking(code, for_seconds)
    
    def show_text_block_on_foreground(self, text: str, for_seconds: float = 10.0):
        """
        Shows a text block on the foreground display.

        Args:
            text (str): The text block to show.
        """
        self.foreground.show_text_block_on_foreground(text, for_seconds)
    
    def show_text_block_on_foreground_while_speaking(self, text: str, for_seconds: float = 10.0):
        """
        Shows a text block on the foreground display while speaking.

        Args:
            text (str): The text block to show.
        """
        self.foreground.show_text_block_on_foreground_while_speaking(text, for_seconds)
    
    def show_interaction_holding_percentage(self, percentage: int):
        """
        Shows the interaction holding percentage on the background display.

        Args:
            percentage (int): The percentage of time left for the interaction.
        """
        # No logging here: the Background shortcut already logs it.
        self.background.show_interaction_holding_percentage(percentage)

    def end_interaction_holding_percentage(self):
        """
        Ends the interaction holding percentage on the background display.
        """
        # No logging here: the Background shortcut already logs it.
        self.background.end_interaction_holding_percentage()

    def show_listening(self):
        """ The microphone is open for the user: shows the listening state (the animation) on the background display. """
        self.background.show_listening()

    def end_listening(self):
        """ The turn ended without the thinking state taking the place of the listening one. """
        self.background.end_listening()
    
    def add_new_status_line(self, text: str, color: str | tuple | int = None, wake_screen: bool | None = None):
        """
        Adds a new status line on the status display.

        Args:
            text (str): The text to show in the status line. It should start with an icon.
            color (str | tuple | int): The color of this line: a Canvas color name (like "red"),
                a Canvas color value (like canvas.COLOR_RED), or None for the default one.
            wake_screen (bool | None): False to not wake up a blank screen with it. None: the default (see set_status_lines_wake_screen()).
        """
        self.status.add_new_status_line(text, color, wake_screen)

    def set_status_lines_wake_screen(self, wake_screen: bool):
        """ False: the status lines added from now on do not wake up a blank screen (the idle mode). See Status.set_lines_wake_screen(). """
        self.status.set_lines_wake_screen(wake_screen)

    def clear_status_startup_screen(self):
        """
        Clears the startup screen from the status area, once, if nothing replaced it yet.
        """
        self.status.clear_startup_screen()

    # --------- (Proxy) Functions to clear screens ---------

    def clear_foreground_display(self):
        self.foreground.soft_clear()

    def clear_background_display(self):
        self.background.soft_clear()

    def clear_animations_display(self):
        self.animations.soft_clear()

    def clear_combined_display(self):
        # They are combined, so we need to send the clear to all of them.
        self.clear_foreground_display()
        self.clear_background_display()
        self.clear_animations_display()
    
    def clear_device(self):
        """
        Clear the display device, the hard way.

        This won't draw anything on the display, just a direct full screen clear.
        """
        self._xlog.debug("🧹 Clearing the display device.")

        self.process_pool.send(QUEUE_DSI_LCD, XprocAction.CLEAR)
    
    # --------- (Proxy) Functions to wait for queues to be empty and busy flags to idle ---------

    def wait_for_speaker_to_start_and_finish_speaking(self):
        self.process_pool.get_memory_manager().wait_for_busy_process_to_be_busy(SHARED_SPEAKER_BUSY)
        self.process_pool.get_memory_manager().wait_for_busy_process_to_idle(SHARED_SPEAKER_BUSY)
    
    def wait_for_server_to_start_and_finish_thinking(self):
        self.process_pool.get_memory_manager().wait_for_busy_process_to_be_busy(SHARED_CHATBOT_BUSY)
        self.process_pool.get_memory_manager().wait_for_busy_process_to_idle(SHARED_CHATBOT_BUSY)
    
    def wait_for_server_to_start_and_finish_networking(self) -> bool:
        """
        Waits for the TTS process to start asking the server for the voice and to be done. Both waits have a limit: if the process
        is gone or its flag is lost, the turn goes on (without voice) instead of waiting for ever and leaving the button dead.
        The limit of the end is a bit over what the call itself can take (its read timeout and the retries, `client.tts_*`).
        Returns True if the flag went up and down in time.
        """
        memory = self.process_pool.get_memory_manager()
        start_limit = float(self._xconfig.get("client.tts_start_wait_seconds", 5))
        if not memory.wait_for_busy_process_to_be_busy(SHARED_NETWORK_BUSY, timeout=start_limit):
            return False
        end_limit = float(self._xconfig.get("client.tts_timeout_seconds", 30)) \
            + float(self._xconfig.get("client.retry_budget_seconds", 8)) \
            + float(self._xconfig.get("client.connect_timeout_seconds", 3)) + 5
        return memory.wait_for_busy_process_to_idle(SHARED_NETWORK_BUSY, timeout=end_limit)
    
    def wait_for_speaker_to_finish_speaking(self):
        self.process_pool.get_memory_manager().wait_for_busy_process_to_idle(SHARED_SPEAKER_BUSY)
    
    def wait_for_support_process_to_finish(self, timeout: float = None, should_stop: callable = None) -> bool:
        """
        Waits until the Support process has done everything that was sent to it.

        Args:
            timeout (float): Seconds to give up. None waits forever (the previous behaviour).
            should_stop (callable): Asked every half second while waiting with a timeout. If it returns True, it gives up.

        Returns:
            bool: True if the Support process finished, False if the timeout was reached.
        """
        if timeout is None:
            self.process_pool.wait_for_queue_to_empty(QUEUE_SUPPORT)
            self.process_pool.get_memory_manager().wait_for_busy_process_to_idle(SHARED_SUPPORT_BUSY)
            return True

        # With a timeout we can't rely on "queue empty + busy flag idle": the item leaves the queue slightly before
        #   the process marks itself as busy, so that check may return while the work is still ahead.
        # JoinableQueue.join() returns when every item was processed (task_done), but it has no timeout,
        #   so it runs in a thread that we wait for with a limit.
        support_queue = self.process_pool.get_queue(QUEUE_SUPPORT)
        if support_queue is None:
            return True

        def _join():
            try:
                support_queue.join()
            except Exception as e:
                self._xlog.warning(f"Could not join the Support queue: {e}")

        waiter = threading.Thread(target=_join, name="support-join", daemon=True)
        waiter.start()
        deadline = time.monotonic() + timeout
        while waiter.is_alive():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._xlog.error(f"🛑 Timeout of {timeout}s reached while waiting for the Support process to finish.")
                return False
            waiter.join(min(0.5, remaining))
            if waiter.is_alive() and should_stop is not None and should_stop():
                self._xlog.warning("🟠 Not waiting any longer for the Support process to finish: asked to stop.")
                return False
        return True

    def is_support_process_alive(self) -> bool:
        """ True if the Support process is running. A Control + C in a terminal kills it with the rest of the group. """
        process = self.process_pool.get_process(QUEUE_SUPPORT)
        return process is not None and process.is_alive()

    def wait_for_foreground_display_queue_to_empty(self):
        self.process_pool.wait_for_queue_to_empty(self.foreground.get_queue())
    
    def wait_for_animation_display_queue_to_empty(self):
        self.process_pool.wait_for_queue_to_empty(self.animations.get_queue())

    def wait_for_background_display_queue_to_empty(self):
        self.process_pool.wait_for_queue_to_empty(self.background.get_queue())
    
    def wait_for_speech_queue_to_empty(self):
        self.process_pool.wait_for_queue_to_empty(self.speech_queue)
    
    def wait_for_all_queues_to_empty(self):
        self.process_pool.wait_for_all_queues_to_empty()
    
    def wait_for_busy_foreground_display_to_idle(self):
        self.process_pool.get_memory_manager().wait_for_busy_process_to_idle(self.foreground.get_display_busy_flag())
    
    def wait_for_busy_animation_display_to_idle(self):
        self.process_pool.get_memory_manager().wait_for_busy_process_to_idle(self.animations.get_display_busy_flag())

    def wait_for_busy_background_display_to_idle(self):
        self.process_pool.get_memory_manager().wait_for_busy_process_to_idle(self.background.get_display_busy_flag())
    
    def wait_for_busy_speech_to_idle(self):
        self.process_pool.get_memory_manager().wait_for_busy_process_to_idle(SHARED_SPEAKER_BUSY)
    
    def wait_for_microphone_to_be_unmuted(self):
        self.process_pool.get_memory_manager().wait_for_busy_process_to_idle(SHARED_MICROPHONE_MUTED)
    
    def wait_for_microphone_to_be_muted(self):
        self.process_pool.get_memory_manager().wait_for_busy_process_to_be_busy(SHARED_MICROPHONE_MUTED)
    
    def wait_for_all_busy_processes_to_idle(self):
        self.process_pool.get_memory_manager().wait_for_all_busy_process_to_idle()
    
    # --------- Functions to retrieve data from the processes ---------

    def get_process_pool(self) -> XprocessPool:
        return self.process_pool
    
    def get_canvas_from_foreground_display(self):
        return self.process_pool.get_process(self.foreground.get_queue()).get_canvas_handler()
    
    def get_canvas_from_background_display(self):
        return self.process_pool.get_process(self.background.get_queue()).get_canvas_handler()
    
    # --------- Proxy functions for Shared Memory Management ---------

    def mute_microphone(self, input_stream: InputStream = None):
        if input_stream:
            self._log_debug("🔇 Stopping the input stream as microphone is muting.")
            input_stream.stop()
        self.process_pool.get_memory_manager().write_shared_memory_flag(SHARED_MICROPHONE_MUTED, True)
        self._log_debug("🔇 Muting the microphone. Now mute is [" + str(self.process_pool.get_memory_manager().read_shared_memory_flag(SHARED_MICROPHONE_MUTED)) + "]")

    def unmute_microphone(self, input_stream: InputStream = None):
        if input_stream:
            self._log_debug("🔊 Starting the input stream as microphone is unmuting.")
            input_stream.start()
        self.process_pool.get_memory_manager().write_shared_memory_flag(SHARED_MICROPHONE_MUTED, False)
        self._log_debug("🔊 Unmuting the microphone. Now mute is [" + str(self.process_pool.get_memory_manager().read_shared_memory_flag(SHARED_MICROPHONE_MUTED)) + "]")

    def is_microphone_muted(self) -> bool:
        return self.process_pool.get_memory_manager().read_shared_memory_flag(SHARED_MICROPHONE_MUTED)

    def set_announcement_busy(self):
        """ An announcement is on the screen (its text and animation live by this flag). See show_arbitrary_text_on_foreground_while_announcing() and show_animation_while_announcing(). """
        self.process_pool.get_memory_manager().write_shared_memory_flag(SHARED_ANNOUNCEMENT_BUSY, True)
        self._log_debug("📣 Setting the announcement as busy.")

    def unset_announcement_busy(self):
        """ The announcement is over: its text and animation go away. """
        self.process_pool.get_memory_manager().write_shared_memory_flag(SHARED_ANNOUNCEMENT_BUSY, False)
        self._log_debug("📣 Unsetting the announcement as busy.")

    def is_announcement_busy(self) -> bool:
        return self.process_pool.get_memory_manager().read_shared_memory_flag(SHARED_ANNOUNCEMENT_BUSY)

    def set_chatbot_busy(self):
        self.process_pool.get_memory_manager().write_shared_memory_flag(SHARED_CHATBOT_BUSY, True)
        self._log_debug("🤖 Setting Chatbot as busy.")
    
    def unset_chatbot_busy(self):
        self.process_pool.get_memory_manager().write_shared_memory_flag(SHARED_CHATBOT_BUSY, False)
        self._log_debug("🤖 Unsetting Chatbot as busy.")
    
    def is_chatbot_busy(self) -> bool:
        return self.process_pool.get_memory_manager().read_shared_memory_flag(SHARED_CHATBOT_BUSY)
    
    def set_stt_busy(self):
        self.process_pool.get_memory_manager().write_shared_memory_flag(SHARED_STT_BUSY, True)
        self._log_debug("🎙️ Setting STT as busy.")
    
    def unset_stt_busy(self):
        self.process_pool.get_memory_manager().write_shared_memory_flag(SHARED_STT_BUSY, False)
        self._log_debug("🎙️ Unsetting STT as busy.")
    
    def is_stt_busy(self) -> bool:
        return self.process_pool.get_memory_manager().read_shared_memory_flag(SHARED_STT_BUSY)
    
    def set_communication_busy(self):
        self.process_pool.get_memory_manager().write_shared_memory_flag(SHARED_NETWORK_BUSY, True)
        self._log_debug("🤖 Setting Communication as busy.")
    
    def unset_communication_busy(self):
        self.process_pool.get_memory_manager().write_shared_memory_flag(SHARED_NETWORK_BUSY, False)
        self._log_debug("🤖 Unsetting Communication as busy.")
    
    def is_communication_busy(self) -> bool:
        return self.process_pool.get_memory_manager().read_shared_memory_flag(SHARED_NETWORK_BUSY)

    def is_chatbot_error(self) -> bool:
        return self.process_pool.get_memory_manager().read_shared_memory_flag(SHARED_CHATBOT_ANSWER_IS_ERROR)

    def unset_chatbot_error(self):
        self.process_pool.get_memory_manager().write_shared_memory_flag(SHARED_CHATBOT_ANSWER_IS_ERROR, False)
    
    # The delays that the displays read besides the ones above. They only go if the display configures them,
    #   otherwise each one falls back to its own default as it always did.
    #   `foreground_notification`, `idle_status_foreground_notification`, `error`, `code_block` and `text_block` are durations;
    #   the rest are delays between frames.
    EXTRA_FRAME_DELAYS: tuple[str, ...] = ("networking", "emotion", "listening",
                                           "foreground_notification", "idle_status_foreground_notification",
                                           "error", "code_block", "text_block")

    def _extra_frame_delays(self, display_name: str) -> dict:
        """ The `<display>.delays.*` of the effects that have their own speed or duration (the scanner, the emojis, the notifications), only the configured ones. """
        return {key: self._xconfig.get(f"{display_name}.delays.{key}")
                for key in self.EXTRA_FRAME_DELAYS
                if self._xconfig.key_exists(f"{display_name}.delays.{key}")}

    def is_idle_mode_on(self) -> bool:
        return self.process_pool.get_memory_manager().read_shared_memory_flag(SHARED_DSI_LCD_IDLE_MODE)

    def set_idle_mode_on(self):
        if self.is_idle_mode_on():
            return
        # Only when it really changes, so it is rare: who put the screen to idle.
        self._xlog.info(f"🌙 Idle mode ON, asked by {self._caller_chain()}")
        self.process_pool.get_memory_manager().write_shared_memory_flag(SHARED_DSI_LCD_IDLE_MODE, True)

    def set_idle_mode_off(self):
        if not self.is_idle_mode_on():
            return
        # Only when it really changes, so it is rare: who woke the screen up.
        self._xlog.info(f"☀️ Idle mode OFF, asked by {self._caller_chain()}")
        self.process_pool.get_memory_manager().write_shared_memory_flag(SHARED_DSI_LCD_IDLE_MODE, False)

    @staticmethod
    def _caller_chain(depth: int = 3) -> str:
        """ The last callers of the method that calls this one, newest first, like `main.py:623 begin_x <- base_main.py:397 _wake_up`. """
        import traceback
        frames = traceback.extract_stack()[:-2][-depth:]
        return " <- ".join(f"{frame.filename.rsplit('/', 1)[-1]}:{frame.lineno} {frame.name}" for frame in reversed(frames))

    def is_background_display_busy(self):
        return self.process_pool.get_memory_manager().read_shared_memory_flag(self._get_active_background_display_busy_flag())
    
    def is_speaker_busy(self) -> bool:
        return self.process_pool.get_memory_manager().read_shared_memory_flag(SHARED_SPEAKER_BUSY)
    
    def set_speaker_busy(self):
        self.process_pool.get_memory_manager().write_shared_memory_flag(SHARED_SPEAKER_BUSY, True)
    
    def unset_speaker_busy(self):
        self.process_pool.get_memory_manager().write_shared_memory_flag(SHARED_SPEAKER_BUSY, False)
    
    def set_vad_detected(self):
        self.process_pool.get_memory_manager().write_shared_memory_flag(SHARED_VAD_DETECTED, True)
    
    def unset_vad_detected(self):
        self.process_pool.get_memory_manager().write_shared_memory_flag(SHARED_VAD_DETECTED, False)
    
    def is_vad_detected(self) -> bool:
        return self.process_pool.get_memory_manager().read_shared_memory_flag(SHARED_VAD_DETECTED)
    
    def set_transcriber_busy(self):
        self.process_pool.get_memory_manager().write_shared_memory_flag(SHARED_TRANSCRIBER_BUSY, True)
    
    def unset_transcriber_busy(self):
        self.process_pool.get_memory_manager().write_shared_memory_flag(SHARED_TRANSCRIBER_BUSY, False)
    
    def is_transcriber_busy(self) -> bool:
        return self.process_pool.get_memory_manager().read_shared_memory_flag(SHARED_TRANSCRIBER_BUSY)

    def is_interaction_busy(self) -> bool:
        """
        Something of an interaction is going on: the user is speaking (voice detected), the speech is being
        transcribed, the chatbot is answering or the speaker is speaking.

        It only looks at those busy flags. The hold time after an answer (waiting for the user to go on) is not part of it.
        Whatever should not talk over an interaction, or run while there is one, asks this.
        """
        return len(self.get_busy_interaction_flags()) > 0

    def get_busy_interaction_flags(self) -> list[str]:
        """
        The names of the flags of is_interaction_busy() that are up now: "chatbot", "speaker", "transcriber", "vad".

        The VAD flag only counts while the microphone is listening. A muted microphone is not hearing anybody, and the
        flag can be left up when the input stream is stopped in the middle of a sound (the "speech end" only arrives
        when the stream starts again), which used to hold everything that waits for Pitxu to be idle.
        """
        busy = []
        if self.is_chatbot_busy():
            busy.append("chatbot")
        if self.is_speaker_busy():
            busy.append("speaker")
        if self.is_transcriber_busy():
            busy.append("transcriber")
        if self.is_vad_detected() and not self.is_microphone_muted():
            busy.append("vad")
        return busy
    
    def set_wake_up_button_pressed(self):
        self.process_pool.get_memory_manager().write_shared_memory_flag(SHARED_WAKE_UP_BUTTON_PRESSED, True)
    
    def unset_wake_up_button_pressed(self):
        self.process_pool.get_memory_manager().write_shared_memory_flag(SHARED_WAKE_UP_BUTTON_PRESSED, False)
    
    def request_speech_interrupt(self):
        self.process_pool.get_memory_manager().write_shared_memory_flag(SHARED_SPEECH_INTERRUPT_REQUESTED, True)

    def is_speech_interrupt_requested(self) -> bool:
        return self.process_pool.get_memory_manager().read_shared_memory_flag(SHARED_SPEECH_INTERRUPT_REQUESTED)

    def unset_speech_interrupt_requested(self):
        self.process_pool.get_memory_manager().write_shared_memory_flag(SHARED_SPEECH_INTERRUPT_REQUESTED, False)

    def is_wake_up_button_pressed(self) -> bool:
        return self.process_pool.get_memory_manager().read_shared_memory_flag(SHARED_WAKE_UP_BUTTON_PRESSED)

    # --------- Internal helper functions ---------

    def _get_active_background_display_queue(self):
        """
        Get the active background display queue.

        Returns:
            str: The queue name of the active background display.
        """
        return self.background.get_queue()
    
    def _get_active_background_display_busy_flag(self):
        """
        Get the active background display busy flag.

        Returns:
            str: The busy flag name of the active background display.
        """
        return self.process_pool.get_busy_flag_from_related_queue(self.background.get_queue())
    
    def _get_active_foreground_display_queue(self):
        """
        Get the active foreground display queue.

        Returns:
            str: The queue name of the active foreground display.
        """
        return self.foreground.get_queue()

    def _get_active_foreground_display_busy_flag(self):
        """
        Get the active foreground display busy flag.

        Returns:
            str: The busy flag name of the active foreground display.
        """
        return self.process_pool.get_busy_flag_from_related_queue(self.foreground.get_queue())

    def _get_active_status_display_queue(self):
        """
        Get the active status display queue.

        Returns:
            str: The queue name of the active status display.
        """
        return self.status.get_queue()

    def _get_active_status_display_busy_flag(self):
        """
        Get the active status display busy flag.

        Returns:
            str: The busy flag name of the active status display.
        """
        return self.process_pool.get_busy_flag_from_related_queue(self.status.get_queue())
        
