from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from pitxu.lib.objects.function_call import FunctionCallHistory, FunctionCallPair

# Only for the type hints: the library is heavy and the Client does not need it.
if TYPE_CHECKING:
    from google.genai.chats import GenerateContentResponse
    from google.genai.types import FinishReason, GenerateContentResponseUsageMetadata

from pitxu.lib.objects.communication import ChatbotAnswer
from pitxu.lib.utils.text import Code, Text


class ChatbotResponse:

    text: str = ""
    function_call_history: FunctionCallHistory = FunctionCallHistory()
    error: FinishReason = None
    metadata: GenerateContentResponseUsageMetadata = None
    code: list[str] = None
    # How the answer feels (a label from `animations.emotions`), as told by the chatbot in its answer. None if it did not say.
    emotion: str = None

    def __init__(self,
                 text: str = "",
                 function_call_history: FunctionCallHistory = None,
                 error: FinishReason = None,
                 metadata: GenerateContentResponseUsageMetadata = None,
                 emotion: str = None):
        self.text = text
        self.function_call_history = function_call_history if function_call_history is not None else FunctionCallHistory()
        self.error = error
        self.metadata = metadata
        self.emotion = emotion

        self.post_process_text()

    def set_text(self, text: str):
        self.text = text

    def set_function_call_history(self, function_call_history: FunctionCallHistory):
        self.function_call_history = function_call_history
    
    def set_error(self, error: FinishReason):
        self.error = error
    
    def has_code(self) -> bool:
        return self.code is not None and len(self.code) > 0
    
    def add_pair_to_function_call_history(self, pair: FunctionCallPair):
        self.function_call_history.add_pair(pair)
    
    @staticmethod
    def from_response(response: GenerateContentResponse, empty_text_ok_for: dict = None) -> ChatbotResponse: 
        """
        Creates a ChatbotResponse object from the response of the model.

        Args:
            response (GenerateContentResponse): The response of the model.
            empty_text_ok_for (dict, optional): {tool name: expected result}. An empty text is not an error
                if the last tool used is one of these and it answered that result (see parse_error).
        """
        function_call_history = FunctionCallHistory.from_response(response)
        return ChatbotResponse(
            # No text is a valid answer after some tools, and it must not break the post-processing.
            text=response.text if response.text is not None else "",
            function_call_history=function_call_history,
            error=ChatbotResponse.parse_error(response, function_call_history, empty_text_ok_for),
            metadata=ChatbotResponse.parse_metadata(response)
        )
    
    @staticmethod
    def from_dict(data: dict) -> ChatbotResponse:
        """
        Creates a ChatbotResponse object from a dictionary.
        """
        text = data.get("text", "")
        function_call_history_data = data.get("function_call_history", None)
        error = data.get("error", None)

        function_call_history = FunctionCallHistory.from_dict(function_call_history_data) if function_call_history_data is not None else FunctionCallHistory()

        return ChatbotResponse(
            text=text,
            function_call_history=function_call_history,
            error=error,
            emotion=data.get("emotion", None)
        )

    @staticmethod
    def parse_error(response: GenerateContentResponse,
                    function_call_history: FunctionCallHistory = None,
                    empty_text_ok_for: dict = None) -> FinishReason:
        """
        Parses the given response to determine if there was an error.
        It all starts by checking if there is a text in the answer.

        Args:
            response (GenerateContentResponse): The response to parse.
            function_call_history (FunctionCallHistory, optional): The tools used to build this response.
            empty_text_ok_for (dict, optional): {tool name: expected result}. If there is no text but the last
                tool used is one of these and it answered that result, it is not an error: the tool was the answer.
        Returns:
            FinishReason: The finish reason indicating an error, or None if no error.
        
        FINISH_REASON_UNSPECIFIED: The finish reason is unspecified.
        STOP: Token generation reached a natural stopping point or a configured stop sequence.
        MAX_TOKENS: Token generation reached the configured maximum output tokens.
        SAFETY: Token generation stopped because the content potentially contains safety violations. NOTE: When streaming, [content][] is empty if content filters blocks the output.
        RECITATION: The token generation stopped because of potential recitation.
        LANGUAGE: The token generation stopped because of using an unsupported language.
        OTHER: All other reasons that stopped the token generation.
        BLOCKLIST: Token generation stopped because the content contains forbidden terms.
        PROHIBITED_CONTENT: Token generation stopped for potentially containing prohibited content.
        SPII: Token generation stopped because the content potentially contains Sensitive Personally Identifiable Information (SPII).
        MALFORMED_FUNCTION_CALL: The function call generated by the model is invalid.
        IMAGE_SAFETY: Token generation stopped because generated images have safety violations.
        UNEXPECTED_TOOL_CALL: The tool call generated by the model is invalid.
        IMAGE_PROHIBITED_CONTENT: Image generation stopped because the generated images have prohibited content.
        NO_IMAGE: The model was expected to generate an image, but none was generated.
        """

        try:
            # First, check if there is any text at all
            if response.text and len(response.text.strip()) > 0:
                # An answer that is only a `[content: ...]` tag is a mistake of the model: there is nothing to say in it.
                # It is the same as no answer at all (the retries and then the "I can't answer" message).
                if Text.is_wrapped_answer(response.text):
                    logging.getLogger(__name__).warning(f"The answer is only a tag, it is discarded: {response.text!r}")
                    return "STOP"
                return None

            # No text. It is fine if the last tool is one that is allowed to leave the answer empty.
            if function_call_history is not None and empty_text_ok_for:
                last_pair = function_call_history.get_last()
                if last_pair is not None and any(
                    last_pair.matches(name, result) for name, result in empty_text_ok_for.items()
                ):
                    return None

            # Assume the first candidate is representative
            # Then, take the finish_reason. If not None then it's an error.
            finish_reason: FinishReason = None
            if response.candidates and len(response.candidates) > 0:
                finish_reason = response.candidates[0].finish_reason

            if finish_reason is not None:
                return finish_reason

        except Exception as e:
            return "Failed to parse the response searching for errors due to: " + str(e)
    
    @staticmethod
    def parse_metadata(response: GenerateContentResponse) -> GenerateContentResponseUsageMetadata:
        """
        Parses the given response to extract metadata.
        Args:
            response (GenerateContentResponse): The response to parse.
        Returns:
            dict: A dictionary containing metadata key-value pairs.
        """

        try:
            return response.usage_metadata
        except Exception as e:
            return None
    
    def post_process_text(self):
        """
        Post-processes the text of the response to prepare it for use.
        """

        # The emotion tag is taken out first, so neither the screen nor the speech ever get it.
        self.text, tag_emotion = Text.extract_emotion_tag(self.text)
        if tag_emotion is not None:
            self.emotion = tag_emotion

        # Any other tag at the start (the model imitating the tags that it reads) is not for the user either.
        without_stray_tags = Text.strip_stray_tags(self.text)
        if without_stray_tags != self.text:
            logging.getLogger(__name__).warning(f"A tag at the start of the answer is removed: {self.text!r}")
            self.text = without_stray_tags

        if Code.text_includes_code(self.text):
            # Initialize the code list
            self.code = []
            # First remove the code language identifier if it exists
            self.text = Code.remove_code_language_identifier(self.text)
            # Get the code blocks from the text
            for code_block in Code.extract_code_from_text(self.text):
                self.code.append(Code.remove_comment_lines_from_code(code_block))
            # Remove the code blocks from the text
            self.text = Code.remove_all_code_blocks_from_text(self.text)
        
    
    def to_chatbot_answer(self, question: str = None) -> ChatbotAnswer:
        answer = ChatbotAnswer()
        answer.question = question
        answer.answer = self.text
        answer.was_function_used = len(self.function_call_history.get_names()) > 0
        if answer.was_function_used:
            last_pair = self.function_call_history.get_last()
            answer.last_function_name = last_pair.function_name
            answer.last_function_arguments = last_pair.function_call.arguments
            answer.last_function_result = last_pair.function_response.response
        else:
            answer.last_function_name = None
            answer.last_function_arguments = None
            answer.last_function_result = None

        if self.error is not None:
            answer.is_error = True
            answer.error_message = str(self.error)
        else:
            answer.is_error = False
            answer.error_message = None

        return answer