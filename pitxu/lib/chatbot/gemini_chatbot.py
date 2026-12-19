from google import genai
from google.genai import types
from google.genai.errors import ServerError, ClientError, APIError
from google.genai.chats import AsyncChat

from pyxavi import Config, Dictionary, TerminalColor, full_stack, dd

from pitxu.lib.abstract.pyxavi import PyXavi
from pitxu.lib.chatbot.chatbot_session_manager import ChatbotSessionManager
from pitxu.lib.core.shared_memory_manager import SharedMemoryManager
from pitxu.lib.objects import FunctionCallPair, FunctionCall, FunctionResponse, ChatbotResponse
from pitxu.lib.utils.text import Text
from pitxu.lib.command.system.conversation_flow import SystemConversationFlow

from definitions import SHARED_CHATBOT_ANSWER_IS_ERROR

import anyio, math
import fastmcp
from collections import Counter
import logging
import asyncio

class GeminiChatbot(PyXavi):
    """
    Using the Gemini API to get answers. Require internet connection.

    https://ai.google.dev/gemini-api/docs/rate-limits
    
    """

    # Check the available models here:
    # curl "https://generativelanguage.googleapis.com/v1beta/models?key=API_KEY"

    # This is a list of available models to pick from
    # Basically, from better to worse by version
    # Be careful: Several sub-versions of same main version share quotas.
    #   This means that using gemini-2.5-flash-preview-09-2025 and
    #   gemini-2.5-flash will consume the same quota.
    # That's why it's commented here.
    # The list lives in the config now: `chatbot.models`, in order of preference. The first one is the main model, the
    #   next ones are the fallback when the quota of the current one is exhausted. These are only used when the config
    #   has no `chatbot.models` (an old config file), with `chatbot.model` as the main one.
    DEFAULT_MODELS = [
        # 'gemini-2.5-flash-preview-09-2025',
        # 'gemini-2.5-pro',
        'gemini-3.1-flash-lite',
        'gemini-2.5-flash',
        'gemini-2.5-flash-lite',
        "gemma-3-27b-it",
        # 'gemini-2.0-flash',
    ]
    DEFAULT_MODEL_MAIN = 'gemini-2.5-flash'

    # Filled from the config in `initialize()`.
    MODELS = DEFAULT_MODELS
    MODEL_MAIN = DEFAULT_MODEL_MAIN

    _used_models = []

    ERROR_QUOTA_EXCEEDED = 429

    _client = None
    _chat: AsyncChat = None

    _session_manager: ChatbotSessionManager = None
    _shared_memory: SharedMemoryManager = None

    _mcp_trivago_client: fastmcp.Client = None

    DEFAULT_CHATBOT_NAME = "Pitxu"

    VERBOSE_DEBUG: bool = False
    GENAI_LIB_LOG_LEVEL: int = logging.INFO
    HTTPCORE_LIB_LOG_LEVEL: int = logging.INFO

    def __init__(self, config: Config = None, params: Dictionary = None):
        super(GeminiChatbot, self).init_pyxavi(config=config, params=params)

        if not self._xparams.key_exists("api_key") or self._xparams.get("api_key", None) is None:
            raise RuntimeError("API Key is mandatory")
        
        if not self._xparams.key_exists("language"):
            raise RuntimeError("Language is mandatory")

        self.initialize()

    def initialize(self):
        if (self._xconfig.get("chatbot.mock", True)):
            self._xlog.warning("Chatbot is mocked, Not initialising it.")
            return False
        # The Status shortcuts are passed from main so that the tools can add status lines.
        self._session_manager = ChatbotSessionManager(config=self._xconfig, params=self._xparams)
        self._shared_memory = SharedMemoryManager(config=self._xconfig, params=self._xparams)
        self._shared_memory.initialize_existing_shared_memory_flags()

        # Set the log levels for the Gemini API client and httpcore libraries based on the configuration
        self.GENAI_LIB_LOG_LEVEL = self._xconfig.get("libs_logger.gemini_chatbot.loglevel", self.GENAI_LIB_LOG_LEVEL)
        self.HTTPCORE_LIB_LOG_LEVEL = self._xconfig.get("libs_logger.httpcore.loglevel", self.HTTPCORE_LIB_LOG_LEVEL)

        # The models to use, in order: the first one is the main model (the one initially preferred, and the one we want
        #   to use the most), and the following ones are where to move when the quota of the current one is exhausted.
        self.MODELS = self._load_models()
        self.MODEL_MAIN = self.MODELS[0]
        self._xlog.info("🧠 Models, in order of preference: " + ", ".join(self.MODELS))

    def _load_models(self) -> list[str]:
        """
        The models to use, in order of preference, from `chatbot.models`. Names that repeat are used once.

        Without `chatbot.models` (an old config file) it is the built-in list, with `chatbot.model` (if there is one) as the first.
        """
        configured = self._xconfig.get("chatbot.models", None)
        if isinstance(configured, str):
            configured = [configured]
        if configured:
            models = [str(model).strip() for model in configured if model is not None and str(model).strip() != ""]
        else:
            main = self._xconfig.get("chatbot.model", self.DEFAULT_MODEL_MAIN)
            models = [main] + [model for model in self.DEFAULT_MODELS if model != main]
        models = list(dict.fromkeys(models))
        if not models:
            raise RuntimeError("`chatbot.models` is empty: at least one model is needed")
        return models

    def close(self):
        self._xlog.info("Closing GeminiChatbot")

        if (self._xconfig.get("chatbot.mock", True)):
            self._xlog.warning("Chatbot is mocked, Not closing it.")
            return

        if self._session_manager is not None:
            self._session_manager.close()

        self._xlog.info("GeminiChatbot closed")

    def get_session_manager(self):
        return self._session_manager
    
    def get_chat_history(self, curated: bool = False) -> list[types.Content]:
        return self._chat.get_history(curated=curated)
    
    def add_notice_to_history(self, notice: str, spoken: str) -> bool:
        """
        Adds to the history of the session something that the application said on its own (a reminder announced),
        so the chatbot knows it when the user asks about it later: the notice as the user turn, and what was said as
        the model turn. It is valid history: it is sent to the model in the next requests.

        Only when the chatbot is not working: it does not take turns with a request that is going on.

        Args:
            notice (str): What happened, as the user turn.
            spoken (str): What the application said, as the model turn.

        Returns:
            bool: True if it was added.
        """
        if self._xconfig.get("chatbot.mock", True) or getattr(self, "_chat", None) is None:
            return False
        try:
            self._chat.record_history(
                user_input=types.Content(role="user", parts=[types.Part(text=notice)]),
                # A list: the library extends the history with whatever it gets here.
                model_output=[types.Content(role="model", parts=[types.Part(text=spoken)])],
                automatic_function_calling_history=[],
                is_valid=True
            )
            return True
        except Exception as e:
            self._xlog.error(f"🛑 Could not add the notice to the chatbot history: {e}")
            return False

    def reset_session(self):
        self._xlog.info("Resetting GeminiChatbot session for the next conversation.")
        # asyncio.run_coroutine_threadsafe(self.initialize_async(tools=self.get_session_manager().tools), asyncio.get_event_loop()).result()
        self._initialize_chat(tools=self.get_session_manager().tools)
    
    def get_chat_history_as_list_of_dicts(self, curated: bool = False) -> list[dict]:
        history = self.get_chat_history(curated=curated)
        history_as_dicts = []
        for item in history:
            parts = item.parts if item.parts is not None else []
            text = "\n".join([part.text for part in parts if part.text is not None])
            # The emotion tag is for the display only: whoever reads the history (like the memory summary) does not need it.
            text, _ = Text.extract_emotion_tag(text)
            functions = {
                "calls": [{ "name": part.function_call.name, "args": part.function_call.args } for part in parts if part.function_call is not None],
                "responses": [{ "name": part.function_response.name, "response": part.function_response.response } for part in parts if part.function_response is not None]
            }
            item_dict = {
                "role": item.role,
                "text": text,
                "functions": functions
            }
            history_as_dicts.append(item_dict)
        return history_as_dicts

    def pick_new_model(self) -> str:
        """
        Picks a new model that hasn't been used yet.
        If all models have been used, resets the used models list and picks again.

        Returns:
            The new model name.
        """
        # Just the ones we CAN pick
        # https://stackoverflow.com/a/55015281/1973860
        available_models = [ v for c in [Counter(self._used_models)] for v in self.MODELS if not c[v] or c.subtract([v]) ]
        # None? Reset. Warning, this can lead to an infinite loop where Pitxu
        # goes through all of them, Google answers 429 in all of them,
        # the list resets and we start again.
        if not available_models:
            self._used_models = []
            available_models = self.MODELS

        # Always preference for the MAIN one
        if self.MODEL_MAIN in available_models:
            new_model = self.MODEL_MAIN
        else:
            new_model = available_models[0]
        
        self._used_models.append(new_model)
        return new_model
    
    def discard_current_model(self):
        """
        Discards the current model from the used models list.
        """
        self._used_models.append(self.MODEL)
    
    def _initialize_internal_loggers(self):
        self._log_debug("Setting Gemini API client log level to: " + str(self.GENAI_LIB_LOG_LEVEL))
        logging.getLogger("google_genai").setLevel(self.GENAI_LIB_LOG_LEVEL)
        self._log_debug("Setting Httpcore client log level to: " + str(self.HTTPCORE_LIB_LOG_LEVEL))
        logging.getLogger("httpcore").setLevel(self.HTTPCORE_LIB_LOG_LEVEL)

    async def initialize_async(self, tools: list, force_model: str = None):
        self._xlog.info("🧠 Initializing GeminiChatbot with forcing the model " + (str(force_model) if force_model is not None else "None"))
        self._client = genai.Client(api_key=self._xparams.get("api_key"))

        self._initialize_internal_loggers()
        
        if force_model is not None and force_model not in self._used_models:
            self.MODEL = force_model
        else:
            self.MODEL = self.pick_new_model()
        self._xlog.info("🧠 Using model: " + str(self.MODEL))
        self._initialize_chat(tools=tools)
    
    def _emotion_instruction(self) -> str:
        """
        The part of the system instruction that asks the chatbot to start its answers with an emotion tag, like `[emotion: sad]`.
        It lists the emotions of `animations.emotions` (plus `none`). It is empty, so nothing is asked, if there are no emotions configured.
        The labels are in English for every language, so it is a single text (chatbot.emotion_instruction) that is not translated.
        """
        emotions = self._xconfig.get("animations.emotions", None)
        template = self._xconfig.get("chatbot.emotion_instruction", None)
        if not emotions or not template:
            return ""

        labels = [f"- {label}: {description}" for label, description in emotions.items()]
        labels.append("- none: a neutral or just informative answer")
        return str(template) % "\n".join(labels)

    def _memory_autonomy_instruction(self) -> str:
        """
        The part of the system instruction that makes the chatbot read and write the memory by its own initiative
        (`chatbot.memory_autonomy_instruction`), if `chatbot.memory_autonomy` is True. Empty otherwise.
        """
        if not self._xconfig.get("chatbot.memory_autonomy", True):
            return ""
        instruction = self._xconfig.get("chatbot.memory_autonomy_instruction", None)
        return str(instruction) if instruction else ""

    def _lists_instruction(self) -> str:
        """
        The part of the system instruction that tells how to use the lists tools (`chatbot.lists_instruction`).
        Empty if there is none in the config.
        """
        instruction = self._xconfig.get("chatbot.lists_instruction", None)
        return str(instruction) if instruction else ""

    def _initialize_chat(self, tools: list):
        emotion_instruction = self._emotion_instruction()
        memory_autonomy_instruction = self._memory_autonomy_instruction()
        lists_instruction = self._lists_instruction()
        self._xlog.info("🧠 Memory autonomy instruction: " + ("added to the system instruction" if memory_autonomy_instruction else "NOT added"))
        self._xlog.info("📝 Lists instruction: " + ("added to the system instruction" if lists_instruction else "NOT added"))
        self._xlog.info("🎭 Emotion tag instruction: " + (f"added to the system instruction ({len(emotion_instruction)} characters)" if emotion_instruction else "NOT added (needs animations.emotions and chatbot.emotion_instruction in the config)"))
        self._chat = self._client.aio.chats.create(
            model=self.MODEL,
            config=types.GenerateContentConfig(
                system_instruction=(
                    self._xconfig.get("chatbot.system_instruction." + self._xparams.get("language")) % self._xconfig.get("chatbot.name", self.DEFAULT_CHATBOT_NAME)
                ) + emotion_instruction + memory_autonomy_instruction + lists_instruction,
                tools=tools,
                # Not sending the temperature (it was 0.1): Gemini 3.5 and later models reject the sampling parameters (temperature, top_p, top_k),
                #   and the Gemini 3 family works best with its default. Nothing here needs to be deterministic. Uncomment it only for an older model.
                # temperature=0.1,
                # The following is a hack to avoid receiving a "Event loop is closed" error from the Gemini API client
                #   or from the Asyncio library, when sending a chatbot message from the Flask server,
                #   only in the second request (the first goes through).
                # One explanation would be in how Flask manages asyncio calls (own thread that gets closed after request):
                #   https://flask.palletsprojects.com/en/stable/async-await/
                # The hack comes from here:
                #   https://stackoverflow.com/questions/78117476/event-loop-is-closed-in-flask-langchain-asyncio-app
                http_options=types.HttpOptions(headers={"Connection": "close"})
            )
        )
        self._xlog.info("🧠 GeminiChatbot initialized successfully with the model: " + self._chat._model)
    
    @staticmethod
    def _unknown_tool_name(error: Exception) -> str | None:
        """
        The name of the tool that the model asked for if that is what the error is: the automatic function calling of the SDK
        looks it up in its map of tools and raises a KeyError with the name when it is not there (the model invented it).
        None for any other error. It is told by where the KeyError was raised, so a KeyError of our own code is not mistaken for it.
        """
        if not isinstance(error, KeyError):
            return None
        frame = error.__traceback__
        while frame is not None:
            if frame.tb_frame.f_code.co_filename.replace("\\", "/").endswith("genai/_extra_utils.py"):
                return str(error.args[0]) if error.args else "?"
            frame = frame.tb_next
        return None

    def _known_tool_names(self) -> list[str]:
        """ The names of the tools of the session, best effort, only to tell in the log what the model could have called. """
        try:
            return sorted(getattr(tool, "__name__", None) or str(tool) for tool in self.get_session_manager().tools)
        except Exception:
            return []

    async def ask_async(self, question: str) -> ChatbotResponse:

            self._xlog.info("❓ Question in Chatbot: \n\n>> " + TerminalColor.RED_BRIGHT + question + TerminalColor.END + "\n")

            if (self._xconfig.get("chatbot.mock", True)):
                return ChatbotResponse(text="Chatbot is Mocked. Check the config.\nQuestion: " + question)
            else:
                retries = 0
                max_retries = 3
                delay_between_retries = 3  # seconds
                outcome: ChatbotResponse = None
                while retries < max_retries:
                    try:
                        if retries > 0:
                            self._xlog.debug("Waiting " + str(delay_between_retries * retries) + " seconds (" + str(retries) + "/" + str(max_retries) + ") before retrying...")
                            await asyncio.sleep(delay_between_retries * retries)

                        response = await self._chat.send_message(question)
                        # The raw text, before the emotion tag is taken out of it (to see what the model really said).
                        self._log_debug(f"🎭 Raw answer from the model: {response.text!r}")
                        # Tools that are the whole answer: leaving the text empty after them is not an error.
                        outcome = ChatbotResponse.from_response(
                            response,
                            empty_text_ok_for={
                                SystemConversationFlow.END_OF_CONVERSATION_TOOL_NAME: SystemConversationFlow.END_OF_CONVERSATION_RESULT
                            }
                        )
                        if outcome.error is not None:
                            # Turns out that in most cases the answer is None. The tokens are exhausted, so Gemini refuses to answer?
                            # It's largely discussed: https://discuss.ai.google.dev/t/gemini-2-5-pro-with-empty-response-text/81175/71
                            # This may happen due to having too many tools, or too big context.
                            # This started to happen after adding Trivago MCP tool, I guess it consumes a large amount of tokens.
                            # Also the context may be too big if the previous conversation is large.
                            self._xlog.error("🛑 The server answered with an error. The finish reason is: " + outcome.error + 
                                             " and had " + (str(outcome.metadata.total_token_count) + " total tokens" if outcome.metadata and outcome.metadata.total_token_count is not None else ""))
                            dd(response, max_depth=6)
                            if outcome.error == "STOP":
                                if retries < max_retries - 1:
                                    self._xlog.debug("🛠️ Retrying due to STOP finish reason...")
                                    # According to the linked discussion above, we want to use the retry approach.
                                    retries += 1
                                    continue
                                else:
                                    self._xlog.debug("🛠️ Maximum retries reached for STOP finish reason.")
                                    # Fall back to the previous behaviour of answering with an error message.

                            outcome.set_text(self._xconfig.get("language.empty_answer." + self._xparams.get("language")))
                            self._shared_memory.write_shared_memory_flag(SHARED_CHATBOT_ANSWER_IS_ERROR, True)
                            # Make him remember that he couldn't answer
                            self._chat.record_history(
                                user_input=types.Content(role="user", parts = [types.Part(text=question)]),
                                model_output=[types.Content(role="model", parts = [types.Part(text=outcome.text)])],
                                automatic_function_calling_history=[],
                                is_valid=False
                            )
                        else:
                            self._shared_memory.write_shared_memory_flag(SHARED_CHATBOT_ANSWER_IS_ERROR, False)

                        self._xlog.info("🗣️  Answer: \n\n>> " + TerminalColor.ORANGE_BRIGHT + str(outcome.text) + TerminalColor.END + "\n")
                        if outcome.code is not None:
                            self._xlog.info("🗣️ Has Code: \n\n" + TerminalColor.ORANGE_BRIGHT + str(outcome.code) + TerminalColor.END + "\n")
                        self._log_debug("💰 Tokens: " + str(outcome.metadata.total_token_count) if outcome.metadata and outcome.metadata.total_token_count is not None else "?")
                        # We interrupt any retry loop returning directly here
                        return outcome
                    except APIError as e:
                        # Rework this: The APIError is the parent class of ClientError and ServerError
                        # For Quota Exceeded we actually receive a ClientError
                        # It is captured here because it is the parent class
                        self._xlog.error("🛑 API error when asking question to Gemini (" + str(retries) + "/" + str(max_retries) + "): " + str(e.code) + " " + str(e.message)) 
                        message = e.message.split(',')[0] if ',' in e.message else e.message
                        message_short = message
                        retries += 1
                        if e.code == self.ERROR_QUOTA_EXCEEDED:
                            if e.details and "error" in e.details and "details" in e.details["error"] and len(e.details["error"]["details"]) == 3:
                                details = e.details["error"]
                                # There is a "details" inside. It's a list.
                                # - position 0 has help
                                # - position 1 has quota info
                                # - position 2 has retryDelay
                                seconds = str(math.ceil(float(str(details["details"][2]["retryDelay"]).replace("s", "")))) if "retryDelay" in details["details"][2] else None
                                violations = ""
                                if 'violations' in details["details"][1] and len(details["details"][1]['violations']) > 0:
                                    # Violations is also a list of 1 element
                                    quota_metric = str(details["details"][1]['violations'][0]['quotaMetric']).split('_')[-1] if 'quotaMetric' in details["details"][1]['violations'][0] else "metric?"
                                    quota_value = str(details["details"][1]['violations'][0]['quotaValue']) if 'quotaValue' in details["details"][1]['violations'][0] else "value?"
                                    violations = f"\n{quota_metric}: {quota_value}"
                                status = str(details['status']) if 'status' in details else ""
                                message_short = f"{status}{violations}\nRetry after {seconds if seconds is not None else 'some'} seconds."
                                outcome = ChatbotResponse(text=self._xconfig.get("language.quota_exceeded_error." + self._xparams.get("language")) % (seconds if seconds is not None else "some"))
                                # Having details makes us able to draw an error into the eInk.
                                outcome.function_call_history.add_pair(
                                    FunctionCallPair(
                                        function_call=FunctionCall(
                                            name="error",
                                            arguments={"code": e.code, "message": message}),
                                        function_response=FunctionResponse(
                                            name="error",
                                            response={"result": message_short})))
                                # And now, as we have exhausted the quota, let's move to the next model of the list, if there is another one.
                                # Whatever model runs out moves on, not only the main one: a fallback that also runs out goes to the next.
                                # After the last one it starts again from the main one (see pick_new_model()).
                                if len(self.MODELS) > 1:
                                    self._xlog.info("🧠 Switching to another model.")
                                    self.discard_current_model()
                                    await self.initialize_async(tools=self.get_session_manager().tools)
                            else:
                                outcome = ChatbotResponse(text=self._xconfig.get("language.api_error." + self._xparams.get("language")) + " " + str(message))
                            # In case of a quota exceeded, we don't need to retry now.
                            # We answer and let the user decide when to retry.
                            retries = max_retries
                        else:
                            outcome = ChatbotResponse(text=self._xconfig.get("language.api_error." + self._xparams.get("language")) + " " + str(message))
                        self._shared_memory.write_shared_memory_flag(SHARED_CHATBOT_ANSWER_IS_ERROR, True)
                        # Make him remember that he couldn't answer, even it was our fault (quota?)
                        self._chat.record_history(
                            user_input=types.Content(role="user", parts = [types.Part(
                                text=question,
                                function_call=types.FunctionCall(
                                    name="error",
                                    args={"code": e.code, "message": message}))]),
                            model_output=[types.Content(role="model", parts = [types.Part(
                                text=outcome.text,
                                function_response=types.FunctionResponse(
                                    name="error",
                                    response={"result": message_short}))])],
                            automatic_function_calling_history=[],
                            is_valid=False
                        )
                    except ServerError as e:
                        self._xlog.error("🛑 Server error when asking question to Gemini (" + str(retries) + "/" + str(max_retries) + "): " + str(e.code) + " " + str(e.message))
                        outcome = ChatbotResponse(text=self._xconfig.get("language.server_error." + self._xparams.get("language")) + " " + str(e.message))
                        self._shared_memory.write_shared_memory_flag(SHARED_CHATBOT_ANSWER_IS_ERROR, True)
                        # Make him remember that he couldn't answer
                        self._chat.record_history(
                            user_input=types.Content(role="user", parts = [types.Part(text=question)]),
                            model_output=[types.Content(role="model", parts = [types.Part(text=outcome.text)])],
                            automatic_function_calling_history=[],
                            is_valid=False
                        )
                        retries += 1
                    except ClientError as e:
                        self._xlog.error("🛑 Client error when asking question to Gemini (" + str(retries) + "/" + str(max_retries) + "): " + str(e.code) + " " + str(e.message))
                        outcome = ChatbotResponse(text=self._xconfig.get("language.client_error." + self._xparams.get("language")) + " " + str(e.message))
                        self._shared_memory.write_shared_memory_flag(SHARED_CHATBOT_ANSWER_IS_ERROR, True)
                        # This is an error from our side, so no need to make him remember it
                        retries += 1
                    except anyio.ClosedResourceError as e:
                        self._xlog.error("🛑 ClosedResourceError when asking question to Gemini (" + str(retries) + "/" + str(max_retries) + "): The connection to the MCP server was closed")
                        outcome = ChatbotResponse(text=self._xconfig.get("language.connection_closed_error." + self._xparams.get("language")))
                        self._shared_memory.write_shared_memory_flag(SHARED_CHATBOT_ANSWER_IS_ERROR, True)
                        # Make him remember that he couldn't answer
                        self._chat.record_history(
                            user_input=types.Content(role="user", parts = [types.Part(text=question)]),
                            model_output=[types.Content(role="model", parts = [types.Part(text=outcome.text)])],
                            automatic_function_calling_history=[],
                            is_valid=False
                        )
                        retries += 1
                    except Exception as e:
                        unknown_tool = self._unknown_tool_name(e)
                        if unknown_tool is not None:
                            # The model asked for a tool that does not exist. Asking again costs the tokens of the whole request
                            #   and the model usually makes the same call, so it is answered right away, like an answer that is not usable.
                            self._xlog.error(f"🛑 The model asked for a tool that does not exist [{unknown_tool}], not retrying. Known tools: {self._known_tool_names()}")
                            outcome = ChatbotResponse(text=self._xconfig.get("language.empty_answer." + self._xparams.get("language")))
                        else:
                            self._xlog.error("🛑 Unexpected exception when asking question to Gemini (" + str(retries) + "/" + str(max_retries) + "): " + str(e))
                            print(full_stack())
                            outcome = ChatbotResponse(text=self._xconfig.get("language.general_error." + self._xparams.get("language")) + " " + str(e))
                        self._shared_memory.write_shared_memory_flag(SHARED_CHATBOT_ANSWER_IS_ERROR, True)
                        # Make him remember that he couldn't answer
                        self._chat.record_history(
                            user_input=types.Content(role="user", parts = [types.Part(text=question)]),
                            model_output=[types.Content(role="model", parts = [types.Part(text=outcome.text)])],
                            automatic_function_calling_history=[],
                            is_valid=False
                        )
                        retries = max_retries if unknown_tool is not None else retries + 1
                return outcome