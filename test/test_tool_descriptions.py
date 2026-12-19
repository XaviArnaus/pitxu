"""The descriptions of the tools are what the model reads to choose and name them: every tool has one, and the ones that were
confused for another name say their own (no imports: the source is read)."""
import ast
import glob
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

# The tools that a model invented a name for, or that are easily taken for another one: their description starts with their name.
NAMED_IN_DESCRIPTION = [
    "get_memory_entries_by_keywords", "generate_code", "set_items_done", "restore_removed", "restart_application",
    "get_latitude_and_longitude_from_location", "get_latitude_and_longitude_from_address",
    "get_local_system_speaker_volume_level", "set_local_system_speaker_volume_level",
    "get_local_system_speaker_mute_status", "set_local_system_speaker_mute_status",
    "get_local_system_microphone_volume_level", "set_local_system_microphone_volume_level",
    "get_local_system_microphone_mute_status", "set_local_system_microphone_mute_status",
    "get_log_metrics_between_datetime",
]


def tools() -> dict[str, tuple[str, str | None]]:
    """ {tool name: (file, its description)} of every method that a get_tool_definition() returns. """
    found = {}
    for path in sorted(glob.glob(os.path.join(REPO, "pitxu/lib/command/**/*.py"), recursive=True)):
        tree = ast.parse(read_file(path))
        for cls in [node for node in tree.body if isinstance(node, ast.ClassDef)]:
            methods = {node.name: node for node in cls.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
            definition = methods.get("get_tool_definition")
            if definition is None:
                continue
            for node in ast.walk(definition):
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "self" \
                        and node.attr in methods and node.attr != "get_tool_definition":
                    found[node.attr] = (os.path.relpath(path, REPO), ast.get_docstring(methods[node.attr]))
    return found


TOOLS = tools()


class ToolDescriptionTests(unittest.TestCase):

    def test_there_are_tools(self):
        self.assertGreater(len(TOOLS), 40)

    def test_every_tool_has_a_description(self):
        # An f-string as the first statement is not a docstring: the model would get a tool with no description at all.
        missing = [f"{name} ({path})" for name, (path, doc) in TOOLS.items() if not doc or not doc.strip()]
        self.assertEqual(missing, [])

    def test_the_tools_that_were_confused_say_their_own_name(self):
        for name in NAMED_IN_DESCRIPTION:
            self.assertIn(name, TOOLS, f"{name} is not a tool any more: update this list")
            first_line = TOOLS[name][1].strip().splitlines()[0]
            self.assertTrue(first_line.startswith(f"`{name}`:"), f"{name}: {first_line[:80]}")

    def test_the_old_names_are_gone(self):
        for old in ("get_memory_entries_by_summary", "get_generate_code", "check_items", "restore", "restart_system"):
            self.assertNotIn(old, TOOLS)


if __name__ == "__main__":
    unittest.main()
