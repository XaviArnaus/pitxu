"""
Which tool call takes the screen when an answer uses several: the roles that the tools declare (ToolRole), and the calls of the current turn.
"""
import logging
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

from pitxu.lib.objects.chatbot_response import ChatbotResponse
from pitxu.lib.objects.function_call import FunctionCall, FunctionCallHistory, FunctionCallPair, FunctionResponse
from pitxu.lib.tooling.tool_roles import ToolRole, plan_tool_calls
from pitxu.lib.utils.text import Text
from pitxu.lib.tooling.language_request import LanguageChangeRequest
from pitxu.lib.tooling.pending_requests import PendingRequests

ROLES = {
    "get_local_system_clock_time": ToolRole.LOOKUP,
    "get_memory_entries_by_keywords": ToolRole.BACKGROUND,
    "create_memory_entry": ToolRole.BACKGROUND,
    "user_intends_to_end_conversation": ToolRole.CRITICAL,
    "remember_this_conversation": ToolRole.PRIORITY,
}


def pair(name: str, result=True) -> FunctionCallPair:
    return FunctionCallPair(FunctionCall(name=name, arguments={}), FunctionResponse(name=name, response={"result": result}))


def winner(*names, roles=ROLES):
    plan = plan_tool_calls([pair(name) for name in names], roles)
    return plan.presentation.function_name if plan.presentation else None


class PlanTests(unittest.TestCase):

    def test_a_lookup_alone_takes_the_screen(self):
        self.assertEqual(winner("get_local_system_clock_time"), "get_local_system_clock_time")

    def test_a_primary_beats_a_lookup_whatever_the_order(self):
        self.assertEqual(winner("get_local_system_clock_time", "create_reminder"), "create_reminder")
        self.assertEqual(winner("create_reminder", "get_local_system_clock_time"), "create_reminder")

    def test_the_background_calls_never_win_but_are_reported(self):
        plan = plan_tool_calls([pair("get_memory_entries_by_keywords"), pair("create_memory_entry")], ROLES)
        self.assertIsNone(plan.presentation)
        self.assertEqual([p.function_name for p in plan.background], ["get_memory_entries_by_keywords", "create_memory_entry"])

    def test_a_primary_before_a_background_call_still_wins(self):
        plan = plan_tool_calls([pair("get_weather_forecast_for_today"), pair("create_memory_entry")], ROLES)
        self.assertEqual(plan.presentation.function_name, "get_weather_forecast_for_today")
        self.assertEqual([p.function_name for p in plan.background], ["create_memory_entry"])

    def test_the_same_role_goes_to_the_last_call(self):
        self.assertEqual(winner("get_weather_forecast_for_today", "get_google_search_response_to_a_prompt"), "get_google_search_response_to_a_prompt")

    def test_a_priority_call_beats_the_other_primary_calls(self):
        self.assertEqual(winner("user_intends_to_end_conversation", "get_weather_forecast_for_today"), "user_intends_to_end_conversation")

    def test_the_end_of_the_conversation_beats_remembering_it_in_any_order(self):
        self.assertEqual(winner("remember_this_conversation", "user_intends_to_end_conversation"), "user_intends_to_end_conversation")
        self.assertEqual(winner("user_intends_to_end_conversation", "remember_this_conversation"), "user_intends_to_end_conversation")

    def test_remembering_the_conversation_beats_a_primary_call_made_after_it(self):
        self.assertEqual(winner("remember_this_conversation", "get_weather_forecast_for_today"), "remember_this_conversation")

    def test_the_end_of_the_conversation_beats_a_memory_write_made_after_it(self):
        self.assertEqual(winner("user_intends_to_end_conversation", "create_memory_entry"), "user_intends_to_end_conversation")

    def test_the_history_gives_its_winner(self):
        history = FunctionCallHistory([pair("remember_this_conversation"), pair("get_weather_forecast_for_today")])
        self.assertEqual(history.get_winner(ROLES).function_name, "remember_this_conversation")
        self.assertIsNone(FunctionCallHistory([pair("create_memory_entry")]).get_winner(ROLES).function_name)
        self.assertIsNone(FunctionCallHistory().get_winner(ROLES).function_name)

    def test_without_roles_everything_is_primary_and_the_last_wins(self):
        self.assertEqual(winner("get_local_system_clock_time", "create_memory_entry", roles={}), "create_memory_entry")
        self.assertEqual(winner("get_local_system_clock_time", roles=None), "get_local_system_clock_time")

    def test_an_unknown_role_is_primary_and_invalid_pairs_do_not_count(self):
        self.assertEqual(ToolRole.of("x", {"x": "nonsense"}), ToolRole.PRIMARY)
        plan = plan_tool_calls([FunctionCallPair.from_empty(), FunctionCallPair(function_call=FunctionCall(name="a"))], {})
        self.assertIsNone(plan.presentation)
        self.assertEqual(plan.background, [])

    def test_no_calls_no_presentation(self):
        self.assertIsNone(plan_tool_calls([], ROLES).presentation)
        self.assertIsNone(plan_tool_calls(None, ROLES).presentation)


# ---------------------------------------------------------------- the calls of the current turn

def content(role, *parts):
    return types.SimpleNamespace(role=role, parts=list(parts))


def text(value):
    return types.SimpleNamespace(text=value, function_call=None, function_response=None)


def call(name, **args):
    return types.SimpleNamespace(text=None, function_call=types.SimpleNamespace(name=name, args=args), function_response=None)


def response(name, result=True):
    return types.SimpleNamespace(text=None, function_call=None, function_response=types.SimpleNamespace(name=name, response={"result": result}))


def parsed(*contents):
    return FunctionCallHistory.from_response(types.SimpleNamespace(automatic_function_calling_history=list(contents)))


class CurrentTurnTests(unittest.TestCase):

    def test_all_the_calls_of_the_turn_in_order(self):
        history = parsed(
            content("user", text("remind me in two hours")),
            content("model", call("get_local_system_clock_time")), content("user", response("get_local_system_clock_time", "14:30")),
            content("model", call("create_reminder", text="x")), content("user", response("create_reminder", {"id": 1})))
        self.assertEqual(history.get_names(), ["get_local_system_clock_time", "create_reminder"])
        self.assertEqual(history.get_last().function_name, "create_reminder")
        self.assertEqual(history.history[1].function_call.arguments, {"text": "x"})

    def test_the_calls_of_the_previous_turns_are_not_in_it(self):
        history = parsed(
            content("user", text("change the language")),
            content("model", call("change_system_language")), content("user", response("change_system_language", "ca")),
            content("model", text("done")),
            content("user", text("and what time is it?")),
            content("model", call("get_local_system_clock_time")), content("user", response("get_local_system_clock_time", "14:30")))
        self.assertEqual(history.get_names(), ["get_local_system_clock_time"])

    def test_parallel_calls_in_the_same_content_are_all_read(self):
        history = parsed(
            content("user", text("remind me in two hours")),
            content("model", call("get_local_system_clock_time"), call("get_local_system_date")),
            content("user", response("get_local_system_date", "2026-12-18"), response("get_local_system_clock_time", "14:30")))
        self.assertEqual(sorted(history.get_names()), ["get_local_system_clock_time", "get_local_system_date"])
        by_name = {p.function_name: p.function_response.response["result"] for p in history.history}
        self.assertEqual(by_name, {"get_local_system_clock_time": "14:30", "get_local_system_date": "2026-12-18"})

    def test_the_same_tool_twice_pairs_each_response_with_its_call(self):
        history = parsed(
            content("user", text("hello")),
            content("model", call("create_memory_entry", summary="a")), content("user", response("create_memory_entry", "a")),
            content("model", call("create_memory_entry", summary="b")), content("user", response("create_memory_entry", "b")))
        self.assertEqual([p.function_call.arguments["summary"] for p in history.history], ["a", "b"])

    def test_a_response_without_a_call_is_dropped_and_no_history_is_empty(self):
        self.assertEqual(parsed(content("user", text("hello")), content("user", response("x"))).get_names(), [])
        self.assertEqual(FunctionCallHistory.from_response(types.SimpleNamespace(automatic_function_calling_history=None)).get_names(), [])
        self.assertEqual(FunctionCallHistory.from_response(types.SimpleNamespace(automatic_function_calling_history=[])).get_names(), [])


# ---------------------------------------------------------------- the reactions

Base = methods_of("pitxu/lib/interaction/reactions.py", ["react_on_answer", "_react_on_power_request", "_show_answer_tables"],
                  {"plan_tool_calls": plan_tool_calls, "ChatbotResponse": ChatbotResponse, "Text": Text, "full_stack": lambda: "",
                   "LanguageChangeRequest": LanguageChangeRequest, "PendingRequests": PendingRequests})

TABLE = "| Aspect | A |\n| :--- | :--- |\n| Body | SUV |"


class Config:
    def get(self, key, default=None): return default


class Interaction:
    def __init__(self): self.texts, self.blocks = [], []
    def reset_animation_requested(self): pass
    def get_animation_requested(self): return None
    def show_arbitrary_text_on_foreground_while_speaking(self, **kwargs): self.texts.append(kwargs)
    def show_text_block_on_foreground_while_speaking(self, **kwargs): self.blocks.append(kwargs)


class Reactions(Base):
    _closed_by_a_reaction = False

    def __init__(self, roles):
        self._xconfig, self._xlog, self.interaction, self.tool_roles, self.reacted = Config(), logging.getLogger("t"), Interaction(), roles, []

    def react_on_function_call(self, pair, text=None):
        self.reacted.append(pair.function_name)
        return pair.function_name == "create_reminder"            # the only one of these with something to show

    def show_emotion(self, label): pass


def answer(text_, *names):
    return ChatbotResponse.from_dict({"text": text_, "emotion": "none", "function_call_history": [pair(n).to_dict() for n in names]})


class ReactionsTests(unittest.TestCase):

    def test_a_hidden_memory_search_does_not_take_the_screen_from_the_table(self):
        reactions = Reactions(ROLES)
        reactions.react_on_answer(answer("A is a SUV.\n" + TABLE, "get_memory_entries_by_keywords"))
        self.assertEqual(reactions.interaction.blocks, [{"text": TABLE}])
        self.assertEqual(reactions.reacted, ["get_memory_entries_by_keywords"])   # its callback still ran (a memory write shows its notice)

    def test_a_helper_before_the_goal_does_not_take_the_screen(self):
        reactions = Reactions(ROLES)
        reactions.react_on_answer(answer("Done.", "create_reminder", "get_local_system_clock_time"))
        self.assertEqual(reactions.reacted, ["create_reminder"])              # the time, called later, did not react at all

    def test_a_goal_followed_by_a_memory_write_still_reacts_to_the_goal(self):
        reactions = Reactions(ROLES)
        reactions.react_on_answer(answer("Done.", "create_reminder", "create_memory_entry"))
        self.assertEqual(reactions.reacted, ["create_memory_entry", "create_reminder"])

    def test_a_lookup_alone_is_reacted_to(self):
        reactions = Reactions(ROLES)
        reactions.react_on_answer(answer("It is 14:30.", "get_local_system_clock_time"))
        self.assertEqual(reactions.reacted, ["get_local_system_clock_time"])

    def test_the_tools_declare_their_roles(self):
        for path, expected in [
                ("pitxu/lib/command/system/time.py", '"get_local_system_clock_time": ToolRole.LOOKUP'),
                ("pitxu/lib/command/system/date.py", '"get_local_system_date": ToolRole.LOOKUP'),
                ("pitxu/lib/command/stateful/memory.py", '"get_memory_entries_by_keywords": ToolRole.BACKGROUND'),
                ("pitxu/lib/command/stateful/memory.py", '"create_memory_entry": ToolRole.BACKGROUND'),
                ("pitxu/lib/command/system/conversation_flow.py", '"user_intends_to_end_conversation": ToolRole.CRITICAL'),
                ("pitxu/lib/command/stateful/memory.py", '"remember_this_conversation": ToolRole.PRIORITY')]:
            self.assertIn(expected, read_file(os.path.join(REPO, path)), path)
        # The memory reads present nothing any more.
        self.assertNotIn("callback_show_entry_on_foreground", read_file(os.path.join(REPO, "pitxu/lib/command/stateful/memory.py")))


if __name__ == "__main__":
    unittest.main()
