"""The system instruction of the Google Search and Maps calls comes from `chatbot.search_instruction` / `chatbot.maps_instruction`."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

LANGUAGES = ["ca", "es", "en", "de"]


class Config:
    def __init__(self, values): self.values = values
    def get(self, key, default=None): return self.values.get(key, default)


class Params:
    def __init__(self, language): self.language = language
    def get(self, key, default=None): return self.language if key == "language" else default


def tool(name: str, config: dict, language: str = "en"):
    """The class of the tool with only what `_get_instruction` needs: its constants and the method."""
    path, class_name = {
        "search": ("pitxu/lib/command/google/search.py", "GoogleSearch"),
        "maps": ("pitxu/lib/command/google/maps.py", "GoogleMaps"),
    }[name]
    import ast
    tree = ast.parse(read_file(os.path.join(REPO, path)))
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == class_name)
    defaults = next(n for n in cls.body if isinstance(n, ast.Assign) and n.targets[0].id == "DEFAULT_INSTRUCTIONS")
    Base = methods_of(path, ["_get_instruction"], {})
    instance = type("Tool", (Base,), {"DEFAULT_INSTRUCTIONS": ast.literal_eval(defaults.value)})()
    instance._xconfig, instance._xparams = Config(config), Params(language)
    return instance


class GoogleToolsInstructionTests(unittest.TestCase):

    def test_the_configured_instruction_wins(self):
        self.assertEqual(tool("search", {"chatbot.search_instruction.en": "  Short.  "})._get_instruction(), "Short.")
        self.assertEqual(tool("maps", {"chatbot.maps_instruction.ca": "Curt."}, "ca")._get_instruction(), "Curt.")

    def test_without_it_the_built_in_one_is_used_in_every_language(self):
        for name in ["search", "maps"]:
            for language in LANGUAGES:
                self.assertTrue(tool(name, {}, language)._get_instruction())

    def test_another_language_in_the_config_does_not_leak(self):
        instance = tool("search", {"chatbot.search_instruction.de": "Kurz."}, "en")
        self.assertIn("Google Search", instance._get_instruction())
        self.assertNotEqual(instance._get_instruction(), "Kurz.")

    def test_the_dist_has_both_instructions_in_every_language(self):
        chatbot = read_yaml(os.path.join(REPO, "config/chatbot.yaml.dist"))["chatbot"]
        for key in ["search_instruction", "maps_instruction"]:
            self.assertEqual(sorted(chatbot[key]), sorted(LANGUAGES))
            for language in LANGUAGES:
                self.assertTrue(chatbot[key][language].strip())
        # The user has no keyboard: Maps never asks for coordinates.
        for language in LANGUAGES:
            self.assertNotIn("ask the user for the geographic coordinates", chatbot["maps_instruction"][language])


if __name__ == "__main__":
    unittest.main()
