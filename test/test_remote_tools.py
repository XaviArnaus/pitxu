"""The tools that run on the device of the user: the context of the turn, the broker and the router (no hardware, no chatbot)."""
import asyncio
import inspect
import os
import sys
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

from pitxu.lib.tooling.remote_tools import RemoteToolBroker, ToolAnswer, normalize_tools, route_tool
from pitxu.lib.tooling.tool_context import TurnContext, current_turn, turn_context

TURN = "t1"
CTX = TurnContext(client_id="zero-1", turn_id=TURN)


class ContextTests(unittest.IsolatedAsyncioTestCase):

    async def test_there_is_no_turn_by_default_and_the_block_sets_and_restores_it(self):
        self.assertIsNone(current_turn())
        with turn_context(CTX):
            self.assertEqual(current_turn(), CTX)
        self.assertIsNone(current_turn())

    async def test_what_the_task_awaits_and_the_tasks_it_starts_see_the_turn(self):
        async def inner(): return current_turn()
        with turn_context(CTX):
            self.assertEqual(await inner(), CTX)
            self.assertEqual(await asyncio.ensure_future(inner()), CTX)
            self.assertEqual(await asyncio.to_thread(current_turn), CTX)

    async def test_another_task_does_not_see_it(self):
        async def other(): return current_turn()
        task = asyncio.ensure_future(other())      # started before the block: it has its own copy of the context
        with turn_context(CTX):
            await asyncio.sleep(0)
        self.assertIsNone(await task)

    async def test_the_turn_is_restored_even_if_the_block_fails(self):
        with self.assertRaises(ValueError):
            with turn_context(CTX):
                raise ValueError("x")
        self.assertIsNone(current_turn())


class NormalizeTests(unittest.TestCase):

    def test_only_valid_names_stay(self):
        self.assertEqual(normalize_tools(["get_battery_level", "bad name", "1abc", 7, None, "ok_2"]), frozenset({"get_battery_level", "ok_2"}))

    def test_anything_that_is_not_a_list_gives_none(self):
        for value in (None, "get_battery_level", 5, {"a": 1}):
            self.assertEqual(normalize_tools(value), frozenset())

    def test_there_is_a_limit(self):
        self.assertEqual(len(normalize_tools([f"tool_{n}" for n in range(500)])), 64)


class BrokerCase(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.broker = RemoteToolBroker(timeout_seconds=1.0, max_result_chars=50)
        self.broker.open(TURN, "zero-1", ["get_battery_level", "set_volume"])

    async def ask(self, name="get_battery_level", args=None):
        """ A tool of the chatbot that asks the device, as a task, and the call that the device would get. """
        task = asyncio.ensure_future(self.broker.call(TURN, name, args if args is not None else {}))
        call = await self.broker.wait_for_call(TURN, timeout=1)
        return task, call


class CallTests(BrokerCase):

    async def test_the_device_runs_the_tool_and_the_model_gets_the_value(self):
        task, call = await self.ask("set_volume", {"volume": 40})
        self.assertEqual(call, {"call_id": "c1", "name": "set_volume", "args": {"volume": 40}})
        self.assertEqual(self.broker.deliver(TURN, "c1", True, 40), "ok")
        self.assertEqual(await task, 40)

    async def test_values_of_any_json_type_come_back_as_they_are(self):
        for value in (True, 3.5, "unknown", None, [1, 2], {"temperature": 41.2}):
            task, call = await self.ask()
            self.broker.deliver(TURN, call["call_id"], True, value)
            self.assertEqual(await task, value)

    async def test_a_tool_the_device_did_not_declare_is_not_available(self):
        self.assertEqual(await self.broker.call(TURN, "shutdown_local_machine", {}), ToolAnswer.NOT_AVAILABLE)

    async def test_a_turn_that_is_not_open_is_not_available(self):
        self.assertEqual(await self.broker.call("other", "get_battery_level", {}), ToolAnswer.NOT_AVAILABLE)

    async def test_arguments_that_cannot_travel_are_an_answer_not_an_exception(self):
        self.assertEqual(await self.broker.call(TURN, "set_volume", {"volume": object()}), ToolAnswer.BAD_ARGUMENTS)
        self.assertEqual(self.broker.pending_call(TURN), None)

    async def test_a_device_that_fails_is_told_to_the_model_without_its_details(self):
        task, call = await self.ask()
        self.broker.deliver(TURN, call["call_id"], False, error="Traceback: secret path /home/pi")
        self.assertEqual(await task, ToolAnswer.FAILED)

    async def test_a_result_that_cannot_be_serialized_is_a_failure(self):
        task, call = await self.ask()
        self.broker.deliver(TURN, call["call_id"], True, object())
        self.assertEqual(await task, ToolAnswer.FAILED)

    async def test_too_much_data_is_not_given_to_the_model(self):
        task, call = await self.ask()
        self.broker.deliver(TURN, call["call_id"], True, "x" * 200)
        self.assertEqual(await task, ToolAnswer.TOO_BIG)

    async def test_the_calls_have_their_own_ids_in_order(self):
        first, call_1 = await self.ask()
        self.broker.deliver(TURN, call_1["call_id"], True, 1)
        await first
        second, call_2 = await self.ask()
        self.assertEqual((call_1["call_id"], call_2["call_id"]), ("c1", "c2"))
        self.broker.deliver(TURN, "c2", True, 2)
        self.assertEqual(await second, 2)


class TimeoutAndGoneTests(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.broker = RemoteToolBroker(timeout_seconds=0.05)
        self.broker.open(TURN, "zero-1", ["get_battery_level"])

    async def test_a_device_that_does_not_answer_is_an_answer_for_the_model(self):
        self.assertEqual(await self.broker.call(TURN, "get_battery_level", {}), ToolAnswer.NO_ANSWER)
        self.assertIsNone(self.broker.pending_call(TURN))

    async def test_a_late_result_is_unknown(self):
        await self.broker.call(TURN, "get_battery_level", {})
        self.assertEqual(self.broker.deliver(TURN, "c1", True, 80), "unknown")

    async def test_the_turn_that_ends_tells_the_waiting_tool_that_the_device_is_gone(self):
        broker = RemoteToolBroker(timeout_seconds=5)
        broker.open(TURN, "zero-1", ["get_battery_level"])
        task = asyncio.ensure_future(broker.call(TURN, "get_battery_level", {}))
        await broker.wait_for_call(TURN, timeout=1)
        broker.close(TURN)
        self.assertEqual(await asyncio.wait_for(task, 1), ToolAnswer.GONE)
        self.assertFalse(broker.supports(TURN, "get_battery_level"))

    async def test_the_turn_can_end_from_another_thread(self):
        broker = RemoteToolBroker(timeout_seconds=5)
        broker.open(TURN, "zero-1", ["get_battery_level"])
        task = asyncio.ensure_future(broker.call(TURN, "get_battery_level", {}))
        await broker.wait_for_call(TURN, timeout=1)
        threading.Thread(target=broker.close, args=(TURN,)).start()
        self.assertEqual(await asyncio.wait_for(task, 2), ToolAnswer.GONE)

    async def test_a_tool_that_is_cancelled_leaves_nothing_pending(self):
        broker = RemoteToolBroker(timeout_seconds=5)
        broker.open(TURN, "zero-1", ["get_battery_level"])
        task = asyncio.ensure_future(broker.call(TURN, "get_battery_level", {}))
        await broker.wait_for_call(TURN, timeout=1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertIsNone(broker.pending_call(TURN))


class EndpointSideTests(BrokerCase):

    async def test_the_same_call_is_told_again_until_it_is_answered(self):
        task, first = await self.ask()
        again = await self.broker.wait_for_call(TURN, timeout=1)       # the client did not get the reply and asks again
        self.assertEqual(again, first)
        self.broker.deliver(TURN, "c1", True, 80)
        await task
        self.assertIsNone(self.broker.pending_call(TURN))

    async def test_the_result_sent_twice_is_a_duplicate(self):
        task, call = await self.ask()
        self.assertEqual(self.broker.deliver(TURN, "c1", True, 80), "ok")
        self.assertEqual(self.broker.deliver(TURN, "c1", True, 80), "duplicate")     # before the tool picked it up
        await task
        self.assertEqual(self.broker.deliver(TURN, "c1", True, 80), "duplicate")     # after

    async def test_a_result_for_a_call_that_never_existed_or_a_turn_that_is_not_open(self):
        self.assertEqual(self.broker.deliver(TURN, "c9", True, 1), "unknown")
        self.assertEqual(self.broker.deliver("other", "c1", True, 1), "unknown")

    async def test_waiting_ends_when_the_answer_of_the_chatbot_is_there(self):
        until = asyncio.get_running_loop().create_future()
        waiter = asyncio.ensure_future(self.broker.wait_for_call(TURN, until=until, timeout=5))
        await asyncio.sleep(0.02)
        self.assertFalse(waiter.done())
        until.set_result("answer")
        self.assertIsNone(await asyncio.wait_for(waiter, 1))

    async def test_waiting_ends_with_the_timeout_and_tells_the_lease_meanwhile(self):
        beats = []
        result = await self.broker.wait_for_call(TURN, timeout=0.2, on_wait=lambda: beats.append(1), step=0.05)
        self.assertIsNone(result)
        self.assertGreaterEqual(len(beats), 2)

    async def test_waiting_for_a_turn_that_is_not_open_does_not_wait(self):
        self.assertIsNone(await asyncio.wait_for(self.broker.wait_for_call("other", timeout=5), 1))

    async def test_a_call_that_comes_while_waiting_wakes_the_wait_up(self):
        waiter = asyncio.ensure_future(self.broker.wait_for_call(TURN, timeout=5))
        await asyncio.sleep(0.02)
        asyncio.ensure_future(self.broker.call(TURN, "get_battery_level", {}))
        call = await asyncio.wait_for(waiter, 1)
        self.assertEqual(call["name"], "get_battery_level")


# ---------------------------------------------------------------- the router

class Device:
    """ A tool class like the commands: bound methods are the tools. """
    def get_battery_level(self) -> int:
        """ Get the current battery level. """
        return 55

    def set_volume(self, volume: int, loud: bool = False) -> int:
        """ Sets the volume. """
        return volume

    async def slow_info(self) -> str:
        return "async value"

    def broken(self):
        raise RuntimeError("the hardware failed")


class RouterTests(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.broker = RemoteToolBroker(timeout_seconds=1.0)
        self.broker.open(TURN, "zero-1", ["get_battery_level", "set_volume"])
        self.device = Device()

    async def answer_next_call(self, value):
        call = await self.broker.wait_for_call(TURN, timeout=1)
        self.broker.deliver(TURN, call["call_id"], True, value)
        return call

    async def test_the_routed_tool_looks_the_same_to_the_provider(self):
        routed = route_tool(self.device.set_volume, self.broker)
        self.assertEqual(routed.__name__, "set_volume")
        self.assertEqual(routed.__doc__, self.device.set_volume.__doc__)
        self.assertEqual(inspect.signature(routed), inspect.signature(self.device.set_volume))
        self.assertTrue(inspect.iscoroutinefunction(routed))

    async def test_in_a_local_turn_it_is_the_tool_itself(self):
        self.assertEqual(await route_tool(self.device.get_battery_level, self.broker)(), 55)
        self.assertEqual(await route_tool(self.device.slow_info, self.broker)(), "async value")
        self.assertIsNone(self.broker.pending_call(TURN))

    async def test_a_tool_that_fails_in_a_local_turn_fails_as_it_always_did(self):
        with self.assertRaises(RuntimeError):
            await route_tool(self.device.broken, self.broker)()

    async def test_in_the_turn_of_a_device_the_device_runs_it(self):
        routed = route_tool(self.device.set_volume, self.broker)
        with turn_context(CTX):
            task = asyncio.ensure_future(routed(30, loud=True))
            call = await self.answer_next_call(30)
            self.assertEqual(await task, 30)
        self.assertEqual(call["args"], {"volume": 30, "loud": True})

    async def test_the_arguments_travel_by_name_whether_they_come_by_position_or_by_name(self):
        routed = route_tool(self.device.set_volume, self.broker)
        with turn_context(CTX):
            for args, kwargs in (((10,), {}), ((), {"volume": 10})):
                task = asyncio.ensure_future(routed(*args, **kwargs))
                call = await self.answer_next_call(10)
                await task
                self.assertEqual(call["args"], {"volume": 10})

    async def test_a_device_that_did_not_declare_the_tool_does_not_run_it_and_neither_does_main(self):
        routed = route_tool(self.device.broken, self.broker)
        with turn_context(CTX):
            self.assertEqual(await routed(), ToolAnswer.NOT_AVAILABLE)

    async def test_a_turn_without_a_session_is_not_available(self):
        routed = route_tool(self.device.get_battery_level, self.broker)
        with turn_context(TurnContext("zero-2", "unknown-turn")):
            self.assertEqual(await routed(), ToolAnswer.NOT_AVAILABLE)

    async def test_arguments_that_do_not_fit_the_tool_are_an_answer_not_an_exception(self):
        routed = route_tool(self.device.set_volume, self.broker)
        with turn_context(CTX):
            self.assertEqual(await routed(1, 2, 3), ToolAnswer.BAD_ARGUMENTS)

    async def test_the_message_for_what_is_not_available_can_be_given(self):
        routed = route_tool(self.device.broken, self.broker, not_available="nope")
        with turn_context(CTX):
            self.assertEqual(await routed(), "nope")

    async def test_the_turn_is_asked_to_the_function_given_and_by_default_to_the_context(self):
        routed = route_tool(self.device.get_battery_level, self.broker, get_turn=lambda: CTX)
        task = asyncio.ensure_future(routed())
        await self.answer_next_call(80)
        self.assertEqual(await task, 80)


if __name__ == "__main__":
    unittest.main()
