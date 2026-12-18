"""
The tools that run on the device of the user instead of on Main. See docs/client_turns.md, section "Tools".

The chatbot runs in Main, and the tools that read or act on a device (the volume, the battery, the network, a GPS...) have to
do it on the device that the user talks to. Main cannot call a Client (it initiates everything), so the call travels in the
answer of the turn: the tool that the chatbot asks for waits here (`RemoteToolBroker.call`), the endpoint of the answer tells
the Client what to run (`wait_for_call`), and the Client gives the result back (`deliver`).

Nothing here knows the chatbot provider. A tool is a plain callable; `route_tool` gives back another one with the same name,
signature and docstring, which is all that a provider needs to describe it to its model. The one rule that comes from the
provider's libraries: a tool that raises aborts the whole request of the chatbot, so whatever goes wrong with a routed
call (the Client is gone, it takes too long, it fails) is an answer for the model, a text that says so, never an exception.
"""
from __future__ import annotations

import asyncio
import collections
import functools
import inspect
import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field

from pitxu.lib.tooling.tool_context import current_turn


class ToolAnswer:
    """ What the model is told when a routed tool cannot give a value. """
    NOT_AVAILABLE = "Error: this action is not available from this device."
    NO_ANSWER = "Error: the device did not answer in time."
    GONE = "Error: the device went away before it answered."
    FAILED = "Error: the device could not do it."
    TOO_BIG = "Error: the device answered with too much data."
    BAD_ARGUMENTS = "Error: the arguments of the call cannot be sent to the device."


# What a Client may say it can run.
TOOL_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
MAX_DECLARED_TOOLS = 64


def normalize_tools(declared) -> frozenset:
    """ The tool names that a Client declared, without what is not a name (or comes too many). Anything else gives none. """
    if not isinstance(declared, (list, tuple, set, frozenset)):
        return frozenset()
    names = [name for name in declared if isinstance(name, str) and TOOL_NAME_PATTERN.match(name)]
    return frozenset(names[:MAX_DECLARED_TOOLS])


@dataclass
class _Call:
    call_id: str
    name: str
    args: dict
    future: asyncio.Future


@dataclass
class _Session:
    client_id: str
    tools: frozenset
    calls: dict = field(default_factory=dict)                                   # call_id -> _Call, the ones not answered
    completed: collections.deque = field(default_factory=lambda: collections.deque(maxlen=64))   # call_ids answered
    counter: int = 0
    loop: asyncio.AbstractEventLoop | None = None
    signal: asyncio.Event | None = None


class RemoteToolBroker:
    """
    The calls to the tools of the devices, per turn. The turns call `open` and `close`; the tools of the chatbot call `call`;
    the endpoint of the answer calls `wait_for_call` and `deliver`. Everything but `open`, `close` and `supports` runs in the
    event loop of Main; those three may come from another thread (the server's).
    """

    def __init__(self, timeout_seconds: float = 8.0, max_result_chars: int = 2000, clock: callable = None, logger: logging.Logger = None):
        self._timeout = float(timeout_seconds)
        self._max_result_chars = int(max_result_chars)
        self._clock = clock or time.monotonic
        self._log = logger or logging.getLogger(__name__)
        self._lock = threading.RLock()
        self._sessions: dict[str, _Session] = {}

    @property
    def timeout_seconds(self) -> float:
        return self._timeout

    # ------------- The turns -------------

    def open(self, turn_id: str, client_id: str, tools):
        """ A turn starts: these are the tools that its device can run. """
        with self._lock:
            self._sessions[turn_id] = _Session(client_id=client_id, tools=normalize_tools(tools))

    def close(self, turn_id: str):
        """ The turn is over: whatever waits for the device is told that it is gone. """
        with self._lock:
            session = self._sessions.pop(turn_id, None)
            if session is None:
                return
            pending = [call for call in session.calls.values() if not call.future.done()]
            session.calls.clear()
        for call in pending:
            self._resolve(call.future, {"ok": False, "error": "gone"})
        self._wake(session)

    def is_open(self, turn_id: str) -> bool:
        """ If the turn has its session here (it starts with the turn and ends with it). """
        with self._lock:
            return turn_id in self._sessions

    def supports(self, turn_id: str, name: str) -> bool:
        """ If the device of the turn said that it can run this tool. """
        with self._lock:
            session = self._sessions.get(turn_id)
            return session is not None and name in session.tools

    # ------------- The side of the tool (the chatbot) -------------

    async def call(self, turn_id: str, name: str, args: dict):
        """
        Asks the device of the turn to run a tool and waits for it. Gives what the tool returns, or a text that says why it
        could not (see ToolAnswer). It does not raise (except when the task is cancelled).
        """
        with self._lock:
            session = self._sessions.get(turn_id)
            if session is None or name not in session.tools:
                return ToolAnswer.NOT_AVAILABLE
        try:
            args = json.loads(json.dumps(args if args is not None else {}))
            if not isinstance(args, dict):
                raise TypeError("the arguments are not a dictionary")
        except (TypeError, ValueError) as e:
            self._log.warning(f"🟠 The arguments of [{name}] cannot be sent to the device: {e}")
            return ToolAnswer.BAD_ARGUMENTS

        loop = asyncio.get_running_loop()
        future = loop.create_future()
        with self._lock:
            if self._sessions.get(turn_id) is not session:
                return ToolAnswer.GONE
            session.loop = loop
            session.counter += 1
            call = _Call(call_id=f"c{session.counter}", name=name, args=args, future=future)
            session.calls[call.call_id] = call
        self._wake(session)
        self._log.info(f"🛰️ The tool [{name}] runs on the device [{session.client_id}] (call {call.call_id}).")

        try:
            outcome = await asyncio.wait_for(future, self._timeout)
        except asyncio.TimeoutError:
            self._log.warning(f"🟠 The device [{session.client_id}] did not answer the call {call.call_id} of [{name}] in {self._timeout:g}s.")
            return ToolAnswer.NO_ANSWER
        except Exception as e:
            self._log.error(f"🛑 The call {call.call_id} of [{name}] failed: {e!r}")
            return ToolAnswer.FAILED
        finally:
            # Answered, timed out or cancelled: it is not pending any more (a late result is told it is unknown).
            with self._lock:
                session.calls.pop(call.call_id, None)

        return self._model_value(name, outcome)

    def _model_value(self, name: str, outcome) -> object:
        """ What the model gets for the outcome of a call. """
        if not isinstance(outcome, dict):
            return ToolAnswer.FAILED
        if not outcome.get("ok"):
            if outcome.get("error") == "gone":
                return ToolAnswer.GONE
            detail = outcome.get("error")
            self._log.warning(f"🟠 The device could not run [{name}]: {detail}")
            return ToolAnswer.FAILED
        try:
            text = json.dumps(outcome.get("result"))
        except (TypeError, ValueError):
            return ToolAnswer.FAILED
        if len(text) > self._max_result_chars:
            self._log.warning(f"🟠 The device answered [{name}] with {len(text)} characters: too much.")
            return ToolAnswer.TOO_BIG
        return json.loads(text)

    # ------------- The side of the endpoint (the client) -------------

    def pending_call(self, turn_id: str) -> dict | None:
        """ The oldest call that the device has not answered, as the Client is told: it is the same until it is answered. """
        with self._lock:
            session = self._sessions.get(turn_id)
            if session is None:
                return None
            for call in session.calls.values():
                if not call.future.done():
                    return {"call_id": call.call_id, "name": call.name, "args": dict(call.args)}
        return None

    async def wait_for_call(self, turn_id: str, until: asyncio.Future = None, timeout: float = None,
                            on_wait: callable = None, step: float = 1.0) -> dict | None:
        """
        Waits until there is a call for the device (it gives it), `until` is done (the answer of the chatbot is there), the
        timeout runs out, or the turn is over (None in those cases). `on_wait` is called every `step` seconds while it waits.
        """
        deadline = None if timeout is None else self._clock() + timeout
        while True:
            with self._lock:
                session = self._sessions.get(turn_id)
                if session is not None:
                    session.loop = asyncio.get_running_loop()
                    if session.signal is None:
                        session.signal = asyncio.Event()
                    session.signal.clear()
            if session is None:
                return None
            call = self.pending_call(turn_id)
            if call is not None:
                return call
            if until is not None and until.done():
                return None
            remaining = None if deadline is None else deadline - self._clock()
            if remaining is not None and remaining <= 0:
                return None
            waiter = asyncio.ensure_future(session.signal.wait())
            try:
                await asyncio.wait({waiter, until} if until is not None else {waiter},
                                   timeout=step if remaining is None else min(step, remaining),
                                   return_when=asyncio.FIRST_COMPLETED)
            finally:
                waiter.cancel()
            if on_wait is not None:
                on_wait()

    def deliver(self, turn_id: str, call_id: str, ok: bool, result=None, error: str = None) -> str:
        """
        The device gives the result of a call. Gives "ok" if the tool that waits for it got it now, "duplicate" if the call was
        answered already (the device retried), "unknown" if it is not a call that waits (it timed out, or the turn is over).
        """
        with self._lock:
            session = self._sessions.get(turn_id)
            if session is None:
                return "unknown"
            call = session.calls.get(call_id)
            if call is None:
                return "duplicate" if call_id in session.completed else "unknown"
            if call.future.done():
                return "duplicate"
            session.completed.append(call_id)
        self._resolve(call.future, {"ok": bool(ok), "result": result, "error": error})
        return "ok"

    # ------------- Inside -------------

    @staticmethod
    def _resolve(future: asyncio.Future, outcome: dict):
        """ The future belongs to the loop of Main, and this may come from another thread: it is asked to the loop. """
        def set_it():
            if not future.done():
                future.set_result(outcome)
        try:
            loop = future.get_loop()
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is loop or not loop.is_running():
                set_it()
            else:
                loop.call_soon_threadsafe(set_it)
        except Exception:
            set_it()

    @staticmethod
    def _wake(session: _Session):
        """ Whoever waits for a call looks again (it may be called from another thread). """
        signal, loop = session.signal, session.loop
        if signal is None or loop is None:
            return
        try:
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is loop or not loop.is_running():
                signal.set()
            else:
                loop.call_soon_threadsafe(signal.set)
        except Exception:
            pass


async def _run_local(tool: callable, args: tuple, kwargs: dict):
    """ The tool on this device, as it always ran. """
    if inspect.iscoroutinefunction(tool):
        return await tool(*args, **kwargs)
    return tool(*args, **kwargs)


def route_tool(tool: callable, broker: RemoteToolBroker, get_turn: callable = current_turn,
               not_available: str = ToolAnswer.NOT_AVAILABLE) -> callable:
    """
    The same tool (same name, signature and description for the model) that runs where the user is:
      - In a local turn it is the tool itself.
      - In the turn of a device that said that it can run it, the device runs it (see RemoteToolBroker).
      - In the turn of a device that did not, it does not run: the model is told that it is not available.
    The routed tool is a coroutine, so the wait for the device never blocks the event loop of Main.
    """
    signature = inspect.signature(tool)
    name = tool.__name__

    @functools.wraps(tool)
    async def routed(*args, **kwargs):
        turn = get_turn()
        if turn is None:
            return await _run_local(tool, args, kwargs)
        if not broker.supports(turn.turn_id, name):
            return not_available
        try:
            arguments = dict(signature.bind(*args, **kwargs).arguments)
        except TypeError:
            return ToolAnswer.BAD_ARGUMENTS
        return await broker.call(turn.turn_id, name, arguments)

    return routed
