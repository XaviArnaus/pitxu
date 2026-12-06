import threading
import time


class LanguageChangeRequest:
    """
    The language that the tool `change_system_language` accepted, waiting for the application to apply it.

    The history of function calls of an answer only keeps its last call: when the chatbot calls another tool after this one (it
    often saves a memory entry), the language change is not in it. So the tool leaves the request here, and whoever delivers the
    answer (Main's reactions for its own turns, `Main.ask_chatbot` for the turns of a client) takes it. One request at most:
    a newer one replaces the older. It is dropped when a new question starts (`clear`) and when it is too old.
    """

    MAX_AGE_SECONDS = 120.0

    _lock = threading.Lock()
    _code: str | None = None
    _at: float = 0.0

    @classmethod
    def set(cls, code: str) -> None:
        with cls._lock:
            cls._code, cls._at = code, time.monotonic()

    @classmethod
    def take(cls) -> str | None:
        """ The pending language, and forgets it. None if there is none, or it is too old to be of this answer. """
        with cls._lock:
            code, at = cls._code, cls._at
            cls._code, cls._at = None, 0.0
        if code is None or time.monotonic() - at > cls.MAX_AGE_SECONDS:
            return None
        return code

    @classmethod
    def clear(cls) -> None:
        with cls._lock:
            cls._code, cls._at = None, 0.0
