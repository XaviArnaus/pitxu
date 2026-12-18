"""
The tools that a device (the Client) runs when Main's chatbot asks for them. See docs/client_turns.md ("Tools that run on
the device").

Main only asks for the names that the device declared, but the device does not trust that: it runs only the names of its own
allowlist (`client.tools`) that really exist, with arguments that fit the signature, within a time limit, and what it
answers is always JSON and of a limited size. Nothing here raises: a failure is the answer `(False, None, "<what>")`.
The provider of the chatbot is not involved: a tool is a plain callable.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import threading


class ClientToolHost:

    DEFAULT_TIMEOUT_SECONDS = 6.0
    DEFAULT_MAX_RESULT_CHARS = 2000

    def __init__(self, tools: dict, allowed=(), timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
                 max_result_chars: int = DEFAULT_MAX_RESULT_CHARS, logger: logging.Logger = None):
        """
        Args:
            tools (dict): Every tool that exists on this device, by name.
            allowed (iterable): The names that this device offers. What is not in `tools` is not offered, whatever the list says.
            timeout_seconds (float): The most that a tool may take. It must be shorter than what Main waits for it.
            max_result_chars (int): The most characters of the result (as JSON).
        """
        self._tools = dict(tools or {})
        self._allowed = {name for name in (allowed or ()) if isinstance(name, str)}
        self._timeout = float(timeout_seconds)
        self._max_result_chars = int(max_result_chars)
        self._log = logger
        missing = sorted(self._allowed - set(self._tools))
        if missing and self._log is not None:
            self._log.warning(f"🟠 The device is told to offer tools that it does not have: {missing}. They are not offered.")

    def offered(self) -> list[str]:
        """ The names that Main can ask this device for. """
        return sorted(self._allowed & set(self._tools))

    def run(self, name: str, args=None) -> tuple[bool, object, str | None]:
        """ Runs one call from Main. Returns `(ok, result, error)`; it never raises. """
        try:
            return self._run(name, args)
        except Exception as e:
            self._warn(f"The tool [{name}] failed in the host: {e}")
            return False, None, "internal_error"

    # ------------- Inside -------------

    def _run(self, name, args) -> tuple[bool, object, str | None]:
        if not isinstance(name, str) or name not in self.offered():
            self._warn(f"Main asked for the tool [{name}], that this device does not offer: refused.")
            return False, None, "not_offered"
        if args is None:
            args = {}
        if not isinstance(args, dict) or not all(isinstance(key, str) for key in args):
            return False, None, "bad_arguments"
        tool = self._tools[name]
        try:
            inspect.signature(tool).bind(**args)
        except TypeError as e:
            self._warn(f"The arguments of [{name}] do not fit: {e}")
            return False, None, "bad_arguments"

        box: dict = {}

        def work():
            try:
                result = tool(**args)
                if inspect.isawaitable(result):
                    result = asyncio.run(self._await(result))
                box["result"] = result
            except BaseException as e:    # a tool must never take the host down
                box["error"] = f"{type(e).__name__}: {e}"

        thread = threading.Thread(target=work, name=f"client-tool-{name}", daemon=True)
        thread.start()
        thread.join(self._timeout)
        if thread.is_alive():
            self._warn(f"The tool [{name}] did not finish in {self._timeout:g}s: abandoned.")
            return False, None, "timeout"
        if "error" in box:
            self._warn(f"The tool [{name}] failed: {box['error']}")
            return False, None, "failed"
        return self._json_result(name, box.get("result"))

    @staticmethod
    async def _await(awaitable):
        return await awaitable

    def _json_result(self, name: str, result) -> tuple[bool, object, str | None]:
        try:
            text = json.dumps(result, default=str)
        except (TypeError, ValueError) as e:
            self._warn(f"The result of [{name}] is not JSON: {e}")
            return False, None, "bad_result"
        if len(text) > self._max_result_chars:
            self._warn(f"The result of [{name}] has {len(text)} characters: too big.")
            return False, None, "too_big"
        return True, json.loads(text), None

    def _warn(self, message: str):
        if self._log is not None:
            self._log.warning("🟠 " + message)
