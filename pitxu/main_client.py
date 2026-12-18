from pyxavi import Dictionary, full_stack

from pitxu.lib.core.base_main import BaseMain
from pitxu.lib.core.client_turn import ClientTurn
from pitxu.lib.tooling.client_tool_host import ClientToolHost
from pitxu.lib.core.client_listener import ClientListener
from pitxu.lib.utils.emoji_stats import EmojiStats
from pitxu.lib.chatbot.chatbot_session_manager import ChatbotSessionManager
from pitxu.lib.interaction.reactions import Reactions
from pitxu.lib.objects import ChatbotResponse
from pitxu.lib.microservice.client import Client
from pitxu.lib.tooling.pending_requests import PendingRequests

from pitxu.lib.microservice.microservice_base import MicroserviceBase

import sounddevice
import threading
import time
from datetime import datetime, timedelta
import asyncio

class MainClient(BaseMain):
    """
    The Client: the extension of Pitxu that runs in another device (a small one). The user presses the trigger button,
    speaks, and presses it again: the audio goes to Main as it is recorded, and Main (with its own transcription, the
    shared conversation and its tools) answers. The Client shows the answer and says it.

    With `client.listening: vad` the button only wakes the Client up: it listens during the hold time (as Main does after
    an answer, and after the greeting) and a voice activity detector (`ClientListener`) decides when the user starts and
    stops speaking. The button then skips the listening. The microphone is open only in that window: it is closed while
    the Client thinks and speaks, so it does not hear itself.

    The flow of the turn is `ClientTurn` (pitxu/lib/core/client_turn.py), that calls the `turn_*` methods below to
    show, say and mute. See docs/client_turns.md.
    The life cycle (state, signals, closing, language statics, buttons) is the one of BaseMain.
    """

    _last_connectivity_check_within_interaction: datetime = None
    _seconds_before_check_within_interaction: int = 5

    _chatbot_session_manager: ChatbotSessionManager = None
    _client_stream: sounddevice.RawInputStream = None

    _execution_mode: str = "client"

    _chatbot_client_callbacks: dict[str, callable] = None
    # The role of the tools that are not primary, by function name: decides which tool call takes the screen.
    _chatbot_tool_roles: dict[str, str] = None
    _tool_host: ClientToolHost = None

    _reactions: Reactions = None

    _client: Client = None
    _turn: ClientTurn = None
    # Listening by voice (`client.listening: vad`): the listener, and when the turn started (for the hold time).
    _voice: bool = False
    _listener: ClientListener = None
    _turn_began_at: float = 0.0
    # The turns in a row that Main found empty (see turn_over), and how many are forgiven before they count for the hold time.
    _empty_in_a_row: int = 0
    DEFAULT_MAX_EMPTY_TURNS: int = 3

    TRIGGER_BUTTON: str = "WAKE_UP"

    # Main restarts after a language change (see "Waiting for Main to restart"): the `running_since` it had when it said so
    #   (the answer sets it, the end of the turn takes it), whether the wait is going on, and the cancel by the button.
    _restart_pending: bool = False
    _restart_previous_start = None
    _waiting_for_main: bool = False
    _restart_cancelled: threading.Event = threading.Event()

    # The screen stays on, after an answer, for the hold time. Then it goes idle.
    _holding: bool = False
    # The partial transcription is shown at most this often, so the display is not flooded with paints.
    PARTIAL_EVERY_SECONDS: float = 1.0

    # The network effect is already on the screen for this turn (it is shown once: see _show_network_effect()).
    _networking_shown: bool = False
    # How much of the hold time had passed when the button was pressed inside it: the bar waits there while the user speaks.
    _hold_seconds_frozen: float = 0.0
    _last_partial_shown_at: float = 0.0

    async def run(self):

        sw_init = self._stopwatch.start(name="init")

        # The LED first: it says "loading" until the greeting is said (what it shows from the shared memory is wired with the core).
        self._initialize_status_led()

        # Execute the initial maintenance tasks
        self._maintenance.clean_previous_mocked_images()
        self._maintenance.clean_previous_generated_audios()

        # Initialise the Interaction manager, with Process pool, shared memory, displays, painter and TTS.
        self._initialize_core()
        # This is the only one that initializes BEFORE showing the phase. We need interaction() to be ready!
        self._interaction.show_init_phases(1, text="💬 Interactions")

        # The animations (the emojis, the thinking one...) are loaded by the display, and only when asked: without it the
        #   first animation to show fails. Main does the same.
        self._interaction.initialize_animations()

        # A friendly face as soon as it can be shown (`animations.startup`, none if not set). It has no flag to live by: the
        #   animation of the greeting takes its place, and the listening one, if the greeting is not there to do it.
        startup_animation = self._xconfig.get("animations.startup", None)
        if startup_animation:
            self._interaction.show_animation_for_seconds(startup_animation, None)

        # Who this device is for Main, and the turn that follows the trigger button.
        self._interaction.show_init_phases(2, text="🗣️  Turns")
        self._initialize_turn()

        # Load all language statics, like the exit words and the greeting / goodbye sentences
        self._interaction.show_init_phases(3, text="🔤 Language Statics")
        self._load_language_statics()

        # Initialise the Buttons module
        self._interaction.show_init_phases(4, text="🔘 Buttons")
        self._initialize_trigger_button()

        try:
            self._interaction.show_init_phases(5, text="🎙️  Microphone")

            # The samplerate that the Client records at: Main asks for it, and refuses the turn if it differs.
            # Main wants 16kHz, mono, 16 bit.
            samplerate = self._turn_sample_rate()

            with sounddevice.RawInputStream(
                            samplerate=samplerate,
                            blocksize=0,
                            device=self._xconfig.get("speech-to-text.input_device", None),
                            dtype="int16",
                            channels=1,
                            callback=self._microphone_callback) as input_stream:
                self._client_stream = input_stream

                # Load the Chatbot Callbacks definitions,
                #   that are needed to react on the possible tool calls in the answers.
                self._interaction.show_init_phases(6, text="🤖 Chatbot")
                await self._initialize_chatbot()

                # Initialize the Reactions class
                self._interaction.show_init_phases(7, text="⚡️ Reactions")
                self._initialize_reactions(input_stream=input_stream)

                # The trigger button, push to talk: the press starts the turn, the release ends the audio.
                #   They never block: ClientTurn works in its own thread.
                self._interaction.show_init_phases(8, text="↩️  Button Callbacks")
                self._buttons.set_pressed_callback(
                    button_name=self.TRIGGER_BUTTON,
                    callback=self._on_trigger_button,
                    kargs={"cls": self, "button_name": self.TRIGGER_BUTTON})
                self._buttons.set_released_callback(
                    button_name=self.TRIGGER_BUTTON,
                    callback=self._on_trigger_button_released,
                    kargs={"cls": self, "button_name": self.TRIGGER_BUTTON})

                # Just to support the mocked buttons, we start listening for events.
                self._buttons.start_listening()

                self._interaction.show_init_phases(9, text="⏱️  Schedulers")
                self._initialize_schedulers()

                # Before interacting, check the connectivity with the server, and if not connected, show an error and wait until it's back.
                already_shown_connectivity_error = False
                while not self.check_connectivity():
                    try:
                        if not already_shown_connectivity_error:
                            # No connectivity, show an error and wait for connectivity to be back.
                            error_message = self._xconfig.get("language.connectivity_error." + self._xparams.get("language"))
                            self._interaction.show_error(text=error_message)
                            already_shown_connectivity_error = True

                        await asyncio.sleep(self._seconds_before_check_within_interaction)
                    except (KeyboardInterrupt, SystemExit):
                        raise KeyboardInterrupt("Pressed Control + C while waiting for connectivity in MainClient run loop.")

                # Without its credentials the Client cannot use Main: it tells so, instead of waiting for the first press.
                if not self._client.has_credentials():
                    self._xlog.error("🛑 PITXU_CLIENT_ID and PITXU_SERVER_TOKEN are not in the .env: Main will not accept this Client. "
                                     "`bin/pitxu generate_token <client_id>` in Main gives them.")
                    self._interaction.show_error(text=self._turn_message("no_credentials"))

                # Welcome greeting
                sw_greeting = self._stopwatch.start(name="greeting")
                self._interaction.show_init_phases(10, text="👋 Greeting")
                self._greet_and_hold()
                self._led_input("starting", False)
                self._xlog.debug("⏱️  Greeting: " + str(self._stopwatch.stop(sw_greeting)))
                self._xlog.debug("⏱️  Initialisations: " + str(self._stopwatch.stop(sw_init)))

                # At this point, all initialisations are done.
                self._interaction.show_init_phases(11, text="✅ Ready")
                self._xlog.info("✅ All initialisations done, entering idle state, waiting for interactions...")

                # What Main announces (the reminders) is announced here too: its `/status` tells when there is something.
                self._maintenance.set_status_listener(self._on_main_status)

                # Wait until a signal asks to close.
                await self._wait_until_exit()

        except KeyboardInterrupt:
            self._xlog.info("Pressed Control + C from MainClient")
        except Exception as e:
            self._xlog.error("🛑 Error in MainClient run loop: " + str(e))
            self._xlog.error(full_stack())

        # However it happened, just close nicely.
        self.close_nicely()

    # ------------- End of the main method run() -------------

    def _greet_and_hold(self):
        """
        The greeting, in the language of this moment, and the hold time that follows it (a listening window by voice).
        It is what the Client does at startup and when Main is back from a restart (a language change).
        """
        # No idle mode here: it only dims the screen, and the screen has to be on for the greeting and for the hold time
        #   that follows it. The idle mode comes when that time is over (see _every_second_extras).
        # The greeting does not come from the chatbot, so there is no emotion: the default animation goes with it.
        self._reactions.show_animation(Reactions.DEFAULT_ANIMATION)
        # Gathering it shows the network effect alone: the thinking animation would take the place of the startup one.
        self._interaction.say(self._greeting_sentence, networking_animation=False)

        # There was a greeting after all: the hold time starts now.
        self._last_interaction_datetime = datetime.now()
        self._holding = True

        # No clearing of the displays here: the effects of the greeting clean themselves when their flags go down, and
        #   the init phases are not shown by the Client. The queues are awaited, so the listening starts on a quiet display.
        self._interaction.wait_for_all_queues_to_empty()
        # The bar of the hold time comes now, not at the next tick: no empty moment after the greeting.
        #   By voice the hold time is a listening window, as in Main after the greeting.
        if self._voice:
            self._open_listening_window("greeting", reset_mark=False)
        else:
            self._show_hold_bar_now()

    # ------------- Waiting for Main to restart (a language change) -------------
    #
    # The answer of a language change says `restarting`: Main restarts itself once the notice is said. Nobody is there to
    #   listen meanwhile, so the Client shows the restarting animation and asks Main how it is doing (`/status`, one call at
    #   a time) until it is a new process (`running_since` changed) and ready. Then it greets in the new language.

    DEFAULT_RESTART_WAIT_SECONDS: float = 120.0
    DEFAULT_RESTART_POLL_SECONDS: float = 2.0
    DEFAULT_RESTART_ANIMATION: str = "gear"

    def _begin_restart_wait(self, previous_start):
        """ Starts the wait (its own thread: the turn is over and the buttons must keep working). """
        self._waiting_for_main = True
        self._led_input("restarting", True)
        self._restart_cancelled.clear()
        # Main going away is expected: the failures of these calls are not a bad connection.
        MicroserviceBase.pause_connection_health(True)
        self._holding = False
        self._wake_up("main restarting", reset_mark=True)
        animation = self._xconfig.get("animations.restarting", self.DEFAULT_RESTART_ANIMATION)
        if animation:
            self._interaction.show_animation_for_seconds(animation, None)
        self._xlog.info("⏳ Main is restarting (language change): waiting for it to be back.")
        threading.Thread(target=self._wait_for_main, args=(previous_start,), name="MainRestartWait", daemon=True).start()

    def _wait_for_main(self, previous_start):
        """
        Polls `/status`: back is a new process (another `running_since`) that is ready. A Main that does not tell the previous
        one is back as soon as it was seen away and answers ready.
        """
        outcome = "timeout"
        try:
            limit = float(self._xconfig.get("client.restart_wait_seconds", self.DEFAULT_RESTART_WAIT_SECONDS))
            every = float(self._xconfig.get("client.restart_poll_seconds", self.DEFAULT_RESTART_POLL_SECONDS))
            deadline = time.monotonic() + limit
            seen_away = False
            status = None
            while self._is_pitxu_active:
                status = self._client.probe_status()
                app = (status or {}).get("app") or {}
                if not status or status.get("status") != "ok" or not app.get("ready", True):
                    seen_away = True
                elif (app.get("running_since") != previous_start) if previous_start else seen_away:
                    outcome = "back"
                    break
                if time.monotonic() >= deadline:
                    break
                if self._restart_cancelled.wait(every):
                    outcome = "cancelled"
                    break
            else:
                outcome = "closing"
        except Exception as e:
            self._xlog.error("🛑 Error while waiting for Main to restart: " + str(e))
            outcome = "error"
        finally:
            MicroserviceBase.pause_connection_health(False)
            self._waiting_for_main = False

        if outcome == "closing":
            return
        try:
            self._after_restart_wait(outcome, status)
        except Exception as e:
            self._xlog.error("🛑 Error after waiting for Main to restart: " + str(e))
            self._xlog.debug(full_stack())

    def _after_restart_wait(self, outcome: str, status: dict | None):
        self._led_input("restarting", False)
        self._interaction.clear_animations_display()
        if outcome == "back":
            language = (((status or {}).get("parameters")) or {}).get("language")
            if language:
                self.turn_language(language)
            self._xlog.info("✅ Main is back: greeting.")
            self._greet_and_hold()
            return
        if outcome == "cancelled":
            self._xlog.info("Button pressed while waiting for Main: not waiting any more.")
            self._interaction.set_idle_mode_on()
            self._end_listening_phase("restart wait cancelled by the button", mute=False, clear_bar=True)
            return
        self._xlog.warning(f"🟠 Main did not come back ({outcome}).")
        self._interaction.show_error(text=self._turn_message("unreachable"))

    # ------------- The trigger button and the microphone -------------

    @staticmethod
    def _on_trigger_button(button, cls: "MainClient" = None, button_name: str = None):
        """
        The press of the trigger button. All the flow is in ClientTurn: this only hands it over. By voice, a press
        while a turn is in course is the same (cancel, skip the speech), but when idle it is about the listening:
        it wakes the Client up, or skips it if it was listening.
        """
        if cls._waiting_for_main:
            # Main is restarting: the press gives up the wait.
            cls._restart_cancelled.set()
            return
        if cls._voice and not cls._turn.is_active():
            if cls._listener.is_listening:
                cls._skip_listening()
            else:
                cls._open_listening_window("trigger button pressed")
            return
        cls._turn.on_button()

    @staticmethod
    def _on_trigger_button_released(button, cls: "MainClient" = None, button_name: str = None):
        """ The release of the trigger button: the user finished speaking. """
        if cls._waiting_for_main:
            return
        cls._turn.on_button_released()

    def _microphone_callback(self, indata, frames, time_info, status):
        """ Called from the audio thread for every block: the turn takes it if it is listening (by voice, the listener first). """
        if status:
            self._xlog.debug(f"*️⃣  Audio input callback's status: {status}")
        if self._voice:
            self._listener.feed(indata)
        else:
            self._turn.feed(indata)

    # ------------- What ClientTurn asks the Client to do (see client_turn.py) -------------

    def turn_starting(self):
        # Pressing it is a certain interaction: the screen leaves the idle mode now and the hold time stops counting.
        # A press INSIDE the hold time does not start it again: the bar stays where it was while the user speaks (the
        #   hold time starts anew after the answer, see turn_over). From the idle mode, it starts from the beginning.
        self._turn_began_at = time.monotonic()
        keep_the_bar = self._holding and self._last_interaction_datetime is not None
        self._hold_seconds_frozen = (self.get_seconds_since_last_interaction() or 0) if keep_the_bar else 0
        self._holding = False
        self._wake_up("trigger button pressed", reset_mark=not keep_the_bar)

    def turn_connection_lost(self, kind: str, reply: dict):
        # The button is held and Main cannot be reached: the user knows it now, not after letting go. The turn goes on asking.
        self._interaction.clear_foreground_display()
        self._interaction.show_error(text=self._turn_message(kind, reply))

    def turn_language(self, language: str):
        """
        Main reports its language in every reply. This device has no models: following it is changing what it says by itself
        (greeting, goodbye, exit and trigger words, the notices of the power actions...), which is spoken with Main's voice.
        """
        current = self._xparams.get("language")
        if language == current:
            return
        if language not in (self._supported_languages or []):
            self._xlog.warning(f"🟠 Main reports the language [{language}], which this device does not support: ignored.")
            return
        self._xlog.info(f"🌐 Main speaks [{language}] now (this device had [{current}]): following it.")
        self._xparams.set("language", language)
        # What keeps its own copy of the parameters.
        for part in (self._interaction, self._reactions):
            if part is not None:
                part.set_language(language)
        # So a restart of this device starts with it.
        self._state.set("language", language)
        self._load_language_statics()

    def turn_connection_back(self):
        # It works again while the button is still held: the user sees it for a moment, then the microphone opens.
        self._interaction.clear_foreground_display()
        animation = self._xconfig.get("animations.connected", None)
        if animation:
            self._interaction.show_animation_for_seconds(
                animation, float(self._xconfig.get("client.connected_seconds", ClientTurn.DEFAULT_CONNECTED_SECONDS)))

    def turn_started(self):
        # A new question: what a tool left pending from an earlier one (a turn that failed after the tool ran) is not of this answer.
        PendingRequests.clear()
        if self._voice:
            # The microphone has been open since the window opened and the user is already speaking: nothing to say
            #   "speak now" to. The listening animation is shown again, in case an error or the connection took its place.
            self._interaction.show_listening()
            return
        self._interaction.unmute_microphone(input_stream=self._client_stream)
        # Because the input stream starts with it, it may take a bit extra. That's why we wait.
        self._interaction.wait_for_microphone_to_be_unmuted()
        # The microphone is open: now Pitxu listens (the countdown of the hold time, if it was there, only waited).
        self._interaction.show_listening()
        self._interaction.show_arbitrary_icon_on_foreground(
            icon="🎙️",
            text="HOLD AND SPEAK",
            color=self._interaction.get_canvas_from_foreground_display().COLOR_GREEN)
        self._interaction.wait_for_foreground_display_queue_to_empty()

    def turn_partial(self, text: str):
        now = time.monotonic()
        if now - self._last_partial_shown_at < self.PARTIAL_EVERY_SECONDS:
            return
        self._last_partial_shown_at = now
        self._interaction.show_arbitrary_icon_on_foreground(
            icon="🎙️",
            text=text[-60:],
            color=self._interaction.get_canvas_from_foreground_display().COLOR_GREEN)

    def turn_audio_ended(self):
        """ The button was released. Called from the button callback: it must not wait for anything. The microphone stays
        open for the tail, `turn_processing` closes it. This only tells the user that the release was noticed.
        By voice it is the listener's worker that calls it (the speech ended): the listener stops hearing right away. """
        if self._voice:
            self._listener.mute()
        self._interaction.clear_foreground_display()
        self._show_network_effect()

    def turn_processing(self):
        self._stop_listening()
        self._interaction.clear_foreground_display()
        self._interaction.wait_for_foreground_display_queue_to_empty()
        self._interaction.wait_for_busy_foreground_display_to_idle()
        # Feedback to the user: the audio is registered and is being processed (already shown, if the release was seen).
        self._show_network_effect()

    def turn_transcribed(self, question: str):
        # The network flag stays UP: the Client now asks Main for the answer (a call that waits for the chatbot), and that is
        #   network too. It goes down in turn_answered (or turn_goodbye), right before the voice is asked for.
        self._log_debug("💬 Recognised dictate: " + question)
        # The thinking animation and the chatbot flag are up since the release (see _show_network_effect).
        # The question is shown while thinking.
        self._interaction.show_arbitrary_text_on_foreground_while_thinking(icon="👤", text=question, font_size=24)
        self._interaction.wait_for_background_display_queue_to_empty()

    def turn_exit_requested(self, question: str) -> bool:
        return self._text_has_exit_intention(question)

    def turn_goodbye(self, question: str):
        self._end_network_stage()
        self._interaction.unset_chatbot_busy()
        self._interaction.say(self._goodbye_sentence)

    def turn_answered(self, question: str, answer: dict) -> bool:
        """ Reacts to what Main answered (animation, tools) and says it. True if the conversation is over. """
        # The network effect and the chatbot flag stay UP while the reactions run: they take time (the tools' callbacks, the
        #   animation), and a gap without flags is a scanner that freezes and an LED that stops blinking before the voice is asked
        #   for. What the reactions show is for the speech (flag-gated), so nothing clashes. They go down right after, BEFORE the
        #   voice is asked for (see _end_network_stage).
        # Main restarts after this answer (a language change): the end of the turn waits for it instead of listening.
        self._restart_pending = bool(answer.get("restarting"))
        self._restart_previous_start = answer.get("running_since") if self._restart_pending else None
        chat_response = ChatbotResponse.from_dict({
            "text": answer.get("text", ""),
            "emotion": answer.get("emotion"),
            # The tools that act on the device of Main were not run there: their callbacks must not show anything here.
            "function_call_history": self._without_blocked_tools(answer.get("function_calls") or []),
        })
        reaction_started = time.perf_counter()
        try:
            self._xlog.info(f"Reacting to a Chatbot answer: \n\t- Text: {chat_response.text}\n\t- Function Calls: {chat_response.function_call_history.get_names()}")
            self._reactions.react_on_answer(chat_response=chat_response)
        except Exception as e:
            self._xlog.error("🛑 Error reacting to function call: " + str(e))
        finally:
            self._end_network_stage()
            self._interaction.unset_chatbot_busy()
        self._log_debug(f"⏱️ reactions: {time.perf_counter() - reaction_started:.2f}s")

        if not self._is_pitxu_active:
            # A reaction closed the application (shutdown, reboot, restart): the screen and the voice are gone, nothing is said.
            self._xlog.info("The application is closing because of what the answer asked: the answer is not said.")
            return True

        # This waiting happens BEFORE the answering phase: the reaction may have queued something on the display.
        queue_wait_started = time.perf_counter()
        self._interaction.wait_for_foreground_display_queue_to_empty()
        self._log_debug(f"⏱️ foreground queue wait: {time.perf_counter() - queue_wait_started:.2f}s")

        # The Client first needs to gather the voice from the server. Meanwhile, show the question as an overlay.
        if chat_response.text is not None and chat_response.text.strip() != "":
            self._interaction.show_arbitrary_text_on_foreground_while_networking(icon="👤", text=question, font_size=24)

        # The text was analysed by ClientTurn already: the exit is not decided here.
        self.deliver_outcome(question=question, answer=chat_response.text, exit_requested=False)
        return bool(answer.get("end_of_conversation"))

    def turn_interrupt_speech(self):
        # The speaker flag is the guard: a press when nothing is being said can never skip the next speech.
        if self._interaction.is_speech_interrupt_by_button_wanted() and self._interaction.is_speaker_busy():
            self._xlog.info("Button pressed while speaking. Interrupting the speech.")
            self._interaction.request_speech_interrupt()

    def turn_empty(self):
        # By voice: what the listener took for speech was noise or nothing Main understood. Nothing is shown or said:
        #   turn_over ends the effects and the listening goes on.
        self._log_debug("🙉 Nothing was heard in what was taken for speech: ignored.")

    def turn_failed(self, kind: str, reply: dict):
        # No answer is coming: a request that a tool left must not be done with the next one.
        PendingRequests.clear()
        self._stop_listening()
        self._interaction.end_listening()
        self._interaction.unset_communication_busy()
        self._networking_shown = False
        self._interaction.unset_chatbot_busy()
        self._interaction.clear_foreground_display()
        message = self._turn_message(kind, reply)
        self._interaction.show_error(text=message)
        if kind == "nothing_heard":
            # It is also said, as it always was: the user may not be looking.
            self._interaction.say(message)
        self._interaction.wait_for_foreground_display_queue_to_empty()
        self._interaction.wait_for_busy_foreground_display_to_idle()

    def turn_over(self, outcome: str, conversation_ended: bool):
        if not self._is_pitxu_active:
            # The answer asked to shut down, reboot or restart: everything is closed already, nothing is left to show or listen to.
            self._log_debug(f"The application is closing: nothing to do at the end of the turn ({outcome}).")
            return
        self._stop_listening()
        # Normally the thinking animation took its place long ago: this is for a turn that was cancelled while listening.
        self._interaction.end_listening()
        self._interaction.unset_communication_busy()
        self._networking_shown = False
        self._interaction.unset_chatbot_busy()
        if self._voice:
            self._interaction.unset_vad_detected()
        if outcome == "exit":
            self._xlog.info("Exit intention detected in the transcription, closing MainClient nicely.")
            self.close_nicely()
            return
        if self._restart_pending:
            # Main is restarting: there is nobody to listen to. The animation holds until it is back, then it is the greeting.
            self._restart_pending = False
            self._begin_restart_wait(self._restart_previous_start)
            return
        if conversation_ended:
            # Nothing is expected after the ending sentence: the screen goes idle right away.
            #   Same order as when the hold time is over: idle first, then the bar is taken away and the screen blanked.
            self._holding = False
            self._interaction.set_idle_mode_on()
            self._end_listening_phase("conversation ended", mute=False, clear_bar=True)
            return
        # The screen stays on for the hold time. A press inside it is a normal new turn.
        self._holding = True
        if outcome == "empty":
            # Nothing was heard: the countdown stays where it was when the noise started. The microphone was closed while
            #   Main was asked, so that time was not the user's to use, and it must not be taken from them.
            #   After `client.max_empty_turns` empties in a row the time of the turn counts again: a noisy room (a TV, the
            #   street) must not keep the Client awake, and Main busy, for ever. 0 never counts it.
            self._empty_in_a_row += 1
            since = self._hold_seconds_frozen
            limit = int(self._xconfig.get("client.max_empty_turns", self.DEFAULT_MAX_EMPTY_TURNS) or 0)
            if limit > 0 and self._empty_in_a_row > limit:
                since += time.monotonic() - self._turn_began_at
                self._log_debug(f"🙉 {self._empty_in_a_row} empty turns in a row: this one counts for the hold time.")
            self._last_interaction_datetime = datetime.now() - timedelta(seconds=since)
            self._last_interaction_paused_seconds = 0
        else:
            self._empty_in_a_row = 0
            self.reset_last_interaction_event_mark()
        if self._voice and outcome in ("finished", "empty"):
            # The user may go on speaking without pressing: listening again, as Main does after an answer.
            self._open_listening_window("answer delivered" if outcome == "finished" else "nothing heard", reset_mark=False)
            return
        # The bar is drawn now, not at the next one-second tick: the speech effects end with the speaker, and until the bar
        #   comes the screen would show their last frame (the mouth) or nothing at all.
        self._show_hold_bar_now()

    # ------------- Listening by voice -------------

    def _open_listening_window(self, reason: str, reset_mark: bool = True):
        """
        The Client listens: awake, the hold time counting, the microphone open and the listener hearing it. The listener
        ignores the audio while the Client speaks and a moment after it, and the first moments of the window.
        Idempotent. `reset_mark` False keeps the hold time where it is.
        """
        self._log_debug(f"👂 Opening the listening window [{reason}] (reset mark: {reset_mark}).")
        if reset_mark:
            self._empty_in_a_row = 0           # a new hold time (a press): the empties of the last one are forgiven
        self._wake_up(reason, reset_mark=reset_mark)
        self._holding = True
        # The animation first: starting the microphone stream takes some milliseconds, and the user should not wait for it.
        self._interaction.show_listening()
        self._interaction.unmute_microphone(input_stream=self._client_stream)
        self._listener.listen()
        self._show_hold_bar_now()

    def _close_listening_window(self):
        """ Nobody listens: the listener is deaf and the microphone stream is stopped (it saves battery). Idempotent. """
        self._listener.mute()
        self._interaction.mute_microphone(input_stream=self._client_stream)
        self._interaction.end_listening()

    def _skip_listening(self):
        """ The button while listening: the user does not want to speak now. The Client goes idle, as when the hold time is over. """
        self._xlog.info("Button pressed while listening: skipping the listening.")
        self._holding = False
        self._interaction.set_idle_mode_on()
        self._end_listening_phase("listening skipped by the button", mute=False, clear_bar=True)

    def _after_listening_phase_ended(self, reason: str):
        """ Taking the turn away from the user (the hold time is over, the conversation ended...) is closing the listening window too, by voice. """
        self._empty_in_a_row = 0
        if self._voice:
            self._close_listening_window()

    def _on_speech_start(self, pre_buffer: list):
        """ The listener heard the user start (its worker calls it): the turn is asked and the audio goes. """
        self._interaction.set_vad_detected()
        self._turn.speech_started(pre_buffer)

    def _on_speech_end(self):
        """ The listener heard the user stop (its worker calls it): the audio ends. """
        self._interaction.unset_vad_detected()
        self._turn.speech_ended()

    # ------------- What Main announces (the reminders). See docs/reminders.md -------------
    #
    # Main finds out that a reminder is due and announces it itself. Once it did, it keeps the announcement for the Clients
    #   and tells how many wait in its `/status`, which this device already asks every minute (the maintenance metrics): no
    #   extra polling. When it says there are some, the device gets them (authenticated, they have the text), announces them
    #   with the same screen, bell and hold as Main (the voice is its own), and tells Main that each one is done.
    #   If the device is busy then, the next `/status` says it again.

    # The ids that were announced here: if Main could not be told (the link failed), it gives it again and it is not said twice.
    _announced_from_main: list = []
    ANNOUNCED_REMEMBERED: int = 50
    # One check at a time (it is in its own thread, and the announcement takes seconds).
    _announcements_checking: threading.Lock = threading.Lock()

    def _on_main_status(self, status: dict):
        """ What `/status` of Main said (the maintenance asks every minute): if announcements are waiting, the device goes for them. """
        pending = ((status or {}).get("announcements") or {}).get("pending", 0)
        if not pending or not self._announcements_checking.acquire(blocking=False):
            return

        def check():
            try:
                self._check_announcements_from_main()
            except Exception as e:
                self._xlog.error(f"🛑 Error getting what Main announced: {e}")
            finally:
                self._announcements_checking.release()

        threading.Thread(target=check, name="AnnouncementsCheck", daemon=True).start()

    def _free_for_an_announcement(self) -> bool:
        """ Nothing is going on that an announcement would step on: no turn, no speech, no restart wait, nobody speaking. """
        return self._is_pitxu_active and not self._remote_turn_active() and not self._interaction.is_interaction_busy() \
            and not self._interaction.is_announcement_busy()

    def _check_announcements_from_main(self):
        """ One look at what Main announced: if the device is free, it announces what is there, the oldest first. """
        if not self._client.has_credentials() or not self._free_for_an_announcement():
            return
        reply = self._client.announcements()
        if reply.get("status") != "ok":
            return
        for announcement in reply.get("announcements") or []:
            if not self._free_for_an_announcement():
                return   # the next look finds it again
            if announcement.get("id") in self._announced_from_main:
                # Said already, Main was not told: it only needs to be told again.
                self._client.announcement_done(announcement["id"])
                continue
            self._announce_from_main(announcement)

    def _announce_from_main(self, announcement: dict):
        """
        Shows and says what Main announced, as Main does (see the announcement of Main) but without remembering it (Main did):
        the text and the bell on the screen, the voice, the hold on the screen and then idle. Then it tells Main it is done,
        said or not: failing again at every look would not help anybody.
        """
        self._log_debug(f"📝 Announcing what Main announced: {announcement.get('spoken')}")
        raised = said = False
        try:
            self._holding = False
            self._interaction.set_idle_mode_off()
            self._interaction.wait_for_foreground_display_queue_to_empty()
            self._interaction.wait_for_busy_foreground_display_to_idle()

            shown = {"count": announcement.get("count", 1), "title": announcement.get("title"), "screen": announcement.get("screen")}
            self._interaction.show_arbitrary_text_on_foreground_while_announcing(**self._announcement_layout(shown))
            animation = self._xconfig.get("animations.reminder", "reminder")
            if animation:
                self._interaction.show_animation_while_announcing(animation)
            self._interaction.wait_for_foreground_display_queue_to_empty()
            self._interaction.wait_for_animation_display_queue_to_empty()

            self._interaction.set_announcement_busy()
            raised = True
            # Nobody is heard while it is spoken, and the listening window (by voice) is over.
            self._end_listening_phase("reminder announcement", clear_bar=True)

            # The announcement network effect is the bell: the thinking animation would take its place.
            self._interaction.say(announcement["spoken"], networking_animation=False)
            said = True
        except Exception as e:
            self._xlog.error(f"🛑 Error announcing what Main announced: {e}")
        finally:
            self._announced_from_main = (self._announced_from_main + [announcement.get("id")])[-self.ANNOUNCED_REMEMBERED:]
            self._safe_step("announcement confirmed to Main", lambda: self._client.announcement_done(announcement["id"]))

            interrupted = False
            if said:
                interrupted = self._safe_step("announcement held on screen", self._hold_announcement_on_screen) is True
            if raised:
                self._safe_step("announcement flag lowered", self._interaction.unset_announcement_busy)
            if not interrupted:
                # As when a conversation ends: idle at once, the next interaction is the button (or the trigger words).
                def idle():
                    self._holding = False
                    self._interaction.set_idle_mode_on()
                    self._end_listening_phase("announcement over", mute=False, clear_bar=True)
                self._safe_step("idle after announcement", idle)

    # ------------- Helpers of the turn -------------

    def _show_hold_bar_now(self):
        """
        Draws the countdown bar of the hold time right away, with the percentage of this moment. The tick of every second
        keeps it going afterwards. Nothing if there is no hold time running.
        """
        if not self._holding or self._last_interaction_datetime is None:
            return
        seconds = self.get_seconds_since_last_interaction()
        if seconds is None:
            return
        percentage = self._holding_percentage_for(seconds)
        if percentage < 0:
            return
        self._last_processed_interaction_percentage = percentage
        self._interaction.show_interaction_holding_percentage(percentage)

    def _show_network_effect(self):
        """
        The network effect (the scanner) and its flag, ONCE per stage.
        The release of the button shows it at once, and the end of the audio asks for it again: a second registration
        while the flag is already up leaves the painter with a pair of callbacks that never takes the effect away.
        """
        if self._networking_shown:
            return
        self._networking_shown = True
        self._interaction.show_networking()
        self._interaction.set_communication_busy()
        # From the release on the answer is being prepared: the thinking animation is there while the audio travels,
        #   is transcribed and answered, not only for the last part. The same stage, so the same single registration.
        self._interaction.show_thinking()
        self._interaction.set_chatbot_busy()

    def _end_network_stage(self):
        """
        The audio, the transcription and the answer of Main are one network stage for the user, from the release on. It ends
        when the answer is here: the flag goes down BEFORE the voice is asked for, as `Interaction.say` waits for it to
        go busy (the speech synthesis raises it again) and idle. Next stage, next registration of the effect.
        """
        self._interaction.unset_communication_busy()
        self._networking_shown = False

    def _stop_listening(self):
        """ The microphone is closed (and its stream stopped). Safe to call when it already is. """
        if self._voice:
            self._listener.mute()
        self._interaction.mute_microphone(input_stream=self._client_stream)
        self._interaction.wait_for_microphone_to_be_muted()

    def _turn_sample_rate(self) -> int:
        return int(self._xconfig.get("client.input_samplerate", 16000))

    def _turn_message(self, kind: str, reply: dict = None) -> str:
        """ What the user reads (and hears, if it is said) for what happened. `reply` is what Main said, if it did. """
        language = self._xparams.get("language")
        if kind == "busy" and (reply or {}).get("reason") == "another_client":
            kind = "another_client"
        elif kind in ("unreachable", "timeout"):
            return self._xconfig.get("language.connectivity_error." + language)
        elif kind == "nothing_heard":
            return self._xconfig.get("language.transcription_error." + language, "I didn't understand you.")
        known = ("busy", "another_client", "unauthorized", "no_credentials", "network_slow")
        key = kind if kind in known else "failed"
        return self._xconfig.get(f"language.client_turn.{key}.{language}", self._xconfig.get(f"language.client_turn.{key}.en", "Something went wrong."))

    def _without_blocked_tools(self, function_calls: list) -> list:
        """
        The calls of the tools that did not run on this device: the ones that Main blocks for a Client, and the device tools
        that this device does not offer (Main answered "not available": reacting to them would do what was not done).
        The device tools that it does offer ran here, so their reactions (shutdown, reboot...) are kept.
        The tools that change Main as a whole (the language) ran on Main, which applies them itself: never reacted to here.
        """
        blocked = self._xconfig.get("remote.blocked_tools", None)
        if blocked is None:
            blocked = ChatbotSessionManager.DEFAULT_REMOTE_BLOCKED_TOOLS
        device = set(self._xconfig.get("remote.device_tools", None) or ())
        host = getattr(self, "_tool_host", None)
        offered = set(host.offered()) if host is not None else set()
        blocked = (set(blocked or ()) - device) | (device - offered) | set(ChatbotSessionManager.MAIN_TOOLS_WITHOUT_CLIENT_REACTION)
        return [pair for pair in function_calls
                if ((pair.get("function_call") or pair.get("function_response") or {}).get("name")) not in blocked]

    def _every_second_extras(self):
        """ The hold time of the Client: after an answer the screen stays on, and then it goes idle. """
        if self._turn is not None and self._turn.is_active():
            # The hold time is what comes AFTER the answer (turn_over starts it). While a turn is in course the countdown
            #   must not run: at 0% it would mute the microphone in the middle of what the user is saying.
            # The time that had passed when the turn started is kept as it was: the bar does not move (nor start again).
            self._last_interaction_datetime = datetime.now() - timedelta(seconds=self._hold_seconds_frozen)
            self._last_interaction_paused_seconds = 0
            return
        if not self._holding or self._interaction.is_speaker_busy() or self._last_interaction_datetime is None:
            return
        since = self.get_seconds_since_last_interaction()
        if since > self._seconds_to_hold_interaction_answer:
            self._holding = False
            # Same order as the base countdown: idle first, then the bar is taken away.
            self._interaction.set_idle_mode_on()
            self._end_listening_phase("hold time over", mute=False, clear_bar=True)
            return
        # The microphone is closed between turns, so the base countdown does not run: the bar is drawn here. (By voice the
        #   microphone is open during the hold time: the base countdown draws it.)
        if self._voice and not self._interaction.is_microphone_muted():
            return
        if not self._interaction.is_background_display_busy():
            percentage = self._holding_percentage_for(since)
            if percentage >= 0:
                self._last_processed_interaction_percentage = percentage
                self._interaction.show_interaction_holding_percentage(percentage)

    def _remote_turn_active(self) -> bool:
        """ A turn of the Client is in course: the idle recovery of the minute task must not open the microphone. """
        return self._waiting_for_main or (self._turn is not None and self._turn.is_active())

    def _before_closing_resources(self):
        self._restart_cancelled.set()
        # A turn in course is given back to Main, so it is not left waiting for this device.
        if self._listener is not None:
            self._safe_step("client listener", self._listener.stop)
        if self._turn is not None:
            self._safe_step("client turn", self._turn.close)

    # ------------ Initializations and closings -------------

    def _instantiate(self):
        """
        The initialization of the MainClient itself, what you would include in __init__().
        The state, the language, the maintenance and the stopwatch are the common ones (BaseMain).
        """
        super()._instantiate()

        # Interaction with the Pitxu server
        self._client = Client(config=self._xconfig, params=self._xparams)

    def _initialize_turn(self):
        """
        The turn that follows the trigger button. It needs the microservice Client (the calls to Main) and this class
        for what is shown, said and muted.
        """
        self._turn = ClientTurn(
            client=self._client,
            ui=self,
            sample_rate=self._turn_sample_rate(),
            queue_seconds=float(self._xconfig.get("client.audio_queue_seconds", ClientTurn.DEFAULT_QUEUE_SECONDS)),
            tail_seconds=float(self._xconfig.get("client.end_tail_seconds", ClientTurn.DEFAULT_TAIL_SECONDS)),
            logger=self._xlog,
            # The release event can get lost: the pin is read while the audio goes.
            is_held=lambda: self._buttons.is_pressed(self.TRIGGER_BUTTON),
            max_seconds=float(self._xconfig.get("client.max_turn_seconds", ClientTurn.DEFAULT_MAX_SECONDS)),
            release_grace_seconds=float(self._xconfig.get("client.release_grace_seconds", ClientTurn.DEFAULT_RELEASE_GRACE_SECONDS)),
            start_retry_seconds=float(self._xconfig.get("client.start_retry_seconds", ClientTurn.DEFAULT_START_RETRY_SECONDS)),
            connected_seconds=float(self._xconfig.get("client.connected_seconds", ClientTurn.DEFAULT_CONNECTED_SECONDS)),
            batch_seconds=float(self._xconfig.get("client.audio_batch_seconds", ClientTurn.DEFAULT_BATCH_SECONDS)),
            speech_retry_seconds=float(self._xconfig.get("client.speech_retry_seconds", ClientTurn.DEFAULT_SPEECH_RETRY_SECONDS)),
            tool_host=self._tool_host)
        self._initialize_listener()

    def _initialize_listener(self):
        """
        `client.listening`: `ptt` (default) is the button held while speaking. `vad` is the listener: the button wakes the
        Client up and the user speaks, with no button held. The VAD settings are those of Main (`speech-to-text.vad.*`)
        unless the Client has its own (`client.vad.*`).
        """
        mode = str(self._xconfig.get("client.listening", "ptt") or "ptt").strip().lower()
        if mode not in ("ptt", "vad"):
            self._xlog.warning(f"🟠 client.listening [{mode}] is not 'ptt' or 'vad': using 'ptt'.")
            mode = "ptt"
        self._voice = mode == "vad"
        if not self._voice:
            return

        def vad_setting(name: str, default: float) -> float:
            return float(self._xconfig.get(f"client.vad.{name}", self._xconfig.get(f"speech-to-text.vad.{name}", default)))

        self._listener = ClientListener(
            on_speech_start=self._on_speech_start,
            on_audio=self._turn.feed,
            on_speech_end=self._on_speech_end,
            sample_rate=self._turn_sample_rate(),
            threshold=vad_setting("threshold", ClientListener.DEFAULT_THRESHOLD),
            attack_seconds=vad_setting("attack", ClientListener.DEFAULT_ATTACK_SECONDS),
            release_seconds=vad_setting("release", ClientListener.DEFAULT_RELEASE_SECONDS),
            logger=self._xlog,
            # The Client speaks through its own speaker, next to the microphone: it must not hear itself.
            should_skip=lambda: self._interaction is not None and self._interaction.is_speaker_busy(),
            guard_seconds=float(self._xconfig.get("client.echo_guard_seconds", 0.4)),
            # The VAD adapts its threshold to the room, so any sound a little above it is "speech": noises that never get
            #   this loud are dropped here, before they cost a round trip to Main. 0 (default) tells every speech.
            min_peak_level=vad_setting("min_peak_level", 0.0),
            # How fast the VAD's threshold follows a noise that grows (the library's default is 0.0025 per block, slow). 0: its default.
            adapt_up_rate=vad_setting("adapt_up_rate", 0.0))
        self._listener.start()
        self._xlog.info(f"🎧 Listening by voice (threshold {self._listener._settings[0]}, release {self._listener._settings[2]}s, "
                        f"minimum peak {self._listener._min_peak:g}, adapt up {self._listener._adapt_up_rate or 'default'}): the trigger button wakes the Client up, and skips the listening.")

    async def _initialize_chatbot(self):
        """
        Initializes the Session Manager and gathers the callbacks definition.

        The Client does not ask any chatbot: Main does. But the answers may involve tools that the Client reacts on
        (the screen of a list, an animation), and their callbacks are defined by the tools.
        """
        # The tools take what they need from their own params, as Main gives them to its chatbot: they register status
        #   lines (status_shortcuts), answer in the language, and some need the tokens.
        chatbot_session_manager = ChatbotSessionManager(config=self._xconfig, params=Dictionary({
            "api_key": self._xparams.get("api_key", None),
            "github_token": self._xparams.get("github_token", None),
            "mail": self._xparams.get("mail", None),
            "language": self._xparams.get("language"),
            "status_shortcuts": self._interaction.get_status_shortcuts(),
        }))
        await chatbot_session_manager.initialize()
        self._chatbot_client_callbacks = chatbot_session_manager.get_client_callbacks_by_function_name()
        self._chatbot_tool_roles = chatbot_session_manager.get_tool_roles_by_function_name()
        # The tools of this device that Main's chatbot may ask for (`client.tools`, none by default). The commands are the ones
        #   created above, with this device's own monitors: what they read or change is this device.
        self._tool_host = ClientToolHost(
            tools=chatbot_session_manager.get_tools_by_name(),
            allowed=self._xconfig.get("client.tools", None) or (),
            timeout_seconds=float(self._xconfig.get("client.tool_timeout_seconds", ClientToolHost.DEFAULT_TIMEOUT_SECONDS)),
            max_result_chars=int(self._xconfig.get("remote.tool_result_max_chars", ClientToolHost.DEFAULT_MAX_RESULT_CHARS)),
            logger=self._xlog)
        # The turn is created before the chatbot is initialized: it is given the host now.
        if self._turn is not None:
            self._turn.set_tool_host(self._tool_host)
        if self._tool_host.offered():
            self._xlog.info(f"🔧 This device runs these tools for the chatbot: {self._tool_host.offered()}")

    def _initialize_trigger_button(self):
        """
        Initializes the buttons (BaseMain) and chooses the one that triggers the recording.
        """
        self._initialize_buttons()

        if self._buttons.buttons is not None and len(self._buttons.buttons) > 0:
            button_names = list(self._buttons.buttons.keys())
            self._xlog.info(f"Initialized buttons: {button_names}")

            if self.TRIGGER_BUTTON not in button_names:
                self._xlog.warning(f"🟠 Trigger button '{self.TRIGGER_BUTTON}' not found in initialized buttons: {button_names}. " +
                                   f"Assigning the trigger functionality to the first button in the list: {button_names[0]}")
                self.TRIGGER_BUTTON = button_names[0]
        else:
            self._xlog.error("No buttons initialized. The trigger button will not be available. Closing.")
            self.close_nicely(avoid_final_exit=False)

    
    def check_connectivity(self):
        """
        Checks the connectivity with the server by sending a ping request.
        If the ping fails, it shows an error on the screen and says it.
        """

        self._log_debug("Checking connectivity with the server...")
        have_connectivity = False
        try:
            if self._maintenance.is_pitxu_server_alive():
                self._log_debug("✅ Connectivity with the server.")
                have_connectivity = True
            else:
                self._log_debug("❌ No connectivity with the server.")
                have_connectivity = False
        except Exception as e:
            self._xlog.error("🛑 Connectivity check failed: " + str(e))
            have_connectivity = False
        
        return have_connectivity
    
    def _closing_steps(self) -> dict:
        """ What the Client releases when it closes, besides what every application does. See BaseMain.CLOSING_SEQUENCE for the order. """
        steps = self._common_closing_steps()

        # The displays are the real ones of the device: they must be blank, and their processes done with it,
        #   before the processes finish.
        steps["displays clearing"] = self._clear_displays_and_wait

        return steps

    def _clear_displays_and_wait(self):
        self.clear_displays()

        # Wait for all the queues and processes to get empty
        self._interaction.wait_for_all_queues_to_empty()
        self._interaction.wait_for_all_busy_processes_to_idle()
    

    def clear_displays(self):
        if self._interaction.displays_are_combined():
            self._log_debug("Clearing the Combined Display.")
            self._interaction.clear_combined_display()
            return
        self._log_debug("Clearing the Foreground Display.")
        self._interaction.clear_foreground_display()
        self._log_debug("Clearing the Background Display.")
        self._interaction.clear_background_display()
        self._log_debug("Clearing the Animations Display.")
        self._interaction.clear_animations_display()

    def do_at_night_tasks(self):

        # At night, we want to clear the logs that are older than the retention period.
        self._maintenance.rotate_metrics_logs()

        # The use of the emojis of the day goes to the stats file.
        EmojiStats.flush()