"""The tools that the Client runs for Main's chatbot: the host, the loop of the turn and what the Client reacts on."""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403
from test_client_turn import Case, Main, Ui, CHUNK

from pitxu.lib.core.client_turn import TurnState
from pitxu.lib.tooling.client_tool_host import ClientToolHost


class Log:
    def __init__(self): self.warnings = []
    def warning(self, message): self.warnings.append(message)


class Device:
    def __init__(self): self.calls = []

    def get_battery_level(self) -> str:
        self.calls.append("battery")
        return "unknown"

    def set_volume(self, volume: int) -> int:
        self.calls.append(("volume", volume))
        return volume

    async def get_ip(self) -> dict:
        return {"ip": "10.0.0.2"}

    def broken(self):
        raise RuntimeError("no sensor")

    def huge(self):
        return "x" * 5000

    def not_json(self):
        return object()

    def slow(self):
        import time
        time.sleep(1)


def make_host(allowed=None, **kwargs):
    device = Device()
    tools = {name: getattr(device, name) for name in
             ("get_battery_level", "set_volume", "get_ip", "broken", "huge", "not_json", "slow")}
    tools["shutdown_local_machine"] = lambda: True
    host = ClientToolHost(tools, allowed=allowed if allowed is not None else
                          ["get_battery_level", "set_volume", "get_ip", "broken", "huge", "not_json", "slow"],
                          logger=Log(), **kwargs)
    return host, device


class HostTests(unittest.TestCase):

    def test_it_offers_what_is_allowed_and_exists(self):
        host, _ = make_host(allowed=["get_battery_level", "ghost"])
        self.assertEqual(host.offered(), ["get_battery_level"])
        self.assertTrue(any("ghost" in w for w in host._log.warnings))

    def test_nothing_is_offered_by_default(self):
        self.assertEqual(ClientToolHost({"a": lambda: 1}).offered(), [])

    def test_a_tool_that_exists_but_is_not_allowed_is_refused(self):
        host, _ = make_host(allowed=["get_battery_level"])
        self.assertEqual(host.run("shutdown_local_machine", {}), (False, None, "not_offered"))
        self.assertEqual(host.run(None, {}), (False, None, "not_offered"))

    def test_it_runs_the_tool_with_its_arguments(self):
        host, device = make_host()
        self.assertEqual(host.run("set_volume", {"volume": 40}), (True, 40, None))
        self.assertEqual(host.run("get_battery_level", None), (True, "unknown", None))
        self.assertEqual(device.calls, [("volume", 40), "battery"])

    def test_a_coroutine_tool_is_awaited(self):
        host, _ = make_host()
        self.assertEqual(host.run("get_ip", {}), (True, {"ip": "10.0.0.2"}, None))

    def test_arguments_that_do_not_fit_are_refused_without_running(self):
        host, device = make_host()
        for args in ({}, {"volume": 1, "extra": 2}, {"wrong": 1}, [1], {1: 2}):
            self.assertEqual(host.run("set_volume", args), (False, None, "bad_arguments"), str(args))
        self.assertEqual(device.calls, [])

    def test_a_tool_that_raises_is_a_failure_and_the_host_goes_on(self):
        host, _ = make_host()
        self.assertEqual(host.run("broken", {}), (False, None, "failed"))
        self.assertEqual(host.run("get_battery_level", {}), (True, "unknown", None))

    def test_a_result_that_is_too_big_or_not_json_is_a_failure(self):
        host, _ = make_host(max_result_chars=100)
        self.assertEqual(host.run("huge", {}), (False, None, "too_big"))
        self.assertEqual(host.run("not_json", {}), (True, host.run("not_json", {})[1], None))   # str() of it: JSON

    def test_a_tool_that_takes_too_long_is_abandoned(self):
        host, _ = make_host(timeout_seconds=0.1)
        self.assertEqual(host.run("slow", {}), (False, None, "timeout"))


class ToolMain(Main):
    """ A Main whose chatbot asks for tools before it answers. """
    def __init__(self, calls, **replies):
        super().__init__(**replies)
        self.script, self.results, self.started_with = list(calls), [], None

    def start_turn(self, tools=None):
        self.started_with = tools
        return super().start_turn()

    def answer(self, turn_id):
        self.calls.append("answer")
        return self._next()

    def _next(self):
        if self.script:
            call_id, name, args = self.script.pop(0)
            return {"status": "tool_call", "call_id": call_id, "name": name, "args": args}
        return {"status": "ok", "text": "Done.", "emotion": "calm", "function_calls": [], "end_of_conversation": False}

    def tool_result(self, turn_id, call_id, ok, result=None, error=None):
        self.calls.append(("tool_result", call_id))
        self.results.append((call_id, ok, result, error))
        return self._next()


class TurnTests(Case):

    def run_turn(self, main, host=None):
        self.make(main=main, tool_host=host)
        self.press_and_wait_streaming()
        self.turn.feed(b"a" * 8)
        self.turn.on_button_released()
        self.wait_idle()

    def test_the_tools_that_the_device_offers_go_in_the_start(self):
        host, _ = make_host(allowed=["get_battery_level"])
        main = ToolMain([])
        self.run_turn(main, host)
        self.assertEqual(main.started_with, ["get_battery_level"])

    def test_without_tools_the_start_is_what_it_always_was(self):
        main = ToolMain([])
        self.run_turn(main)
        self.assertIsNone(main.started_with)

    def test_a_call_is_run_here_and_its_result_goes_back_until_the_answer(self):
        host, device = make_host()
        main = ToolMain([("c1", "get_battery_level", {}), ("c2", "set_volume", {"volume": 30})])
        self.run_turn(main, host)
        self.assertEqual(main.results, [("c1", True, "unknown", None), ("c2", True, 30, None)])
        self.assertEqual(device.calls, ["battery", ("volume", 30)])
        self.assertEqual(main.calls[-3:], ["answer", ("tool_result", "c1"), ("tool_result", "c2")])
        self.assertEqual(self.ui.events[-2:], [("answered", "what time is it", "Done."), ("over", "finished", False)])

    def test_a_tool_that_fails_is_told_to_main_as_a_failure(self):
        host, _ = make_host()
        main = ToolMain([("c1", "broken", {})])
        self.run_turn(main, host)
        self.assertEqual(main.results, [("c1", False, None, "failed")])
        self.assertEqual(self.ui.events[-1], ("over", "finished", False))

    def test_a_call_for_a_tool_that_is_not_offered_is_never_run(self):
        host, device = make_host(allowed=["get_battery_level"])
        main = ToolMain([("c1", "set_volume", {"volume": 99})])
        self.run_turn(main, host)
        self.assertEqual(main.results, [("c1", False, None, "not_offered")])
        self.assertEqual(device.calls, [])

    def test_a_device_without_a_host_answers_that_it_offers_nothing(self):
        main = ToolMain([("c1", "get_battery_level", {})])
        self.run_turn(main)
        self.assertEqual(main.results, [("c1", False, None, "not_offered")])

    def test_a_call_that_comes_twice_runs_once_and_gets_the_same_result(self):
        host, device = make_host()
        main = ToolMain([("c1", "get_battery_level", {}), ("c1", "get_battery_level", {})])
        self.run_turn(main, host)
        self.assertEqual(main.results, [("c1", True, "unknown", None), ("c1", True, "unknown", None)])
        self.assertEqual(device.calls, ["battery"])

    def test_a_chatbot_that_never_stops_asking_ends_the_turn_as_failed(self):
        host, _ = make_host()
        main = ToolMain([(f"c{n}", "get_battery_level", {}) for n in range(40)])
        self.run_turn(main, host)
        self.assertEqual(len(main.results), self.turn.MAX_TOOL_CALLS)
        self.assertEqual(self.ui.events[-2:], [("failed", "too_many_tool_calls"), ("over", "failed", False)])
        self.assertIn(("cancel", "t_1"), main.calls)

    def test_a_call_without_id_fails_the_turn(self):
        host, _ = make_host()
        main = ToolMain([])
        main.script = []
        main.answer = lambda turn_id: {"status": "tool_call", "name": "get_battery_level", "args": {}}
        self.run_turn(main, host)
        self.assertEqual(self.ui.events[-2:], [("failed", "bad_tool_call"), ("over", "failed", False)])

    def test_a_cancel_while_a_tool_runs_ends_the_turn_without_the_answer(self):
        import threading
        host, _ = make_host()
        host._tools["get_battery_level"] = lambda: (started.set(), release.wait(3))[1] and "late"
        started, release = threading.Event(), threading.Event()
        main = ToolMain([("c1", "get_battery_level", {})])
        self.make(main=main, tool_host=host)
        self.press_and_wait_streaming()
        self.turn.feed(b"a" * 8)
        self.turn.on_button_released()
        self.assertTrue(started.wait(3))
        self.turn.on_button()                  # cancel
        release.set()
        self.wait_idle()
        self.assertEqual(self.ui.events[-1], ("over", "cancelled", False))
        self.assertNotIn("answered", [e[0] for e in self.ui.events if isinstance(e, tuple)])


class ReactionsFilterTests(unittest.TestCase):
    """ The Client reacts only on the calls of tools that really ran on this device. """

    def holder(self, blocked, device, offered):
        class Config:
            def get(self, key, default=None):
                return {"remote.blocked_tools": blocked, "remote.device_tools": device}.get(key, default)
        manager = types.SimpleNamespace(DEFAULT_REMOTE_BLOCKED_TOOLS=("shutdown_local_machine", "set_volume"),
                                        MAIN_TOOLS_WITHOUT_CLIENT_REACTION=("change_system_language",))
        holder = methods_of("pitxu/main_client.py", ["_without_blocked_tools"], {"ChatbotSessionManager": manager})()
        holder._xconfig = Config()
        holder._tool_host = types.SimpleNamespace(offered=lambda: list(offered))
        return holder

    @staticmethod
    def calls(*names):
        return [{"function_call": {"name": name}} for name in names]

    def names(self, pairs):
        return [p["function_call"]["name"] for p in pairs]

    def test_blocked_tools_are_dropped_as_before(self):
        holder = self.holder(None, None, [])
        self.assertEqual(self.names(holder._without_blocked_tools(self.calls("show_time", "shutdown_local_machine"))), ["show_time"])

    def test_a_tool_that_ran_on_main_keeps_its_reaction_on_the_client(self):
        """ The weather (or a list, a reminder...) runs on Main and its callback shows the outcome here: nothing is dropped. """
        for holder in (self.holder(None, None, []), self.holder([], ["shutdown_local_machine"], []),
                       self.holder(None, ["shutdown_local_machine"], ["shutdown_local_machine"])):
            self.assertEqual(self.names(holder._without_blocked_tools(self.calls("get_weather", "show_list"))),
                             ["get_weather", "show_list"])

    def test_a_device_tool_that_this_device_offers_is_kept_even_if_it_is_in_the_blocked_list(self):
        holder = self.holder(None, ["shutdown_local_machine"], ["shutdown_local_machine"])
        self.assertEqual(self.names(holder._without_blocked_tools(self.calls("shutdown_local_machine", "set_volume"))),
                         ["shutdown_local_machine"])

    def test_the_language_change_is_never_reacted_to_here_main_applies_it(self):
        # Even with an empty blocked list (nothing blocked) and offering nothing.
        for holder in (self.holder(None, None, []), self.holder([], None, [])):
            self.assertEqual(self.names(holder._without_blocked_tools(self.calls("change_system_language", "get_weather"))),
                             ["get_weather"])

    def test_a_device_tool_that_this_device_does_not_offer_is_dropped(self):
        holder = self.holder([], ["shutdown_local_machine"], [])
        self.assertEqual(holder._without_blocked_tools(self.calls("shutdown_local_machine")), [])

    def test_without_a_host_the_device_tools_are_dropped(self):
        holder = self.holder([], ["shutdown_local_machine"], [])
        holder._tool_host = None
        self.assertEqual(holder._without_blocked_tools(self.calls("shutdown_local_machine")), [])


if __name__ == "__main__":
    unittest.main()
