from pitxu.lib.tooling.pending_requests import PendingRequests


class LanguageChangeRequest:
    """
    The language that the tool `change_system_language` accepted, waiting for the application to apply it.

    A view of `PendingRequests` for the language (see there why the history of calls cannot tell). Whoever delivers the answer takes it:
    Main's reactions for its own turns, `Main.ask_chatbot` for the turns of a client.
    """

    MAX_AGE_SECONDS = PendingRequests.MAX_AGE_SECONDS

    @classmethod
    def set(cls, code: str) -> None:
        PendingRequests.set(PendingRequests.LANGUAGE, code)

    @classmethod
    def take(cls) -> str | None:
        """ The pending language, and forgets it. None if there is none, or it is too old to be of this answer. """
        return PendingRequests.take(PendingRequests.LANGUAGE)

    @classmethod
    def clear(cls) -> None:
        PendingRequests.take(PendingRequests.LANGUAGE)
