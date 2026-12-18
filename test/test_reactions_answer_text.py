"""`displays.show_answer_text`: the plain answer is not written on the foreground display when it is turned off (the Zero)."""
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


class Config:
    def __init__(self, values): self.values = values
    def get(self, key, default=None): return self.values.get(key, default)


class Interaction:
    def __init__(self): self.texts, self.animation = [], None
    def reset_animation_requested(self): pass
    def get_animation_requested(self): return self.animation
    def show_arbitrary_text_on_foreground_while_speaking(self, **kwargs): self.texts.append(kwargs)


class Reactions(Base):
    _closed_by_a_reaction = False

    def __init__(self, config, handled=False):
        self._xconfig, self._xlog, self.interaction, self.handled, self.emotions = Config(config), logging.getLogger("t"), Interaction(), handled, []

    def react_on_function_call(self, pair, text=None): return self.handled
    def show_emotion(self, label): self.emotions.append(label)


def answer(text="It is **ten**."):
    return ChatbotResponse.from_dict({"text": text, "emotion": "smile", "function_call_history": []})


class AnswerTextTests(unittest.TestCase):

    def test_by_default_the_text_is_shown(self):
        reactions = Reactions({})
        reactions.react_on_answer(answer())
        self.assertEqual([t["text"] for t in reactions.interaction.texts], ["It is ten."])
        self.assertEqual(reactions.interaction.texts[0]["icon"], "🧠")

    def test_turned_off_it_is_not_shown_but_the_emotion_is(self):
        reactions = Reactions({"displays.show_answer_text": False})
        returned = reactions.react_on_answer(answer())
        self.assertEqual(reactions.interaction.texts, [])
        self.assertEqual(reactions.emotions, ["smile"])
        self.assertEqual(returned.text, "It is **ten**.")     # what is said is not touched

    def test_the_dist_documents_it_and_keeps_the_text_by_default(self):
        self.assertIs(read_yaml(os.path.join(REPO, "config/displays.yaml.dist"))["displays"]["show_answer_text"], True)


if __name__ == "__main__":
    unittest.main()
