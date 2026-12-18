from __future__ import annotations

from typing import TYPE_CHECKING

from pyxavi import dd, full_stack

# Only for the type hints: the library is heavy and the Client does not need it.
if TYPE_CHECKING:
    from google.genai.chats import GenerateContentResponse

class FunctionCallHistory:
    """
    Represents a history of function calls and their responses.
    """
    history: list[FunctionCallPair]

    DEBUG = False

    def __init__(self, history: list[FunctionCallPair] = None):
        if history is not None and isinstance(history, list):
            self.history = history
        else:
            self.reset_history()

    @staticmethod
    def from_response(response: GenerateContentResponse, full_parse = False) -> FunctionCallHistory:

        # The response is a block containing a dialog between the User and the Model.
        # Regarding function calls, think about as the receiver, not the sender:
        # - Entries with role "model" RECEIVE a function call with / without arguments
        # - Entries with role "user" RECEIVE the response of the function call with the result.
        # 
        # For simple function calls, we can just check the last entry with role "model".
        # For complex chains of function calls, we may need to parse the whole history,
        # at least backwards until the first function call of the chain.

        function_call_pairs: list[FunctionCallPair] = []
        if FunctionCallHistory.DEBUG:
            dd(response.automatic_function_calling_history)
        try:
            # The automatic function calling history is chronological.
            # By default we only parse the current turn. Just in case, we let a parameter to do a full parse if needed.
            if full_parse:
                function_call_pairs = FunctionCallHistory()._parse_full_history(response)
            else:
                # All the calls of THIS turn: from the last message of the user to the end. The history that the SDK gives also has the
                #   previous turns of the conversation, that must not be reacted to again.
                function_call_pairs = FunctionCallHistory._parse_current_turn(response)

            return FunctionCallHistory(history=function_call_pairs)

        except Exception as e:
            # In case of any error, return an empty history
            print("Error parsing function call history: " + str(e))
            print(full_stack())

        return FunctionCallHistory(history=function_call_pairs)
    
    def to_dict(self) -> list[dict]:
        """
        Converts the FunctionCallHistory to a list of dictionaries for easier consumption.

        Returns:
            A list of dictionaries representing the function call history.
        """
        return [pair.to_dict() for pair in self.history]
    
    @staticmethod
    def from_dict(data: list[dict]):
        """
        Populates the FunctionCallHistory from a list of dictionaries.

        Args:
            data: A list of dictionaries containing the function call history data.
        """
        history = [FunctionCallPair.from_dict(pair_data) for pair_data in data]
        return FunctionCallHistory(history=history)

    @staticmethod
    def _parse_current_turn(response: GenerateContentResponse) -> list[FunctionCallPair]:
        """
        Parses the function calls of the current turn: the ones after the last message of the user (a content of the user that has
        text, as the ones that carry a function response do not count), in chronological order.

        The chatbot may call several tools in one answer, and the model may ask for more than one in the same content (parallel
        calls): all the parts are read, and every response is paired with the oldest call of the same name that waits for one.

        Args:
            response (GenerateContentResponse): The response to parse.
        Returns:
            A list of FunctionCallPair objects, the last one is the last call that the chatbot made.
        """
        contents = response.automatic_function_calling_history or []

        # Where the turn starts: after the last content of the user with text.
        start = 0
        for index in range(len(contents) - 1, -1, -1):
            content = contents[index]
            if content.role == "user" and any(
                    getattr(part, "text", None) and not getattr(part, "function_response", None) for part in (content.parts or [])):
                start = index + 1
                break

        pairs: list[FunctionCallPair] = []
        waiting: list[FunctionCall] = []
        for content in contents[start:]:
            for part in (content.parts or []):
                if content.role == "model" and getattr(part, "function_call", None):
                    waiting.append(FunctionCall(name=part.function_call.name, arguments=part.function_call.args))
                elif content.role == "user" and getattr(part, "function_response", None):
                    call = next((candidate for candidate in waiting if candidate.name == part.function_response.name), None)
                    if call is None:
                        print(f"⚠️ Detected a function response [{part.function_response.name}] without a previous function call. Discarding the response.")
                        continue
                    waiting.remove(call)
                    pairs.append(FunctionCallPair(
                        function_call=call,
                        function_response=FunctionResponse(name=part.function_response.name, response=part.function_response.response)))
        return pairs

    def _parse_full_history(self, response: GenerateContentResponse) -> list[FunctionCallPair]:
        """
        Parses the full function call history from the response.

        Args:
            response (GenerateContentResponse): The response to parse.
        Returns:
            A list of FunctionCallPair objects representing the function call history.
        """
        function_call_pairs: list[FunctionCallPair] = []
        temporary_pair = FunctionCallPair.from_empty()
        for i in range(len(response.automatic_function_calling_history)):
            content = response.automatic_function_calling_history[i]
            # Having a `parts` as list means that we can have more than one part, even never seen more than 1.
            # This implies that in the future we may have issues if we extend functionality.
            # For now we just assume there is only one part.
            part = content.parts[0] if content.parts and len(content.parts) > 0 else None

            if content.role == "model" \
                and part is not None \
                and part.function_call:

                if temporary_pair.has_call():
                    print("⚠️ Detected a new function call before having a response for the previous one. Discarding the previous incomplete pair.")

                temporary_pair.set_call(FunctionCall(
                        name=part.function_call.name,
                        arguments=part.function_call.args
                    ))
                
            elif content.role == "user" \
                and part is not None \
                and part.function_response \
                and temporary_pair is not None:

                if not temporary_pair.has_call():
                    print("⚠️ Detected a function response without a previous function call. Discarding the response.")
                    temporary_pair = FunctionCallPair.from_empty()
                    continue

                temporary_pair.set_response(FunctionResponse(
                    name=part.function_response.name,
                    response=part.function_response.response))
                
                # Assuming that all pairs start with "model" and end with "user"
                # Once we have registered a response, we can store the pair and reset it
                if FunctionCallHistory.DEBUG:
                    dd(temporary_pair)
                function_call_pairs.append(temporary_pair)
                temporary_pair = FunctionCallPair.from_empty()

        return function_call_pairs

    def get_last(self) -> FunctionCallPair:
        """
        Gets the last function call pair from the history.

        Returns:
            The last valid FunctionCallPair if available, otherwise None.
        """
        if self.history and len(self.history) > 0:
            for pair in reversed(self.history):
                if pair.is_valid():
                    return pair
        
        # Still here? No valid pair found, it will return empty
        return FunctionCallPair.from_empty()
    
    def get_winner(self, roles: dict | None = None) -> FunctionCallPair:
        """
        Gets the call of the turn that takes the screen and decides the effect on the session (end of the conversation, remember it),
        looking at all the calls and the role that their tools declare (see `ToolRole`), not only at the last one.

        Args:
            roles (dict): The role of the tools that are not primary, by function name.

        Returns:
            The winner pair, or an empty pair if there is none (no calls, or only background ones).
        """
        # Imported here: the roles module only needs this one for its type hints.
        from pitxu.lib.tooling.tool_roles import plan_tool_calls
        winner = plan_tool_calls(self.history, roles).presentation
        return winner if winner is not None else FunctionCallPair.from_empty()

    def get_names(self) -> list[str]:
        """
        Gets the names of all function calls in the history.

        Returns:
            A list of function call names.
        """
        return [pair.function_name for pair in self.history if pair.function_name is not None]
    
    def add_pair(self, pair: FunctionCallPair):
        """
        Adds a FunctionCallPair to the history.

        Args:
            pair: The FunctionCallPair to add.
        """
        self.history.append(pair)
    
    def reset_history(self):
        """
        Resets the function call history, clearing all pairs.
        """
        self.history = []

class FunctionCallPair:
    """
    Represents a pair of function call and its corresponding response.
    """
    function_call: FunctionCall = None
    function_response: FunctionResponse = None

    def __init__(self, function_call: FunctionCall = None, function_response: FunctionResponse = None):
        self.function_call = function_call
        self.function_response = function_response

    def has_response(self) -> bool:
        """
        Checks if the FunctionCallPair has a response.

        Returns:
            True if function_response is not None, False otherwise.
        """
        return self.function_response is not None
    
    def has_call(self) -> bool:
        """
        Checks if the FunctionCallPair has a call.

        Returns:
            True if function_call is not None, False otherwise.
        """
        return self.function_call is not None

    def set_call(self, function_call: FunctionCall):
        self.function_call = function_call
    
    def set_response(self, function_response: FunctionResponse):
        self.function_response = function_response
    
    def is_valid(self) -> bool:
        """
        Checks if the FunctionCallPair is valid (both call and response are present and have the same function name).

        Returns:
            True if both function_call and function_response are present, and both have the same name, False otherwise.
        """
        if self.has_call() and self.has_response():
            call_name, response_name = self.get_names()
            return call_name == response_name
        return False
    
    def get_names(self) -> tuple[str, str]:
        """
        Gets the names of the function call and response.

        Returns:
            A tuple containing the names of the function call and response.
            If either is None, returns an empty string for that name.
        """
        call_name = self.function_call.name if self.has_call() else ""
        response_name = self.function_response.name if self.has_response() else ""
        return (call_name, response_name)
    
    def matches(self, function_name: str, result) -> bool:
        """
        Checks if this pair is the given function and it answered the given result.

        Args:
            function_name (str): The name of the function (tool).
            result: The value expected in the "result" of the function response.

        Returns:
            True if the pair is valid, it is that function and its result equals the expected one.
        """
        if self.function_name != function_name:
            return False
        try:
            response = self.function_response.response
            return isinstance(response, dict) and "result" in response and response.get("result") == result \
                and type(response.get("result")) is type(result)
        except Exception:
            return False

    @property
    def function_name(self) -> str | None:
        """
        Gets the name of the function call pair

        Returns:
            The name of the function call if the pair is present, otherwise None.
        """
        if self.is_valid():
            return self.function_call.name
        return None

    @staticmethod
    def from_empty() -> FunctionCallPair:
        """
        Creates a FunctionCallPair representing an empty function call.

        Returns:
            A FunctionCallPair with None values.
        """
        return FunctionCallPair()
    
    def to_dict(self) -> dict:
        """
        Converts the FunctionCallPair to a dictionary for easier consumption.

        Returns:
            A dictionary representing the function call pair.
        """
        return {
            "function_call": self.function_call.to_dict() if self.has_call() else None,
            "function_response": self.function_response.to_dict() if self.has_response() else None
        }
    
    @staticmethod
    def from_dict(data: dict):
        """
        Populates the FunctionCallPair from a dictionary.

        Args:
            data: A dictionary containing the function call pair data.
        """
        function_call_data = data.get("function_call", None)
        function_response_data = data.get("function_response", None)

        function_call = FunctionCall.from_dict(function_call_data) if function_call_data is not None else None
        function_response = FunctionResponse.from_dict(function_response_data) if function_response_data is not None else None

        return FunctionCallPair(function_call=function_call, function_response=function_response)

class FunctionCall:
    """
    Represents a function call made by the chatbot.
    """

    # The unique id of the function call
    # id: str
    # get_weather_forecast_for_today
    name: str
    # {"latitude": 12.3456, "longitude": 7.8901}
    arguments: dict

    def __init__(self, name: str = "", arguments: dict = None):
        self.name = name
        self.arguments = arguments if arguments is not None else {}
    
    def to_dict(self) -> dict:
        """
        Converts the FunctionCall to a dictionary.

        Returns:
            A dictionary representing the function call.
        """
        return {
            "name": self.name,
            "arguments": self.arguments
        }
    
    @staticmethod
    def from_dict(data: dict):
        """
        Populates the FunctionCall from a dictionary.

        Args:
            data: A dictionary containing the function call data.
        """
        name = data.get("name", "")
        arguments = data.get("arguments", {})
        return FunctionCall(name=name, arguments=arguments)

class FunctionResponse:
    """
    Represents a response from a function call.
    """

    # get_weather_forecast_for_today
    name: str
    # "result": {
    #     ... weather data ...
    #     }
    # }
    response: dict

    def __init__(self, name: str = "", response: dict = None):
        self.name = name
        self.response = response if response is not None else {}
    
    def to_dict(self) -> dict:
        """
        Converts the FunctionResponse to a dictionary.

        Returns:
            A dictionary representing the function response.
        """
        return {
            "name": self.name,
            "response": self.response
        }
    
    @staticmethod
    def from_dict(data: dict):
        """
        Populates the FunctionResponse from a dictionary.

        Args:
            data: A dictionary containing the function response data.
        """
        name = data.get("name", "")
        response = data.get("response", {})
        return FunctionResponse(name=name, response=response)