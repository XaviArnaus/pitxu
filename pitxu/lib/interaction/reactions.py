from pyxavi import Config, Dictionary, full_stack
from pitxu.lib.abstract.pyxavi import PyXavi
from pitxu.lib.utils.app_state import AppState

from pitxu.lib.speech_to_text.input_stream import InputStream
from pitxu.lib.interaction.interaction import Interaction
from pitxu.lib.objects.chatbot_response import ChatbotResponse
from pitxu.lib.objects.function_call import FunctionCallPair
from pitxu.lib.canvas_v2.canvas import Canvas
from pitxu.lib.utils.text import Text
from pitxu.lib.command.system.conversation_flow import SystemConversationFlow
from pitxu.lib.utils.emoji_stats import EmojiStats
from pitxu.lib.tooling.language_request import LanguageChangeRequest
from pitxu.lib.tooling.pending_requests import PendingRequests
from pitxu.lib.tooling.tool_roles import plan_tool_calls

from functools import partial
from subprocess import call
import sys

class Reactions(PyXavi):

    # Support to triger interactions with the user
    interaction: Interaction = None

    # Link to the Tool callback functions, so we can trigger them.
    client_callbacks: dict = {}

    # The role of the tools that are not primary (see ToolRole), by function name. It decides which tool call takes the screen.
    tool_roles: dict = {}

    # Link to the close nicely function, so we can trigger it from a reaction if needed.
    close_nicely_callback: callable = None
    # Set when a reaction closed the application (power actions, language change): nothing can be shown or said any more.
    _closed_by_a_reaction: bool = False

    # Support to trigger a particular callback when the user intends to end the conversation.
    end_of_conversation_callback: callable = None

    # Support to trigger a particular callback when the user asks to remember the current conversation.
    remember_conversation_callback: callable = None

    # Support to behave with the microphone.
    input_stream: InputStream = None

    # Support to store state.
    state: AppState = None
    
    def __init__(self, config: Config, params: Dictionary):
        super(Reactions, self).init_pyxavi(config=config, params=params)

        if not params.key_exists("interaction") or not isinstance(params.get("interaction"), Interaction):
            raise Exception("Reactions class needs an Interaction instance passed in the params with key 'interaction'")
        self.interaction = params.get("interaction")

        if not params.key_exists("client_callbacks") or not isinstance(params.get("client_callbacks"), dict):
            raise Exception("Reactions class needs a dict with the client callbacks passed in the params with key 'client_callbacks'")
        self.client_callbacks = params.get("client_callbacks")

        # Optional: without roles every tool is primary, as before.
        if params.key_exists("tool_roles") and isinstance(params.get("tool_roles"), dict):
            self.tool_roles = params.get("tool_roles")

        if not params.key_exists("close_nicely_callback") or not callable(params.get("close_nicely_callback")):
            raise Exception("Reactions class needs a callable with the close nicely function passed in the params with key 'close_nicely_callback'")
        self.close_nicely_callback = params.get("close_nicely_callback")

        if params.key_exists("end_of_conversation_callback") and callable(params.get("end_of_conversation_callback")):
            self.end_of_conversation_callback = params.get("end_of_conversation_callback")

        if params.key_exists("remember_conversation_callback") and callable(params.get("remember_conversation_callback")):
            self.remember_conversation_callback = params.get("remember_conversation_callback")

        if params.key_exists("input_stream") and isinstance(params.get("input_stream"), InputStream):
            self.input_stream = params.get("input_stream")
        
        self.initialize()
    
    def initialize(self):
        self._xlog.info("Initializing Reactions")
        # Where the use of every emoji is saved (see EmojiStats).
        EmojiStats.configure(self._xconfig)

        # The app state is shared with the whole app: a second one on the same file would overwrite it with stale data.
        if self._xparams.key_exists("state") and self._xparams.get("state") is not None:
            self.state = self._xparams.get("state")
        else:
            self._xlog.warning("Reactions did not receive the shared app state, creating its own.")
            self.state = AppState(config=self._xconfig, params=self._xparams)

        self._log_debug("Done Initializing Reactions")

    def set_language(self, language: str) -> None:
        """ The language of the application changed: the texts that the reactions take from the config follow. """
        self._xparams.set("language", language)

    def react_on_answer(self, chat_response: ChatbotResponse) -> ChatbotResponse:
        """
        Reacts to the received answer beyond simply answering, like expressions, emotions, or actions.

        Args:
            chat_response (ChatbotResponse): The last response from the chatbot.
        
        Returns:
            ChatbotResponse: The possibly modified chatbot response after reacting to it.
        """

        # We do need a proper Chat Response. Otherwise just return.
        if chat_response is None or not isinstance(chat_response, ChatbotResponse):
            return chat_response

        # A new answer: whatever animation was requested for the previous one does not count.
        self.interaction.reset_animation_requested()

        # The tool accepted a new language during this answer: the chatbot may have called other tools after it, so the history
        #   (that keeps the last call only) cannot tell. The application restarts with it, and there is nothing else to react to.
        requested_language = LanguageChangeRequest.take()
        if requested_language is not None and requested_language in self._xconfig.get("app.supported_languages", []) \
                and requested_language != self._xparams.get("language"):
            if self._apply_language_change(requested_language):
                return chat_response

        # The same for the power tools: the chatbot may call another tool (memory) after asking to restart, shut down or reboot, and
        #   the history keeps the last call only. What the tool left as a request is done, whatever the last call was.
        if self._react_on_power_request():
            return chat_response

        # The whole logic for the code block needs to be reviewed.
        # The code can come in 2 ways:
        #   1. Inside the text, as part of the answer.
        #       - the code is extracted from the text when parsing the answer from the chatbot.
        #       - this should have priority over a function call with code.
        #   2. As a callback from a Tool
        #       - the code should be handled by the callback of the tool.
        # TODO: This is too messy, should be unified.

        # 1st. handle the case of having the code already post-processed as part of the answer.
        if chat_response.has_code() and len(chat_response.code) > 0:

            try:
                self._xlog.debug("⚡️ Reacting to an answer with code block inside the text")
                chat_response = self.handle_answer_with_code_block(chat_response)
            except Exception as e:
                self._xlog.error("🛑 Error reacting to an answer: " + str(e))
                self._xlog.debug(full_stack())

        # 2nd. handle the answer as an usual reaction.
        else:

            # The tool calls of the whole turn, not only the last one: the last one is often a helper of what the user asked for
            #   (the memory, the time to compute a reminder). The tools say what they are (see ToolRole), and ONE call takes the screen.
            plan = plan_tool_calls(chat_response.function_call_history.history, getattr(self, "tool_roles", {}))
            # The background calls never take the screen, but their callbacks still run (the small notice of a memory write).
            for background_pair in plan.background:
                self._xlog.debug("⚡️ Background tool call: " + str(background_pair.function_name))
                self.react_on_function_call(background_pair, text=chat_response.text)

            function_call_pair = plan.presentation
            callback_was_handled = False
            if function_call_pair is not None and function_call_pair.has_response():
                callback_was_handled = self.react_on_function_call(function_call_pair, text=chat_response.text)

            if not callback_was_handled and not self._xconfig.get("displays.show_answer_text", True):
                self._xlog.debug("⚡️ Not showing the text of the answer on the foreground display, as per configuration.")
            elif not callback_was_handled and self._show_answer_tables(chat_response.text):
                # The tables are on the screen, the rest of the text is only spoken.
                self._xlog.debug("⚡️ Reacting to an answer with a table, shown full screen while it is spoken.")
            elif not callback_was_handled:
                self._xlog.debug("⚡️ Reacting to an answer without code block or function call, just showing the text on the foreground display.")
                # The top right area does not render Markdown: show the text without its syntax.
                #   (The OVERALL text blocks, shown by the tools, do render it.)
                cleaned = Text.remove_markdown(chat_response.text)
                self._xlog.debug(f"Foreground text after removing the Markdown: [{cleaned}]")
                # Short text reads best centered; a list of lines reads best from the top left.
                several_lines = "\n" in (cleaned or "").strip()
                self.interaction.show_arbitrary_text_on_foreground_while_speaking(
                    icon="🧠",
                    text=cleaned,
                    align="left" if several_lines else "center",
                    valign="top" if several_lines else "center"
                )

        # A reaction closed the application (restart, language change...): there is nothing left to animate.
        if self._closed_by_a_reaction:
            return chat_response

        # And how the answer feels, as an animation while it is spoken, for any kind of answer.
        # If someone already asked for an animation for this answer (the callback of a tool, an error handler), that one wins.
        try:
            requested = self.interaction.get_animation_requested()
            if requested is not None:
                self._xlog.debug(f"🎭 The animation [{requested}] was already requested for this answer. Not adding the emotion [{chat_response.emotion}].")
            else:
                self.show_emotion(chat_response.emotion if chat_response.error is None else "sad")
        except Exception as e:
            self._xlog.error("🛑 Error showing the emotion of an answer: " + str(e))
            self._xlog.debug(full_stack())

        # We return the possibly modified chat response, so it can be spoken or shown as well.
        return chat_response
        
    
    # The reserved name of the animation that goes with what has no animation of its own: it is `animations.default_emotion`.
    DEFAULT_ANIMATION: str = "default"

    def _show_answer_tables(self, text: str) -> bool:
        """
        Shows the Markdown tables of an answer full screen, with the Markdown renderer, while the answer is spoken.
        The small text area flattens a table to lines, and the voice skips it (`text-to-speech.tables: "skip"`).
        Only the tables are shown: what comes around them is what the chatbot says.

        Returns:
            bool: True if there was a table and it was sent to the screen. False means that the caller shows the text as usual:
                no table, or the Markdown renderer is turned off (`canvas.markdown.enabled`) and it would draw the raw pipes.
        """
        if not self._xconfig.get("canvas.markdown.enabled", True):
            return False
        _, tables = Text.split_tables(text)
        if not tables:
            return False
        self.interaction.show_text_block_on_foreground_while_speaking(text=tables)
        return True

    def show_animation(self, animation: str, how: str = None, invalid_label: str = None) -> bool:
        """
        Shows an animation (one of `animations.map`) while something is spoken. It is the one way to ask for it.
        Every use is counted in the emoji stats (see EmojiStats), once the name is resolved.

        Args:
            animation (str): The name of the animation. `default` is the one of `animations.default_emotion`:
                what is spoken without the chatbot (like the greeting) and the answers without emotion use it,
                so the animations area is not left empty while Pitxu talks.
            how (str): How it was decided, for the stats (see EmojiStats). By default it is "default" when the
                animation is `default` and "requested" otherwise.
            invalid_label (str): For the stats, the label the chatbot made up when how is "invalid".

        Returns:
            bool: True if the animation was requested, False if there is nothing to show (no default configured).
        """
        if how is None:
            how = "default" if animation == self.DEFAULT_ANIMATION else "requested"

        if animation == self.DEFAULT_ANIMATION:
            animation = self._xconfig.get("animations.default_emotion", None)
            if not animation:
                self._xlog.debug("🎭 No default animation configured (animations.default_emotion). No animation.")
                return False
            self._xlog.debug(f"🎭 Using the default animation [{animation}].")

        self._xlog.debug(f"🎭 Showing the animation [{animation}] while speaking.")
        self.interaction.show_animation_while_speaking(animation)
        EmojiStats.count(animation, how, invalid_label)
        return True

    def show_emotion(self, label: str | None) -> bool:
        """
        Shows the animation of the emotion the chatbot said the answer has.
        Without a valid emotion (none, no tag, or a label that is not configured) it is the default animation.

        Args:
            label (str | None): The emotion, as the chatbot says it (one of `animations.emotions`).

        Returns:
            bool: True if an animation was requested, False otherwise (no emotion and no default configured).
        """
        emotions = self._xconfig.get("animations.emotions", None) or {}

        invalid_label = None
        if label is None:
            how = "no_tag"
            self._xlog.debug("🎭 The answer came without an emotion tag.")
        elif label == "none":
            how = "none"
            self._xlog.debug("🎭 The chatbot says the answer is neutral [none].")
        elif label not in emotions:
            # A label the chatbot made up, or that was taken out of the config, is not worth an error.
            how = "invalid"
            invalid_label = label
            self._xlog.debug(f"🎭 The emotion [{label}] is not one of the configured ones.")
        else:
            return self.show_animation(label, how="chosen")

        return self.show_animation(self.DEFAULT_ANIMATION, how=how, invalid_label=invalid_label)

    def react_on_function_call(self, function_call_pair: FunctionCallPair, text: str = None) -> bool:
        """
        Reacts to the received function call response, meaning that a Tool was used,
        and we're supposed to show anything on the screen.

        Args:
            function_call_pair (FunctionCallPair): The last response from the chatbot with a function call.
            text (str, optional): The text associated with the function call response. Defaults to None.
        
        Returns:
            bool: True if the function call was handled, False otherwise.
        """

        # The idea here is to be able to use the hardware as part of the response, like moving eyes,
        #   or showing the hour in the Display if asked for the time...
        #
        # More importantly, this is the way to perform a proper close_nicely(), besides just
        #   shutting down or rebooting the system without caring.
        # For this last point to happen, we need to control the answer of the tool, give something
        #   specific to search for here.

        # We do need a proper Function Call Pair (actually a response). Otherwise just return.
        if function_call_pair is None or \
            not isinstance(function_call_pair, FunctionCallPair) or \
            not function_call_pair.has_response():
            return False
        
        self._xlog.debug("⚡️ Reacting to function call: " + str(function_call_pair.function_name))

        # Now distribute according to what we received.
        result = True
        try:

            if function_call_pair.function_name == "error":

                # We got an error.
                self.handle_error(function_call_pair)
            
            elif function_call_pair.function_name in self.POWER_TOOLS and not self._power_request_confirmed(function_call_pair):

                # The tool did not say "done" (a device that did not answer, a tool that is not available there): the
                #   machine is not touched because of an error text.
                self._xlog.warning(f"🟠 [{function_call_pair.function_name}] did not return True: not doing it.")
                result = False

            elif function_call_pair.function_name == "shutdown_local_machine":

                # We got a shutdown request.
                self.handle_shutdown_request()

            elif function_call_pair.function_name == "reboot_local_machine":

                # We got a reboot request.
                self.handle_reboot_request()

            elif function_call_pair.function_name == "restart_application":

                # We got a restart request.
                self.handle_restart_request()
            
            elif function_call_pair.function_name == self.LANGUAGE_TOOL:

                # We got a language change request.
                self.handle_language_change_request(function_call_pair)
            
            elif function_call_pair.function_name == SystemConversationFlow.END_OF_CONVERSATION_TOOL_NAME:

                # We got an end of conversation request.
                self.handle_end_of_conversation_request(function_call_pair)

            elif function_call_pair.function_name == "remember_this_conversation":

                # We got a request to remember the current conversation.
                self.handle_remember_conversation_request(function_call_pair)

            elif function_call_pair.function_name in self.client_callbacks.keys():

                # We got a client tool callback, treat it generically.
                # Please note that this must go at the end of all possibilities, so we
                #   can allow particular implementations like the shutdown and reboot above.
                self.handle_client_callback(function_call_pair, text=text)

            else:

                self._xlog.debug("⚡️ No reaction implemented for this function call, just ignoring it: " + str(function_call_pair.function_name))
                result = False
            
            return result
        
        except Exception as e:
            self._xlog.error("🛑 Error reacting to function call: " + str(e))
            self._xlog.debug(full_stack())
            return False

    # The tools whose reaction acts on the machine. Their body only answers True: the action is here.
    POWER_TOOLS = ("shutdown_local_machine", "reboot_local_machine", "restart_application")
    # The name of the tool in SystemLanguage. It has to be the same one: this reaction never ran with another name.
    LANGUAGE_TOOL = "change_system_language"

    @staticmethod
    def _power_request_confirmed(function_call_pair: FunctionCallPair) -> bool:
        """ The tool answered True. Anything else (an error text from a device that did not run it) is not a request. """
        try:
            return function_call_pair.function_response.response.get("result") is True
        except Exception:
            return False

    def handle_error(self, function_call_pair: FunctionCallPair):
        self._xlog.debug("🚨  Showing an ERROR in the Foreground Display")

        self.interaction.add_new_status_line(
            "🚨 " + str(function_call_pair.function_response.response.get("result", "unknown")),
            self._get_canvas().COLOR_RED)

        self.interaction.set_idle_mode_off()
        self.interaction.wait_for_foreground_display_queue_to_empty()
        self.interaction.wait_for_busy_foreground_display_to_idle()

        self.interaction.show_arbitrary_text_on_foreground_while_speaking(
            icon="🚨",
            text=function_call_pair.function_response.response.get("result", "unknown"),
            font_size=self._get_canvas().FONT_SIZE_BIG)
        # No need to ask the chatbot how it feels about its own error.
        self.show_emotion("sad")

    def handle_client_callback(self, function_call_pair: FunctionCallPair, text: str = None):
        self._xlog.debug("↩️  Reacting to a function call with a client callback: " + str(function_call_pair.function_name))
        
        value = function_call_pair.function_response.response.get("result", None)
        # This is meant to be temporary. The idea is to parse the text and extract info from it,
        #   like the Markdown list that the Chatbot usualy answers, and show it.
        if value is None:
            self._xlog.warning("⚠️  The function call response does not have a 'result' field. Passing the chatbot response's 'text' field to the callback.")
            value = text
        args = function_call_pair.function_call.arguments
        self._xlog.debug("📺 Executing callback with value: " + str(value))
        self.interaction.set_idle_mode_off()
        self.interaction.wait_for_foreground_display_queue_to_empty()
        self.interaction.wait_for_busy_foreground_display_to_idle()

        # Here we call the callback from within the command, passing the context of `main._interaction` and the value
        # Whatever happens, it's done there inside.
        partial(
            self.client_callbacks[function_call_pair.function_name],
            self._xlog,
            self.interaction,
            value,
            args
        )()
    
    def _say_power_notice(self, kind: str) -> None:
        """
        Tells the user what is about to happen (`shutdown`, `reboot`, `restart` or `language`) before everything is closed: after that
        there is no screen and no voice, and the device would just go silent. It never prevents the action.
        The sentences are `language.power_notice.<kind>.<language>`; without one nothing is said.
        """
        try:
            sentence = self._xconfig.get(f"language.power_notice.{kind}.{self._xparams.get('language')}", None)
            if sentence:
                # The face that goes with what is spoken without the chatbot (as the greeting): the answer's own emotion
                #   is shown after the closing, when there is no screen any more.
                try:
                    self.show_animation(self.DEFAULT_ANIMATION)
                except Exception as e:
                    self._xlog.warning(f"🟠 Could not show the animation of the {kind} notice: {e}")
                self.interaction.say(sentence)
        except Exception as e:
            self._xlog.error(f"🛑 Could not say the notice of the {kind}: {e}")

    def _react_on_power_request(self) -> bool:
        """
        Does the power request that a tool left during this answer (see `PendingRequests`), the most drastic one if several.
        True if the application was closed because of it (there is nothing else to react to), False if there was none or it failed.
        """
        kind = PendingRequests.take_first(PendingRequests.POWER)
        if kind is None:
            return False
        handlers = {
            "shutdown_local_machine": self.handle_shutdown_request,
            "reboot_local_machine": self.handle_reboot_request,
            "restart_application": self.handle_restart_request,
        }
        self._xlog.info(f"⚡️ A tool left a pending request: [{kind}]. It is done whatever the last call of the answer is.")
        try:
            handlers[kind]()
        except Exception as e:
            self._xlog.error(f"🛑 Could not do the pending request [{kind}]: {e}")
        return bool(self._closed_by_a_reaction)

    def handle_shutdown_request(self):
        self._xlog.debug("💤 Preparing for shutdown...")

        try:
            self._say_power_notice("shutdown")
            self._closed_by_a_reaction = True
            self.close_nicely_callback(avoid_final_exit=True)

            self._log_debug("Calling system shutdown now...")
            call("sudo nohup shutdown -h now", shell=True)
        except Exception as e:
            self._xlog.error(f"Error during shutdown: {e}")
    
    def handle_reboot_request(self):
        self._xlog.debug("♻️  Preparing for reboot...")

        try:
            self._say_power_notice("reboot")
            self._closed_by_a_reaction = True
            self.close_nicely_callback(avoid_final_exit=True)

            self._log_debug("Calling system reboot now...")
            call("sudo nohup reboot", shell=True)
        except Exception as e:
            self._xlog.error(f"Error during reboot: {e}")
    
    def handle_restart_request(self):
        self._xlog.debug("🔄 Preparing for restart...")

        try:
            self._say_power_notice("restart")
            self._closed_by_a_reaction = True
            self.close_nicely_callback(avoid_final_exit=True)

            self._log_debug("Restarting the application now...")
            call("sudo nohup systemctl restart pitxu", shell=True)
        except Exception as e:
            self._xlog.error(f"Error during restart: {e}")
    
    def handle_language_change_request(self, function_call_pair: FunctionCallPair):
        self._xlog.debug("🌐 Preparing to change system language...")

        result = function_call_pair.function_response.response.get("result", False)
        intended_language = function_call_pair.function_call.arguments.get("new_language", "unknown")
        supported_languages = self._xconfig.get("app.supported_languages", [])

        if isinstance(result, bool) and result is False:
            # This means that the language change failed internally. Most likely because we could not understand
            # the requested language or it is not supported.
            result = self._xconfig.get(f"language.language_not_supported.{self._xparams.get('language')}") % intended_language

        elif isinstance(result, str) and result not in supported_languages:
            # This means that the result of the function returned anything but a supported language.
            # Most likely is an error string. Simply let it say it.
            self._xlog.debug("🚨 Showing the ERROR in the eInk")

            self.interaction.set_idle_mode_off()
            self.interaction.wait_for_foreground_display_queue_to_empty()
            self.interaction.wait_for_busy_foreground_display_to_idle()

            self.interaction.show_arbitrary_text_on_foreground_while_speaking(
                icon="🚨",
                text=result,
                font_size=self._get_canvas().FONT_SIZE_BIG)

        else:
            # We have here the new desired language code.
            if self._apply_language_change(result):
                return

        # If we reached this point, means that the language change failed for any reason.
        self._unmute_microphone_if_needed()

    def _apply_language_change(self, language: str) -> bool:
        """
        Saves the language, tells the user and restarts the application with it. True if the restart was asked for.
        It is called for the language that the tool left as a request (`LanguageChangeRequest`), whatever the other tools of the
        answer were, and for a language change that is the last call of the answer.
        """
        try:
            # The very first thing is to set the language in the app's state.
            self.state.set("language", language)
            self._xlog.debug(f"🌐 System language saved into app's state to [{language}].")

            # If we close the app now, the microphone is still muted, and gets conserved.
            self._unmute_microphone_if_needed()

            # Now we close the app and ask the service to start it again, with the language of the state.
            # A sys.exit() here does not end the process when this runs outside the main thread (it only ends that
            #   thread), so it is the same as the restart: systemd stops the process (SIGTERM) and starts it again.
            self._say_power_notice("language")
            self._closed_by_a_reaction = True
            self.close_nicely_callback(avoid_final_exit=True)
            self._xlog.info("🌐 Restarting the application to apply the new language")
            call("sudo nohup systemctl restart pitxu", shell=True)
            return True
        except Exception as e:
            self._xlog.error(f"🛑 Failed to change system language to '{language}': {e}")
            return False

    def handle_end_of_conversation_request(self, function_call_pair: FunctionCallPair):
        self._xlog.debug("🏁 Handling end of conversation request...")

        if function_call_pair.matches(SystemConversationFlow.END_OF_CONVERSATION_TOOL_NAME,
                                      SystemConversationFlow.END_OF_CONVERSATION_RESULT):
            # This means that the end of conversation request was successful.
            self._xlog.info("🏁 End of conversation request handled successfully.")

            try:
                # Just trigger the end of conversation callback if it exists, 
                #   so the app can decide what to do, like going to idle mode, or shutting down, or whatever.
                if self.end_of_conversation_callback is not None:
                    self.end_of_conversation_callback()
                else:
                    self._xlog.debug("⚠️  No end of conversation callback defined, just unmuting the microphone if needed.")
                    self._unmute_microphone_if_needed()
            except Exception as e:
                self._xlog.error(f"🛑 Failed to handle end of conversation request: {e}")

        # If we reached this point, means that the language change failed for any reason.
        self._unmute_microphone_if_needed()
    
    def handle_remember_conversation_request(self, function_call_pair: FunctionCallPair):
        self._xlog.debug("🧠 Handling remember conversation request...")

        result = function_call_pair.function_response.response.get("result", False)

        if isinstance(result, bool) and result is True:
            # The tool only registers the request: the app has the chatbot history, so it does the work.
            if self.remember_conversation_callback is not None:
                try:
                    self.remember_conversation_callback()
                except Exception as e:
                    self._xlog.error(f"🛑 Failed to handle the remember conversation request: {e}")
            else:
                self._xlog.warning("🟠 No remember conversation callback defined, the conversation will not be remembered now.")

    def handle_answer_with_code_block(self, chat_response: ChatbotResponse) -> ChatbotResponse:
        self._xlog.debug(f"⚡️ Reacting to the first of {len(chat_response.code)} code blocks in the response for language [{self._xparams.get('language')}]")

        self.interaction.show_code_block_on_foreground_while_speaking(
            code=chat_response.code[0],
            for_seconds=10.0)

        # Sometimes it answers with code but no text, so we make it more human:
        if chat_response.text.strip() == "":
            chat_response.text = self._xconfig.get("language.code.empty_answer_with_code." + self._xparams.get("language"))
        
        # In any case, we return the possibly modified chat response, so it can be spoken or shown as well.
        return chat_response
    
    def _get_canvas(self) -> Canvas:
        return self.interaction.get_canvas_from_foreground_display()
    
    def _unmute_microphone_if_needed(self):
        # This highly depends on the execution mode: 
        #   - public and local, Mic should be unmuted when starting, otherwise no trigger words will work.
        #   - client, Mic can be muted, as the PTT activates it anyways.
        if self._xconfig.get("app.execution_mode") in ["public", "local"]:
            self.interaction.unmute_microphone(input_stream=self.input_stream)
