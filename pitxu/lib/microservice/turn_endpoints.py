"""
The endpoints of the turns of the clients (`/turn/*`), without Flask: they take the headers and the body and give the
HTTP status and the body to answer. The routes of the Server are only the glue, so this is tested without a web server.
See docs/client_turns.md.

Every call needs the token of a registered client. A turn can only be touched by the client that has it.
"""
from __future__ import annotations

import base64
import binascii
import logging

from pitxu.lib.core.client_registry import ClientRegistry

# The error that the controller tells, as the HTTP status that the client gets.
STATUS_BY_ERROR = {
    "unauthorized": 401,
    "bad_request": 400,
    "bad_audio": 400,
    "unknown_turn": 404,
    "wrong_phase": 409,
    "turn_gap": 409,
    "missing_chunks": 409,
    "cancelled": 409,
    "start_failed": 500,
    "turns_unavailable": 503,
    "chatbot_error": 502,
    "transcription_timeout": 504,
    "answer_timeout": 504,
    "internal_error": 500,
}


class TurnEndpoints:

    def __init__(self, controller, registry: ClientRegistry, run_in_loop: callable, logger: logging.Logger = None,
                 wait_margin_seconds: float = 15, announcements=None):
        """
        Args:
            controller (RemoteTurnController): The turns, in Main.
            registry (ClientRegistry): The clients and their tokens.
            run_in_loop (callable): `run_in_loop(coroutine, timeout)`: runs it in the event loop of Main and gives its result
                (the controller waits for the speech and the chatbot there).
            wait_margin_seconds (float): How much more than its own timeouts the endpoint waits for the loop.
            announcements (ClientAnnouncements): What Main announced and the devices have to announce too (none: nothing).
        """
        self._announcements = announcements
        self._controller = controller
        self._registry = registry
        self._run_in_loop = run_in_loop
        self._log = logger or logging.getLogger(__name__)
        self._margin = wait_margin_seconds

    # ------------- Who asks -------------

    def authenticate(self, headers) -> str | None:
        """ The client of the token in the headers, or None. """
        token = ClientRegistry.token_from_header(headers.get("Authorization") if headers is not None else None)
        client_id = self._registry.verify(token)
        if client_id is None:
            if self._registry.last_error:
                self._log.error(f"🛑 {self._registry.last_error}")
            else:
                self._log.warning("🟠 A request to a turn endpoint with a missing or wrong token.")
        return client_id

    def _unauthorized(self) -> tuple[int, dict]:
        return 401, {"status": "error", "error": "unauthorized"}

    @staticmethod
    def respond(result: dict, ok_status: int = 200) -> tuple[int, dict]:
        """ The HTTP status of an answer of the controller. """
        if result.get("status") == "busy":
            return 409, result
        if result.get("status") == "error":
            return STATUS_BY_ERROR.get(result.get("error"), 500), result
        return ok_status, result

    def _own_turn(self, client_id: str, turn_id: str) -> bool:
        """ Only the client that has the turn can touch it. Anything else is as if the turn did not exist. """
        return self._controller.client_of(turn_id) == client_id

    # ------------- The endpoints -------------

    def start(self, headers, body: dict | None) -> tuple[int, dict]:
        client_id = self.authenticate(headers)
        if client_id is None:
            return self._unauthorized()
        if self._controller is None:
            return 503, {"status": "error", "error": "turns_unavailable"}
        kind = body.get("kind", "voice") if isinstance(body, dict) else ("voice" if body is None else None)
        if kind != "voice":
            return 400, {"status": "error", "error": "bad_request", "detail": "only kind 'voice' is available"}
        tools = body.get("tools") if isinstance(body, dict) else None
        if tools is not None and not isinstance(tools, list):
            return 400, {"status": "error", "error": "bad_request", "detail": "tools (a list of tool names) is the list of what the device can run"}
        name = body.get("name") if isinstance(body, dict) else None
        if name is not None and not isinstance(name, str):
            return 400, {"status": "error", "error": "bad_request", "detail": "name (a text) is how the device wants to be called"}
        kwargs = {}
        if tools:
            kwargs["tools"] = tools
        if name is not None:
            kwargs["name"] = name
        return self.respond(self._controller.start(client_id, **kwargs))

    def audio(self, headers, turn_id: str, body: dict | None) -> tuple[int, dict]:
        client_id = self.authenticate(headers)
        if client_id is None:
            return self._unauthorized()
        if not self._own_turn(client_id, turn_id):
            return 404, {"status": "error", "error": "unknown_turn"}
        if not isinstance(body, dict) or not isinstance(body.get("seq"), int) or isinstance(body.get("seq"), bool) \
                or body["seq"] < 0 or not isinstance(body.get("data_b64"), str):
            return 400, {"status": "error", "error": "bad_request", "detail": "seq (integer) and data_b64 (text) are needed"}
        try:
            data = base64.b64decode(body["data_b64"], validate=True)
        except (binascii.Error, ValueError):
            return 400, {"status": "error", "error": "bad_request", "detail": "data_b64 is not base64"}
        return self.respond(self._controller.audio(turn_id, body["seq"], data))

    def end(self, headers, turn_id: str, body: dict | None) -> tuple[int, dict]:
        client_id = self.authenticate(headers)
        if client_id is None:
            return self._unauthorized()
        if not self._own_turn(client_id, turn_id):
            return 404, {"status": "error", "error": "unknown_turn"}
        last_seq = body.get("last_seq") if isinstance(body, dict) else None
        if not isinstance(last_seq, int) or isinstance(last_seq, bool):
            return 400, {"status": "error", "error": "bad_request", "detail": "last_seq (integer) is needed"}
        return self.respond(self._wait(self._controller.end(turn_id, last_seq), self._controller_timeout("transcription")))

    def answer(self, headers, turn_id: str) -> tuple[int, dict]:
        client_id = self.authenticate(headers)
        if client_id is None:
            return self._unauthorized()
        if not self._own_turn(client_id, turn_id):
            return 404, {"status": "error", "error": "unknown_turn"}
        return self.respond(self._wait(self._controller.answer(turn_id), self._controller_timeout("answer")))

    def tool_result(self, headers, turn_id: str, body: dict | None) -> tuple[int, dict]:
        """ What the device got from the tool that the answer asked it to run. The reply is the one of `answer`. """
        client_id = self.authenticate(headers)
        if client_id is None:
            return self._unauthorized()
        if not self._own_turn(client_id, turn_id):
            return 404, {"status": "error", "error": "unknown_turn"}
        if not isinstance(body, dict) or not isinstance(body.get("call_id"), str) or not isinstance(body.get("ok"), bool) \
                or (body.get("error") is not None and not isinstance(body.get("error"), str)):
            return 400, {"status": "error", "error": "bad_request", "detail": "call_id (text) and ok (true or false) are needed"}
        return self.respond(self._wait(
            self._controller.tool_result(turn_id, body["call_id"], body["ok"], body.get("result"), body.get("error")),
            self._controller_timeout("answer")))

    def cancel(self, headers, turn_id: str) -> tuple[int, dict]:
        client_id = self.authenticate(headers)
        if client_id is None:
            return self._unauthorized()
        if not self._own_turn(client_id, turn_id):
            # Not its turn: nothing is cancelled, and nothing is told about it.
            return 200, {"status": "ok", "cancelled": False}
        return 200, self._controller.cancel(turn_id)

    # ------------- What Main announced (reminders) -------------

    def announcements(self, headers) -> tuple[int, dict]:
        """ What Main announced that this device has to announce too (see ClientAnnouncements). """
        if self.authenticate(headers) is None:
            return self._unauthorized()
        if self._announcements is None:
            return 200, {"status": "ok", "announcements": []}
        return 200, {"status": "ok", "announcements": self._announcements.pending()}

    def announcement_done(self, headers, announcement_id: str) -> tuple[int, dict]:
        """ The device announced it: it is not given again. Telling it twice is fine. """
        if self.authenticate(headers) is None:
            return self._unauthorized()
        done = self._announcements.confirm(announcement_id) if self._announcements is not None else False
        return 200, {"status": "ok", "confirmed": done}

    # ------------- Inside -------------

    def _controller_timeout(self, what: str) -> float:
        return (self._controller.transcription_timeout if what == "transcription" else self._controller.answer_timeout) + self._margin

    def _wait(self, coroutine, timeout: float) -> dict:
        try:
            return self._run_in_loop(coroutine, timeout)
        except Exception as e:
            coroutine.close()   # (it does nothing if it already ran)
            self._log.error(f"🛑 A turn call failed in the event loop: {e!r}")
            return {"status": "error", "error": "internal_error"}
