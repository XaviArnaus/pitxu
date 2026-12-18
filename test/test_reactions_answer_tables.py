"""The Markdown tables of a plain answer go full screen (the small text area flattens them), and the rest of the text is only spoken."""
import logging
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

from pitxu.lib.tooling.tool_roles import plan_tool_calls

from pitxu.lib.objects.chatbot_response import ChatbotResponse
from pitxu.lib.utils.text import Text
from pitxu.lib.tooling.language_request import LanguageChangeRequest
from pitxu.lib.tooling.pending_requests import PendingRequests

Base = methods_of("pitxu/lib/interaction/reactions.py", ["react_on_answer", "_react_on_power_request", "_show_answer_tables"],
                  {"plan_tool_calls": plan_tool_calls, "ChatbotResponse": ChatbotResponse, "Text": Text, "full_stack": lambda: "",
                   "LanguageChangeRequest": LanguageChangeRequest, "PendingRequests": PendingRequests})

TABLE = "| Aspect | A | B |\n| :--- | :--- | :--- |\n| Body | SUV | Sedan |\n| Focus | Practicality | Luxury |"
ANSWER = "A is practical, B is luxurious.\n" + TABLE


class Config:
    def __init__(self, values): self.values = values
    def get(self, key, default=None): return self.values.get(key, default)


class Interaction:
    def __init__(self): self.texts, self.blocks, self.animation = [], [], None
    def reset_animation_requested(self): pass
    def get_animation_requested(self): return self.animation
    def show_arbitrary_text_on_foreground_while_speaking(self, **kwargs): self.texts.append(kwargs)
    def show_text_block_on_foreground_while_speaking(self, **kwargs): self.blocks.append(kwargs)


class Reactions(Base):
    _closed_by_a_reaction = False

    def __init__(self, config):
        self._xconfig, self._xlog, self.interaction, self.emotions = Config(config), logging.getLogger("t"), Interaction(), []

    def react_on_function_call(self, pair, text=None): return False
    def show_emotion(self, label): self.emotions.append(label)


def answer(text):
    return ChatbotResponse.from_dict({"text": text, "emotion": "none", "function_call_history": []})


class SplitTablesTests(unittest.TestCase):

    def test_the_tables_are_taken_out_of_the_text(self):
        rest, tables = Text.split_tables(ANSWER)
        self.assertEqual(rest, "A is practical, B is luxurious.")
        self.assertEqual(tables, TABLE)

    def test_no_table_leaves_the_text_untouched(self):
        self.assertEqual(Text.split_tables("Just a sentence.\n- one\n- two"), ("Just a sentence.\n- one\n- two", ""))
        self.assertEqual(Text.split_tables(""), ("", ""))
        self.assertEqual(Text.split_tables(None), ("", ""))

    def test_two_tables_are_kept_apart(self):
        _, tables = Text.split_tables("| a | b |\n| - | - |\ntext\n| c | d |")
        self.assertEqual(tables, "| a | b |\n| - | - |\n\n| c | d |")

    def test_pipes_inside_a_code_block_are_not_a_table(self):
        text = "Look:\n```\n| a | b |\n```"
        self.assertEqual(Text.split_tables(text), (text, ""))


class AnswerTablesTests(unittest.TestCase):

    def test_a_table_goes_full_screen_and_the_text_area_is_left_alone(self):
        reactions = Reactions({})
        returned = reactions.react_on_answer(answer(ANSWER))
        self.assertEqual(reactions.interaction.blocks, [{"text": TABLE}])
        self.assertEqual(reactions.interaction.texts, [])
        self.assertEqual(reactions.emotions, ["none"])
        self.assertEqual(returned.text, ANSWER)                   # what is said is not touched

    def test_without_a_table_the_text_is_shown_as_usual(self):
        reactions = Reactions({})
        reactions.react_on_answer(answer("It is **ten**."))
        self.assertEqual(reactions.interaction.blocks, [])
        self.assertEqual([t["text"] for t in reactions.interaction.texts], ["It is ten."])

    def test_with_the_markdown_renderer_off_the_table_is_shown_as_lines(self):
        reactions = Reactions({"canvas.markdown.enabled": False})
        reactions.react_on_answer(answer(ANSWER))
        self.assertEqual(reactions.interaction.blocks, [])
        self.assertEqual(len(reactions.interaction.texts), 1)

    def test_with_the_answer_text_turned_off_nothing_is_shown(self):
        reactions = Reactions({"displays.show_answer_text": False})
        reactions.react_on_answer(answer(ANSWER))
        self.assertEqual(reactions.interaction.blocks, [])
        self.assertEqual(reactions.interaction.texts, [])


if __name__ == "__main__":
    unittest.main()
