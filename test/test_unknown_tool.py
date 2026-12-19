"""The model asks for a tool that does not exist: it is answered right away, with no retry that costs the tokens again (no network)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

SOURCE = os.path.join(REPO, "pitxu/lib/chatbot/gemini_chatbot.py")


def unknown_tool_name(error):
    return methods_of("pitxu/lib/chatbot/gemini_chatbot.py", ["_unknown_tool_name"], {}).__dict__["_unknown_tool_name"].__func__(error)


def raised_in(filename: str, error: Exception) -> Exception:
    """ The error as it would come out of a function of a file with that path. """
    namespace = {}
    exec(compile("def fail(error):\n    raise error\n", filename, "exec"), namespace)
    try:
        namespace["fail"](error)
    except Exception as caught:
        return caught


class UnknownToolNameTests(unittest.TestCase):

    def test_a_key_error_of_the_function_map_of_the_sdk_is_the_name_of_the_tool(self):
        error = raised_in("/venv/lib/python3.13/site-packages/google/genai/_extra_utils.py", KeyError("get_memory_entries_by_x"))
        self.assertEqual(unknown_tool_name(error), "get_memory_entries_by_x")

    def test_a_key_error_of_our_own_code_is_not(self):
        error = raised_in("/home/xavier/pitxu/pitxu/main.py", KeyError("anything"))
        self.assertIsNone(unknown_tool_name(error))

    def test_other_errors_are_not(self):
        error = raised_in("/venv/lib/python3.13/site-packages/google/genai/_extra_utils.py", ValueError("x"))
        self.assertIsNone(unknown_tool_name(error))

    def test_a_key_error_that_was_never_raised_has_no_traceback(self):
        self.assertIsNone(unknown_tool_name(KeyError("x")))


class WiringTests(unittest.TestCase):

    def setUp(self):
        self.source = read_file(SOURCE)
        self.handler = self.source[self.source.index("unknown_tool = self._unknown_tool_name(e)"):]

    def test_it_does_not_retry(self):
        self.assertIn("retries = max_retries if unknown_tool is not None else retries + 1", self.handler)

    def test_it_answers_with_the_message_of_no_answer_and_not_with_the_key_error(self):
        branch = self.handler[:self.handler.index("else:")]
        self.assertIn("language.empty_answer.", branch)
        self.assertNotIn("str(e)", branch.split("outcome =")[1])

    def test_the_other_errors_keep_the_general_error_and_the_retry(self):
        other = self.handler[self.handler.index("else:"):]
        self.assertIn("language.general_error.", other)


if __name__ == "__main__":
    unittest.main()
