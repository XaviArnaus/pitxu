import threading
import time


class PendingRequests:
    """
    What a tool accepted during an answer and the application has to do once the answer is here (restart, shut down, reboot, change
    the language...).

    The history of function calls of an answer only keeps its last call: when the chatbot calls another tool after this one (it often
    saves a memory entry), the request is not in it. So the tool leaves the request here, and whoever delivers the answer (the reactions)
    takes it, whatever the last call was. A request is dropped when a new question starts (`clear`) and when it is too old.

    One request per kind at most: a newer one replaces the older.
    """

    MAX_AGE_SECONDS = 120.0

    # The power requests, from the most to the least drastic: when the chatbot asks for several, the first one is done.
    POWER = ("shutdown_local_machine", "reboot_local_machine", "restart_application")
    LANGUAGE = "language"

    _lock = threading.Lock()
    _requests: dict = {}

    @classmethod
    def set(cls, kind: str, payload=True) -> None:
        with cls._lock:
            cls._requests[kind] = (payload, time.monotonic())

    @classmethod
    def take(cls, kind: str):
        """ The payload of the pending request of that kind, and forgets it. None if there is none, or it is too old. """
        with cls._lock:
            entry = cls._requests.pop(kind, None)
        return cls._fresh(entry)

    @classmethod
    def take_first(cls, kinds) -> str | None:
        """
        The first of the kinds (in that order) that has a pending request. All of them are forgotten: the most drastic one wins.
        """
        found = None
        for kind in kinds:
            if cls.take(kind) is not None and found is None:
                found = kind
        return found

    @classmethod
    def clear(cls) -> None:
        with cls._lock:
            cls._requests.clear()

    @classmethod
    def _fresh(cls, entry):
        if entry is None:
            return None
        payload, at = entry
        return payload if time.monotonic() - at <= cls.MAX_AGE_SECONDS else None
