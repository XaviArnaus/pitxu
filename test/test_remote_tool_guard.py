"""The tools that act on Main's device do not run while a Client has the turn (remote.blocked_tools)."""
import asyncio
import functools
import inspect
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

from pitxu.lib.tooling.remote_tools import RemoteToolBroker, route_tool
from pitxu.lib.tooling.tool_context import TurnContext, turn_context

SOURCE = "pitxu/lib/chatbot/chatbot_session_manager.py"
NAMES = ["set_remote_turn_guard", "_blocked_remote_tool_names", "_guard_tool"]


class Log:
    def __init__(self): self.warnings = []
    def warning(self, message): self.warnings.append(message)


class Config:
    def __init__(self, **values): self.values = values
    def get(self, key, default=None): return self.values.get(key, default)


def make_manager(**config):
    manager = methods_of(SOURCE, NAMES, {"functools": functools, "inspect": inspect})()
    manager._xlog, manager._xconfig = Log(), Config(**config)
    manager._remote_turn_active = None
    manager.BLOCKED_TOOL_ANSWER = "Error: this action is not available from this device."
    manager.DEFAULT_REMOTE_BLOCKED_TOOLS = ("set_volume",)
    return manager


class Device:
    def __init__(self): self.calls = []

    def set_volume(self, volume: int) -> int:
        '''
        Set the volume.

        Args:
            volume (int): The level, 0-100
        '''
        self.calls.append(volume)
        return volume

    async def turn_off(self) -> str:
        '''Turn off the screen.'''
        self.calls.append("off")
        return "off"


class GuardTests(unittest.TestCase):

    def test_a_tool_runs_when_no_client_has_the_turn(self):
        manager, device = make_manager(), Device()
        manager.set_remote_turn_guard(lambda: False)
        guarded = manager._guard_tool(device.set_volume)
        self.assertEqual(guarded(40), 40)
        self.assertEqual(guarded(volume=50), 50)
        self.assertEqual(device.calls, [40, 50])

    def test_a_tool_does_not_run_while_a_client_has_the_turn(self):
        manager, device = make_manager(), Device()
        manager.set_remote_turn_guard(lambda: True)
        self.assertEqual(manager._guard_tool(device.set_volume)(40), manager.BLOCKED_TOOL_ANSWER)
        self.assertEqual(device.calls, [])
        self.assertEqual(len(manager._xlog.warnings), 1)

    def test_it_is_asked_every_time_not_when_the_tools_are_registered(self):
        manager, device, state = make_manager(), Device(), {"remote": False}
        guarded = manager._guard_tool(device.set_volume)
        manager.set_remote_turn_guard(lambda: state["remote"])   # Main sets it after the tools exist
        self.assertEqual(guarded(10), 10)
        state["remote"] = True
        self.assertEqual(guarded(20), manager.BLOCKED_TOOL_ANSWER)
        state["remote"] = False
        self.assertEqual(guarded(30), 30)
        self.assertEqual(device.calls, [10, 30])

    def test_without_a_guard_nothing_is_blocked(self):
        manager, device = make_manager(), Device()
        self.assertEqual(manager._guard_tool(device.set_volume)(5), 5)

    def test_a_guard_that_fails_blocks(self):
        manager, device = make_manager(), Device()
        def broken(): raise RuntimeError("boom")
        manager.set_remote_turn_guard(broken)
        self.assertEqual(manager._guard_tool(device.set_volume)(5), manager.BLOCKED_TOOL_ANSWER)
        self.assertEqual(device.calls, [])

    def test_the_model_sees_the_same_tool(self):
        """ The SDK builds the declaration from the name, the signature and the docstring. """
        manager, device = make_manager(), Device()
        guarded = manager._guard_tool(device.set_volume)
        self.assertEqual(guarded.__name__, "set_volume")
        self.assertEqual(guarded.__doc__, device.set_volume.__doc__)
        self.assertEqual(str(inspect.signature(guarded)), str(inspect.signature(device.set_volume)))
        self.assertEqual(guarded.__annotations__, device.set_volume.__annotations__)

    def test_an_async_tool_stays_async(self):
        manager, device = make_manager(), Device()
        guarded = manager._guard_tool(device.turn_off)
        self.assertTrue(inspect.iscoroutinefunction(guarded))
        manager.set_remote_turn_guard(lambda: False)
        self.assertEqual(asyncio.run(guarded()), "off")
        manager.set_remote_turn_guard(lambda: True)
        self.assertEqual(asyncio.run(guarded()), manager.BLOCKED_TOOL_ANSWER)
        self.assertEqual(device.calls, ["off"])


class ConfigTests(unittest.TestCase):

    def test_without_the_key_the_default_list_is_used(self):
        self.assertEqual(make_manager()._blocked_remote_tool_names(), {"set_volume"})

    def test_a_key_with_no_value_is_the_same_as_no_key(self):
        # `blocked_tools:` with its list commented out is None in the YAML: the defaults apply. Only `[]` blocks nothing.
        self.assertEqual(make_manager(**{"remote.blocked_tools": None})._blocked_remote_tool_names(), {"set_volume"})

    def test_the_config_replaces_the_list(self):
        self.assertEqual(make_manager(**{"remote.blocked_tools": ["a", "b"]})._blocked_remote_tool_names(), {"a", "b"})

    def test_an_empty_list_blocks_nothing(self):
        self.assertEqual(make_manager(**{"remote.blocked_tools": []})._blocked_remote_tool_names(), set())

    def test_the_default_list_names_real_tools_and_matches_the_dist(self):
        source = read_file(os.path.join(REPO, SOURCE))
        block = source[source.index("DEFAULT_REMOTE_BLOCKED_TOOLS = ("):]
        defaults = re.findall(r'"(\w+)"', block[:block.index(")")])
        self.assertTrue(defaults)
        # The list in the dist file may be commented out (then the defaults apply): the names must be the same either way.
        dist_text = read_file(os.path.join(REPO, "config/main.yaml.dist"))
        dist_text = dist_text[dist_text.index("  blocked_tools:"):]
        dist = re.findall(r"^\s*#?\s*-\s*(\w+)\s*$", dist_text.split("\n\n")[0], re.MULTILINE)
        self.assertEqual(sorted(defaults), sorted(dist))
        # Every one is a tool that a command offers, so a typo cannot leave the device unprotected.
        commands = "".join(read_file(os.path.join(REPO, "pitxu/lib/command/system", name))
                           for name in ("volume.py", "power_management.py", "language.py"))
        for name in defaults:
            self.assertIn(f"def {name}(", commands, name)
            self.assertIn(f"self.{name}", commands, name)


class WiringTests(unittest.TestCase):

    def test_the_tools_are_guarded_when_they_are_registered(self):
        source = read_file(os.path.join(REPO, SOURCE))
        part = source[source.index("async def initialize_tooling"):]
        self.assertIn("self._place_tool(tool, blocked_names, device_names)", part)

    def test_the_callbacks_keep_their_function_names(self):
        # get_function_names() reads the definition of the command, not the guarded tools: the callbacks still map.
        source = read_file(os.path.join(REPO, SOURCE))
        self.assertIn("client.get_function_names()", source)

    def test_main_gives_the_guard_before_the_session_starts(self):
        main = read_file(os.path.join(REPO, "pitxu/main.py"))
        part = main[main.index("async def _initialize_chatbot_session_manager"):]
        self.assertLess(part.index("set_remote_turn_guard(self._remote_turn_active)"), part.index("start_session()"))

    def test_main_gives_the_same_broker_to_the_session_and_to_the_turns(self):
        main = read_file(os.path.join(REPO, "pitxu/main.py"))
        part = main[main.index("async def _initialize_chatbot_session_manager"):]
        self.assertLess(part.index("set_tool_broker(self._get_tool_broker())"), part.index("start_session()"))
        self.assertIn("broker=self._get_tool_broker()", main)


class PlacementTests(unittest.TestCase):
    """ `remote.device_tools`: the tools that run on the device that has the turn. """

    def make(self, broker=True, **config):
        namespace = {"functools": functools, "inspect": inspect, "route_tool": route_tool}
        manager = methods_of(SOURCE, NAMES + ["set_tool_broker", "_device_tool_names", "_place_tool"], namespace)()
        manager._xlog, manager._xconfig = Log(), Config(**config)
        manager._remote_turn_active = None
        manager._tool_broker = RemoteToolBroker(timeout_seconds=1) if broker else None
        manager.BLOCKED_TOOL_ANSWER = "Error: this action is not available from this device."
        manager.DEFAULT_REMOTE_BLOCKED_TOOLS = ()
        return manager

    def test_no_device_tools_by_default(self):
        self.assertEqual(self.make()._device_tool_names(), set())
        self.assertEqual(self.make(**{"remote.device_tools": None})._device_tool_names(), set())
        self.assertEqual(self.make(**{"remote.device_tools": ["a"]})._device_tool_names(), {"a"})

    def test_a_tool_that_is_not_listed_is_left_as_it_is(self):
        manager, device = self.make(), Device()
        self.assertEqual(manager._place_tool(device.set_volume, set(), set()), device.set_volume)

    def test_a_blocked_tool_is_guarded(self):
        manager, device = self.make(), Device()
        manager.set_remote_turn_guard(lambda: True)
        placed = manager._place_tool(device.set_volume, {"set_volume"}, set())
        self.assertEqual(placed(1), manager.BLOCKED_TOOL_ANSWER)

    def test_a_device_tool_runs_here_in_a_local_turn(self):
        manager, device = self.make(), Device()
        placed = manager._place_tool(device.set_volume, set(), {"set_volume"})
        self.assertTrue(inspect.iscoroutinefunction(placed))
        self.assertEqual(asyncio.run(placed(40)), 40)
        self.assertEqual(device.calls, [40])

    def test_a_device_tool_is_not_run_here_while_a_client_without_it_has_the_turn(self):
        manager, device = self.make(), Device()
        placed = manager._place_tool(device.set_volume, set(), {"set_volume"})
        with turn_context(TurnContext(client_id="zero-1", turn_id="t1")):
            self.assertEqual(asyncio.run(placed(40)), manager.BLOCKED_TOOL_ANSWER)
        self.assertEqual(device.calls, [])

    def test_the_model_sees_the_same_tool_when_routed(self):
        manager, device = self.make(), Device()
        placed = manager._place_tool(device.set_volume, set(), {"set_volume"})
        self.assertEqual(placed.__name__, "set_volume")
        self.assertEqual(placed.__doc__, device.set_volume.__doc__)
        self.assertEqual(str(inspect.signature(placed)), str(inspect.signature(device.set_volume)))

    def test_without_a_broker_a_device_tool_is_guarded_and_never_touches_main_for_a_client(self):
        manager, device = self.make(broker=False), Device()
        manager.set_remote_turn_guard(lambda: True)
        placed = manager._place_tool(device.set_volume, set(), {"set_volume"})
        self.assertEqual(placed(1), manager.BLOCKED_TOOL_ANSWER)
        manager.set_remote_turn_guard(lambda: False)
        self.assertEqual(placed(2), 2)


if __name__ == "__main__":
    unittest.main()
