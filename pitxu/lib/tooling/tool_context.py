"""
Where a tool is being called from: the device of the turn that the chatbot is answering.

It is a `contextvars` variable, so it belongs to the task that answers the turn (and to whatever that task awaits, or runs in a
thread), not to the whole application: a tool that runs in a local turn sees no device, and one that runs in the turn of a
Client sees that Client. It knows nothing about the chatbot provider: whoever answers the turn sets it, and the router of the
tools (see remote_tools.py) reads it.
"""
from __future__ import annotations

import contextlib
import contextvars
from dataclasses import dataclass


@dataclass(frozen=True)
class TurnContext:
    """ The turn of a device that is being answered. """
    client_id: str
    turn_id: str


_current: contextvars.ContextVar[TurnContext | None] = contextvars.ContextVar("pitxu_turn_context", default=None)


def current_turn() -> TurnContext | None:
    """ The turn that this task is answering, None in a local turn. """
    return _current.get()


@contextlib.contextmanager
def turn_context(context: TurnContext | None):
    """ Inside the block the tools see this turn (None: a local one). """
    token = _current.set(context)
    try:
        yield context
    finally:
        try:
            _current.reset(token)
        except ValueError:
            # The task is being closed from another context (the loop stopping): nothing to restore.
            pass
