"""
Delivering what the system says: how the answer is cleaned for the voice, said, and when the application has to exit.
It describes how Main behaves, so the code can move to the parent class that Main and the Client share without changing.
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

from pitxu.lib.utils.text import Text as PitxuText

import re


class Text(PitxuText):
    """ The emojis are removed by the pyxavi library, that the tests may have as a stand-in without it. """
    @staticmethod
    def remove_emojis(text: str) -> str:
        return re.sub(r" +", " ", re.sub(r"[\U0001F300-\U0001FAFF]", "", text))

METHODS = ["deliver_outcome"]


class FakeStopwatch:
    def __init__(self, calls): self.calls = calls
    def start(self, name): self.calls.append(("stopwatch", name)); return name
    def stop(self, started): return "0.1"


class FakeInteraction:
    def __init__(self, calls, chatbot_error=False): self.calls, self.error = calls, chatbot_error
    def say(self, text): self.calls.append(("say", text))
    def is_chatbot_error(self): return self.error
    def unset_chatbot_error(self): self.error = False; self.calls.append("error unset")


def app(chatbot_error=False, **config):
    holder = methods_of(MAIN_FILES, METHODS, {"Text": Text})()
    holder.calls = []
    holder._xconfig = cfg(tempfile.mkdtemp(), **{"language.text_replacements.en": {"Pitxu": "Pichu"}, **config})
    holder._xparams = Dictionary({"language": "en"})
    holder._xlog = Log()
    holder._interaction = FakeInteraction(holder.calls, chatbot_error)
    holder._stopwatch = FakeStopwatch(holder.calls)
    holder._answer_count = 0
    holder.reset_last_interaction_event_mark = lambda: holder.calls.append("mark")
    holder._before_saying = lambda: holder.calls.append("before saying")
    holder._after_saying = lambda: holder.calls.append("after saying")
    holder._text_has_exit_intention = lambda question: holder.calls.append(("exit asked", question)) or question == "bye"
    return holder


class AnswerTests(unittest.TestCase):

    def test_the_answer_is_cleaned_for_the_voice_and_said_between_the_two_hooks(self):
        holder = app()
        self.assertTrue(holder.deliver_outcome("hi", "Hello 😀 **Pitxu**!", exit_requested=False))
        self.assertEqual(holder.calls, [("stopwatch", "answer0"), "mark", "before saying", ("say", "Hello Pichu!"), "after saying"])

    def test_the_counter_goes_on_with_every_answer(self):
        holder = app()
        holder.deliver_outcome("a", "one", exit_requested=False)
        holder.deliver_outcome("b", "two", exit_requested=False)
        self.assertEqual(holder._answer_count, 2)
        self.assertIn(("stopwatch", "answer1"), holder.calls)

    def test_an_error_that_was_being_communicated_is_over_after_the_answer(self):
        holder = app(chatbot_error=True)
        holder.deliver_outcome("a", "one", exit_requested=False)
        self.assertEqual(holder.calls[-2:], ["after saying", "error unset"])

    def test_without_answer_nothing_is_said(self):
        for answer in (None, "", "   "):
            holder = app()
            self.assertTrue(holder.deliver_outcome("a", answer, exit_requested=False))
            self.assertEqual(holder.calls, [])
            self.assertEqual(holder._answer_count, 0)


class ExitTests(unittest.TestCase):

    def test_the_caller_decides_the_exit_and_the_text_is_not_analysed(self):
        holder = app()
        self.assertFalse(holder.deliver_outcome("hi", None, exit_requested=True))
        self.assertNotIn(("exit asked", "hi"), holder.calls)

    def test_the_exit_does_not_depend_on_having_an_answer_to_say(self):
        self.assertFalse(app().deliver_outcome("hi", "", exit_requested=True))

    def test_the_answer_is_said_before_the_exit(self):
        holder = app()
        self.assertFalse(holder.deliver_outcome("hi", "Goodbye", exit_requested=True))
        self.assertIn(("say", "Goodbye."), holder.calls)

    def test_without_the_decision_of_the_caller_the_text_is_analysed(self):
        holder = app()
        self.assertFalse(holder.deliver_outcome("bye", None))
        self.assertIn(("exit asked", "bye"), holder.calls)
        self.assertTrue(app().deliver_outcome("hello", None))


class HooksTests(unittest.TestCase):

    def test_main_keeps_the_latency_log_in_the_hooks_and_the_parent_owns_the_delivery(self):
        import ast
        def methods(path, name):
            tree = ast.parse(read_file(os.path.join(REPO, path)))
            cls = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == name][0]
            return {n.name for n in cls.body if isinstance(n, ast.FunctionDef)}
        self.assertTrue({"_before_saying", "_after_saying"} <= methods("pitxu/main.py", "Main"))
        self.assertIn("deliver_outcome", methods("pitxu/lib/core/base_main.py", "BaseMain"))
        self.assertNotIn("deliver_outcome", methods("pitxu/main.py", "Main"))


if __name__ == "__main__":
    unittest.main()
