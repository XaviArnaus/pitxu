"""The models of the chatbot, and their order (main first, then the fallback), come from `chatbot.models` in the config."""
import ast
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

PATH = "pitxu/lib/chatbot/gemini_chatbot.py"


class Config:
    def __init__(self, values): self.values = values
    def get(self, key, default=None): return self.values.get(key, default)


def constants() -> dict:
    tree = ast.parse(read_file(os.path.join(REPO, PATH)))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "GeminiChatbot")
    return {n.targets[0].id: ast.literal_eval(n.value) for n in cls.body
            if isinstance(n, ast.Assign) and n.targets[0].id in ("DEFAULT_MODELS", "DEFAULT_MODEL_MAIN")}


def chatbot(config: dict):
    Base = methods_of(PATH, ["_load_models"], {})
    instance = type("Chatbot", (Base,), constants())()
    instance._xconfig = Config(config)
    return instance


class ChatbotModelsTests(unittest.TestCase):

    def test_the_order_of_the_config_is_the_order_of_preference(self):
        self.assertEqual(chatbot({"chatbot.models": ["b", "a", "c"]})._load_models(), ["b", "a", "c"])

    def test_names_that_repeat_or_are_empty_are_used_once(self):
        self.assertEqual(chatbot({"chatbot.models": ["a", " a ", "", None, "b", "a"]})._load_models(), ["a", "b"])

    def test_a_single_name_is_accepted(self):
        self.assertEqual(chatbot({"chatbot.models": "only-one"})._load_models(), ["only-one"])

    def test_an_old_config_keeps_working_with_the_old_model_key_first(self):
        models = chatbot({"chatbot.model": "gemma-3-27b-it"})._load_models()
        self.assertEqual(models[0], "gemma-3-27b-it")
        self.assertEqual(sorted(models), sorted(constants()["DEFAULT_MODELS"]))
        self.assertEqual(len(models), len(set(models)))

    def test_an_old_model_that_was_not_in_the_built_in_list_is_now_used(self):
        models = chatbot({"chatbot.model": "a-new-model"})._load_models()
        self.assertEqual(models[0], "a-new-model")
        self.assertEqual(models[1:], constants()["DEFAULT_MODELS"])

    def test_no_config_at_all_uses_the_built_in_main_model(self):
        self.assertEqual(chatbot({})._load_models()[0], constants()["DEFAULT_MODEL_MAIN"])

    def test_an_empty_list_with_nothing_to_use_is_an_error_only_if_everything_is_empty(self):
        with self.assertRaises(RuntimeError):
            chatbot({"chatbot.models": [""]})._load_models()
        self.assertTrue(chatbot({"chatbot.models": []})._load_models())     # empty list: as if it was not there

    def test_the_fallback_goes_through_the_whole_list_and_starts_again(self):
        from collections import Counter
        Base = methods_of(PATH, ["pick_new_model", "discard_current_model"], {"Counter": Counter})
        bot = type("Chatbot", (Base,), {})()
        bot.MODELS, bot.MODEL_MAIN, bot._used_models, bot.MODEL = ["a", "b", "c"], "a", [], None
        used = []
        for _ in range(7):
            bot.MODEL = bot.pick_new_model()          # the start, and then every time the quota of the current one runs out
            used.append(bot.MODEL)
            bot.discard_current_model()
        self.assertEqual(used, ["a", "b", "c", "a", "b", "c", "a"])

    def test_the_dist_lists_the_models_with_the_main_one_first(self):
        chatbot_config = read_yaml(os.path.join(REPO, "config/chatbot.yaml.dist"))["chatbot"]
        self.assertIsInstance(chatbot_config["models"], list)
        self.assertTrue(all(isinstance(model, str) and model.strip() for model in chatbot_config["models"]))
        self.assertEqual(len(chatbot_config["models"]), len(set(chatbot_config["models"])))
        self.assertNotIn("model", chatbot_config)


if __name__ == "__main__":
    unittest.main()
