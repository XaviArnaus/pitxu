from pyxavi import Config, Dictionary, full_stack
from pitxu.lib.abstract.pyxavi import PyXavi
from pitxu.lib.abstract.command import Command
from pitxu.lib.interaction.interaction import Interaction
from pitxu.lib.interaction.shortcuts.status import Status
from pitxu.lib.utils.text import Code

import logging

class GoogleSearch(PyXavi, Command):

    model_name: str = None
    status_shortcuts: Status = None

    # The instruction of the search call, when `chatbot.search_instruction.<language>` is not in the config.
    DEFAULT_INSTRUCTIONS = {
        "ca": "Usa Google Search per obtenir la resposta. Sigues curt i precís.",
        "es": "Usa Google Search para obtener la respuesta. Sé breve y preciso.",
        "en": "Use Google Search to obtain the answer. Be brief and precise.",
        "de": "Verwenden Sie Google Search, um die Antwort zu erhalten. Seien Sie kurz und präzise.",
    }

    def __init__(self, config: Config = None, params: Dictionary = None):
        super().init_pyxavi(config=config, params=params)

        self.model_name = self._xconfig.get("chatbot.secondary_model")

        if self._xparams.key_exists("status_shortcuts"):
            self.status_shortcuts = self._xparams.get("status_shortcuts")
        else:
            raise ValueError("Missing 'status_shortcuts' parameter in GoogleSearch initialization.")

    def _get_instruction(self) -> str:
        """
        The system instruction of the search call, for the current language: the one in `chatbot.search_instruction`
        or, if the config has none for it, the default one. What the call answers is shown on the screen as it is.
        """
        language = self._xparams.get("language")
        configured = self._xconfig.get("chatbot.search_instruction." + str(language), None)
        return str(configured).strip() if configured else self.DEFAULT_INSTRUCTIONS[language]

    def get_google_search_response_to_a_prompt(self, prompt: str) -> str:
        '''
        Get a response from Google Search related to the given prompt.

        Args:
            prompt (str): The prompt to send to Google Search.

        Returns:
            str: The Gemini response from Google Search as a string.
        '''
        # Imported here, not at the top: the Gemini SDK is heavy and only needed when the tool is actually used.
        from google import genai
        from google.genai import types

        # Apparently the prompt always comes in English, so no need to translate it.
        # Still, looking at the logs, it's not always the case.
        self._xlog.debug(f"Getting Google Search response for prompt: [{prompt}] using model [{self.model_name}] and language [{self._xparams.get('language')}]")
        self.status_shortcuts.add_new_status_line(f"🔧 Google Search: prompt: [{prompt}] using [{self.model_name}]")

        # The issue was that Pitxu RPi still had the language set to 'en-us' instead of 'en'
        # if self._xparams.get('language') == 'en-us':
        #     self._xlog.warning("Language set to 'en-us', which is not expected. Defaulting to 'en'.")
        #     self._xparams.set('language', 'en')

        tools = [
            # Grounding so it can use Google Search
            types.Tool(google_search=types.GoogleSearch())
        ]
        client = genai.Client(api_key=self._xparams.get("api_key"))
        response = client.models.generate_content(
            model=self.model_name,
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=self._get_instruction(),
                tools=tools
            )
        )

        self._xlog.debug(f"Google Search response: {response.text}")
        if len(response.candidates) > 1:
            self._xlog.debug("Discarded other candidates to the answer:" + "\n\n>".join(response.candidates))
        return response.text
    
    def callback_google_search_response_to_a_prompt(self, log: logging, interaction: Interaction, value: any, args: dict = None) -> None:
        """
        Callback for `get_google_search_response_to_a_prompt` that gets called AFTER chatbot from `main`.

        Args:
            main_instance: The `main` application instance.
            value: The value returned from the Chatbot AFTER it ran `get_google_search_response_to_a_prompt`.

        """
        # search_term = args.get("prompt", "unknown") if args else "unknown"
        # log.info(f"The term searched in Google from the callback is: {search_term}")

        text = value if isinstance(value, str) else str(value)

        # Does the text contain a code block?
        # We may even have several code blocks.
        code_blocks = []
        while Code.text_includes_code(text):
            codes = Code.extract_code_from_text(text)
            if codes:
                for code in codes:
                    code = Code.remove_comment_lines_from_code(code)
                    code_blocks.append(code)
            text = Code.remove_all_code_blocks_from_text(text)
        
        try:
            if len(code_blocks) > 0:
                # don't go crazy. Log how many do you have, if more than 1, and simply show the first.
                log.info(f"Google Search response includes {len(code_blocks)} code blocks. Showing only the first one.")
                self.status_shortcuts.add_new_status_line(f"🔧 Google Search: result includes {len(code_blocks)} code blocks.")
                interaction.show_code_block_on_foreground_while_speaking(code=code_blocks[0])
            else:
                # text = text[:50] + ("..." if len(text) > 100 else "")
                log.debug(f"🔎 Showing Google Search result: [{text}]")
                self.status_shortcuts.add_new_status_line(f"🔧 Google Search: result includes no code blocks.")
                interaction.show_text_block_on_foreground_while_speaking(text=text)
        except Exception as e:
            log.error(f"🛑 Error showing Google searched term on Foreground: {e}")
            log.error(full_stack())

    def get_tool_definition(self) -> list[callable]:
        """
        Returns the methods of the class that will be used as tools by the chatbot.

        It is used by ChatbotSessionManager to register the tools and link functions with callbacks.
        """
        return [self.get_google_search_response_to_a_prompt]

    def get_callback_by_given_function_name(self, function_name: str) -> callable:
        """
        Gets the callback function for a given function name.

        It expects the function_name because a class may provide multiple functions as tools.

        Args:
            function_name: The name of the function to get the callback for.
        """
        if function_name == "get_google_search_response_to_a_prompt":
            return self.callback_google_search_response_to_a_prompt
        return self.default_empty_callback