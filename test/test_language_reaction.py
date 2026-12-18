"""The language change: the reaction answers to the real name of the tool and restarts the service (never a sys.exit)."""
import os
import re
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

from pitxu.lib.tooling.tool_roles import plan_tool_calls

SOURCE = "pitxu/lib/interaction/reactions.py"
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Pair:
    def __init__(self, name, result, language="german"):
        self.function_name = name
        self.function_call = types.SimpleNamespace(arguments={"new_language": language})
        self.function_response = types.SimpleNamespace(response={"result": result})

    def has_response(self): return True


class Log:
    def __init__(self): self.lines = []
    def debug(self, m): self.lines.append(m)
    info = warning = error = debug


def make():
    events = []
    holder = methods_of(SOURCE, ["handle_language_change_request", "_apply_language_change"], {
        "FunctionCallPair": Pair, "call": lambda command, shell=False: events.append(("call", command))})()
    holder._xlog = Log()
    holder.events = events
    holder.LANGUAGE_TOOL = "change_system_language"
    holder._say_power_notice = lambda kind: events.append(("notice", kind))
    supported = ["ca", "es", "en", "de"]
    holder._xconfig = types.SimpleNamespace(get=lambda key, default=None: supported if key == "app.supported_languages"
                                            else "Not supported: %s" if key.startswith("language.language_not_supported.") else default)
    holder._xparams = types.SimpleNamespace(get=lambda key, default=None: "en")
    holder.state = types.SimpleNamespace(set=lambda key, value: events.append(("state", key, value)))
    holder._unmute_microphone_if_needed = lambda: events.append(("unmute",))
    holder.close_nicely_callback = lambda avoid_final_exit: events.append(("close", avoid_final_exit))
    holder.interaction = types.SimpleNamespace(
        set_idle_mode_off=lambda: events.append(("idle_off",)),
        wait_for_foreground_display_queue_to_empty=lambda: None,
        wait_for_busy_foreground_display_to_idle=lambda: None,
        show_arbitrary_text_on_foreground_while_speaking=lambda icon, text, font_size: events.append(("shown", text)))
    holder._get_canvas = lambda: types.SimpleNamespace(FONT_SIZE_BIG=40)
    return holder


class NameTests(unittest.TestCase):

    def test_the_reaction_uses_the_name_of_the_tool(self):
        reactions = read_file(os.path.join(REPO, SOURCE))
        tool = re.search(r"def (change\w*language)\(", read_file(os.path.join(REPO, "pitxu/lib/command/system/language.py"))).group(1)
        self.assertIn(f'LANGUAGE_TOOL = "{tool}"', reactions)
        self.assertIn("function_name == self.LANGUAGE_TOOL", reactions)

    def test_the_tool_runs_on_main_for_the_clients_and_they_do_not_react_to_it(self):
        # Blocked it would not run at all; reacted to by the Client it would restart the Client and not Main.
        manager = read_file(os.path.join(REPO, "pitxu/lib/chatbot/chatbot_session_manager.py"))
        blocked = manager[manager.index("DEFAULT_REMOTE_BLOCKED_TOOLS = ("):]
        self.assertNotIn("change_system_language", blocked[:blocked.index(")")])
        self.assertIn('MAIN_TOOLS_WITHOUT_CLIENT_REACTION = ("change_system_language",)', manager)
        dist = read_file(os.path.join(REPO, "config/main.yaml.dist"))
        self.assertNotRegex(dist[dist.index("  blocked_tools:"):].split("\n\n")[0], r"(?m)^\s*-\s*change_system_language\s*$")


class PendingRequestTests(unittest.TestCase):
    """ The chatbot called another tool (a memory entry) after the language one: the last call is not the language change. """

    def react(self, requested, current="en", apply_result=True):
        from pitxu.lib.objects.chatbot_response import ChatbotResponse
        from pitxu.lib.tooling.language_request import LanguageChangeRequest
        from pitxu.lib.tooling.pending_requests import PendingRequests
        LanguageChangeRequest.clear()
        if requested is not None:
            LanguageChangeRequest.set(requested)
        from pitxu.lib.utils.text import Text
        holder = methods_of(SOURCE, ["react_on_answer", "_react_on_power_request", "_show_answer_tables"], {
            "plan_tool_calls": plan_tool_calls, "ChatbotResponse": ChatbotResponse, "LanguageChangeRequest": LanguageChangeRequest, "PendingRequests": PendingRequests, "Text": Text,
            "full_stack": lambda: ""})()
        holder.applied, holder.reacted = [], []
        holder._xlog = Log()
        holder._xconfig = types.SimpleNamespace(get=lambda key, default=None: ["ca", "es", "en", "de"] if key == "app.supported_languages" else default)
        holder._xparams = types.SimpleNamespace(get=lambda key, default=None: current if key == "language" else default)
        holder._closed_by_a_reaction = False
        holder.interaction = types.SimpleNamespace(
            reset_animation_requested=lambda: None, get_animation_requested=lambda: None,
            show_arbitrary_text_on_foreground_while_speaking=lambda **kwargs: holder.reacted.append("text"))
        holder._apply_language_change = lambda language: (holder.applied.append(language), apply_result)[1]
        holder.show_emotion = lambda label: holder.reacted.append("emotion")
        response = ChatbotResponse.from_dict({"text": "Done.", "emotion": "smile", "function_call_history": []})
        holder.returned = holder.react_on_answer(response)
        holder.response = response
        return holder

    def test_the_language_that_the_tool_accepted_is_applied_and_nothing_else_is_reacted_to(self):
        holder = self.react("ca")
        self.assertEqual(holder.applied, ["ca"])
        self.assertEqual(holder.reacted, [])
        self.assertIs(holder.returned, holder.response)

    def test_without_a_request_the_answer_is_reacted_to_as_usual(self):
        holder = self.react(None)
        self.assertEqual(holder.applied, [])
        self.assertEqual(holder.reacted, ["text", "emotion"])

    def test_the_language_it_already_has_or_an_unsupported_one_is_not_applied(self):
        for requested in ("en", "xx"):
            holder = self.react(requested)
            self.assertEqual(holder.applied, [], requested)
            self.assertEqual(holder.reacted, ["text", "emotion"], requested)

    def test_if_it_could_not_be_applied_the_answer_goes_on_as_usual(self):
        holder = self.react("ca", apply_result=False)
        self.assertEqual(holder.applied, ["ca"])
        self.assertEqual(holder.reacted, ["text", "emotion"])


class RequestHolderTests(unittest.TestCase):

    def test_the_tool_leaves_the_request_only_when_it_accepted_the_language(self):
        from pitxu.lib.tooling.language_request import LanguageChangeRequest
        holder = methods_of("pitxu/lib/command/system/language.py", ["change_system_language", "_map_language_spoken_to_code"],
                            {"LanguageChangeRequest": LanguageChangeRequest})()
        holder._xlog = Log()
        values = {"language.languages_per_language": {"en": {"ca": ["catalan"], "xx": ["klingon"]}},
                  "language.language_codes_per_language": {}, "app.supported_languages": ["ca", "es", "en", "de"]}
        holder._xconfig = types.SimpleNamespace(get=lambda key, default=None: values.get(key, default))
        LanguageChangeRequest.clear()
        self.assertEqual(holder.change_system_language("Catalan"), "ca")
        self.assertEqual(LanguageChangeRequest.take(), "ca")
        self.assertFalse(holder.change_system_language("Klingon"))     # mapped, but not supported
        self.assertFalse(holder.change_system_language("Elvish"))      # not even mapped
        self.assertIsNone(LanguageChangeRequest.take())


class NoticeTests(unittest.TestCase):

    def test_the_notice_exists_in_every_supported_language_in_the_dist(self):
        dist = read_file(os.path.join(REPO, "config/language.yaml.dist"))
        block = dist[dist.index("    language:\n      ca:"):]
        block = block[:block.index("  general_error:")]
        for code in ("ca", "es", "en", "de"):
            self.assertRegex(block, rf'(?m)^      {code}: ".+"$')


class ChangeTests(unittest.TestCase):

    def test_a_supported_language_is_saved_then_the_service_restarts(self):
        holder = make()
        holder.handle_language_change_request(Pair("change_system_language", "de"))
        kinds = [e[0] for e in holder.events]
        # The user hears what is about to happen before everything is closed.
        self.assertEqual(kinds, ["state", "unmute", "notice", "close", "call"])
        self.assertEqual(holder.events[0], ("state", "language", "de"))
        self.assertEqual(holder.events[2], ("notice", "language"))
        self.assertEqual(holder.events[3], ("close", True))
        self.assertIn("systemctl restart pitxu", holder.events[4][1])

    def test_it_marks_that_the_reaction_closed_the_application(self):
        # react_on_answer then leaves the animation alone, and Main does not wait for the closed displays or speak.
        holder = make()
        self.assertFalse(getattr(holder, "_closed_by_a_reaction", False))
        holder.handle_language_change_request(Pair("change_system_language", "de"))
        self.assertTrue(holder._closed_by_a_reaction)

    def test_a_refused_change_does_not_mark_it(self):
        holder = make()
        holder.handle_language_change_request(Pair("change_system_language", False))
        self.assertFalse(getattr(holder, "_closed_by_a_reaction", False))

    def test_main_does_not_wait_nor_speak_after_a_reaction_closed_it(self):
        main = read_file(os.path.join(REPO, "pitxu/main.py"))
        # Before the waits of the answer, and in the caller before delivering it.
        self.assertLess(main.index("The application was closed by a reaction"), main.index("Finally, this is the answer string"))
        self.assertIn("answer = await self.chatbot_request_for_answer(question)\n                if not self._is_pitxu_active:", main)
        reactions = read_file(os.path.join(REPO, SOURCE))
        for handler in ("handle_shutdown_request", "handle_reboot_request", "handle_restart_request", "_apply_language_change"):
            body = reactions[reactions.index(f"def {handler}"):]
            body = body[:body.index("\n    def ", 10)]
            self.assertLess(body.index("_closed_by_a_reaction = True"), body.index("close_nicely_callback"), handler)

    def test_it_never_raises_a_system_exit(self):
        # Outside the main thread a SystemExit only ends that thread: the process would stay up, closed and deaf.
        holder = make()
        holder.handle_language_change_request(Pair("change_system_language", "ca"))

    def test_a_language_that_could_not_be_mapped_changes_nothing(self):
        holder = make()
        holder.handle_language_change_request(Pair("change_system_language", False))
        self.assertEqual([e[0] for e in holder.events], ["unmute"])

    def test_an_error_text_is_shown_and_nothing_restarts(self):
        holder = make()
        holder.handle_language_change_request(Pair("change_system_language", "Error: boom"))
        kinds = [e[0] for e in holder.events]
        self.assertIn("shown", kinds)
        self.assertNotIn("call", kinds)
        self.assertNotIn("close", kinds)
        self.assertNotIn("state", kinds)

    def test_a_failure_while_closing_does_not_restart(self):
        holder = make()
        def broken(avoid_final_exit): raise RuntimeError("closing failed")
        holder.close_nicely_callback = broken
        holder.handle_language_change_request(Pair("change_system_language", "es"))
        self.assertNotIn("call", [e[0] for e in holder.events])
        self.assertEqual(holder.events[-1], ("unmute",))


if __name__ == "__main__":
    unittest.main()
