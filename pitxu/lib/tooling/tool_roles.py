from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pitxu.lib.objects.function_call import FunctionCallPair


class ToolRole:
    """
    What a tool call means in an answer, to decide which one of them is shown on the screen.

    A tool class declares it for each of its functions (`Command.get_tool_roles()`). What it does not declare is PRIMARY.

    - CRITICAL:   it takes precedence over anything, PRIORITY included. Ending the conversation: it also summarizes it, so it makes
                  "remember this conversation" in the same turn unnecessary.
    - PRIORITY:   it takes precedence over the rest: the calls that act on the application itself (shut down, change the language,
                  remember the conversation...). Only the effects have it: they never compete with the tools that are shown.
    - PRIMARY:    what the user asked for (a reminder, a search, the weather, a list...). The default.
    - LOOKUP:     a helper that is also what the user asks for when it is alone (the time, the date, the coordinates). Shown only if
                  the answer used no PRIMARY tool: "what time is it?" shows the time, "remind me in 2 hours" shows the reminder.
    - BACKGROUND: bookkeeping (the memory). It never takes the screen: its callback still runs (a small notice, if it has one).
    """
    CRITICAL = "critical"
    PRIORITY = "priority"
    PRIMARY = "primary"
    LOOKUP = "lookup"
    BACKGROUND = "background"

    # Higher wins. At the same rank, the last call wins.
    RANK = {BACKGROUND: 0, LOOKUP: 1, PRIMARY: 2, PRIORITY: 3, CRITICAL: 4}

    @staticmethod
    def of(function_name: str | None, roles: dict | None) -> str:
        """ The role of a function: the declared one, or PRIMARY if it declares none (or an unknown one). """
        role = (roles or {}).get(function_name, ToolRole.PRIMARY)
        return role if role in ToolRole.RANK else ToolRole.PRIMARY


@dataclass
class ToolPlan:
    """
    What to do with the tool calls of an answer.

    Attributes:
        presentation: The call that takes the screen, or None if there is none.
        background: The BACKGROUND calls, in the order they were made. They never take the screen, but their callbacks run.
    """
    presentation: FunctionCallPair | None = None
    background: list[FunctionCallPair] = field(default_factory=list)


def plan_tool_calls(pairs: list[FunctionCallPair] | None, roles: dict | None = None) -> ToolPlan:
    """
    Decides which call of the answer takes the screen, looking at ALL the calls of the turn, not only the last one.

    The call with the highest role wins, and the last one wins among those with the same role (see ToolRole). Only the valid
    calls (with its response) count. BACKGROUND calls are never the winner.

    Args:
        pairs (list[FunctionCallPair]): The calls of the answer, in the order they were made.
        roles (dict): The role of each function, by name (`ChatbotSessionManager.get_tool_roles_by_function_name()`).
    """
    plan = ToolPlan()
    winner_rank = -1
    for pair in pairs or []:
        if not pair.is_valid():
            continue
        role = ToolRole.of(pair.function_name, roles)
        if role == ToolRole.BACKGROUND:
            plan.background.append(pair)
            continue
        rank = ToolRole.RANK[role]
        # `>=`: at the same rank, the later call replaces the earlier one.
        if rank >= winner_rank:
            plan.presentation = pair
            winner_rank = rank
    return plan
