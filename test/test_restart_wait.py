"""The Client after a language change: the animation holds while Main restarts, then the greeting in the new language."""
import os
import sys
import threading
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

CLIENT = "pitxu/main_client.py"
BASE = "pitxu/lib/core/base_main.py"


class Log:
    def __init__(self): self.lines = []
    def info(self, m): self.lines.append(m)
    debug = warning = error = info


class Health:
    paused = []
    @classmethod
    def pause_connection_health(cls, value): cls.paused.append(value)


class Clock:
    def __init__(self): self.now = 0.0
    def __call__(self): return self.now


class FakeEvent:
    """ An event that never waits for real: `wait` moves the clock and tells if it was cancelled. """
    def __init__(self, clock): self.clock, self.flag, self.cancel_at = clock, False, None
    def clear(self): self.flag = False
    def set(self): self.flag = True
    def wait(self, seconds):
        self.clock.now += seconds
        if self.cancel_at is not None and self.clock.now >= self.cancel_at:
            self.flag = True
        return self.flag


def make_client(statuses, config=None):
    """ `statuses`: what /status says in every try (None: nothing answers). The last one repeats. """
    clock = Clock()
    calls, started = [], []
    config = config or {}

    class FakeThread:
        def __init__(self, target, args=(), name=None, daemon=None): self.target, self.args = target, args
        def start(self): started.append((self.target, self.args))

    cls = methods_of(CLIENT, ["_begin_restart_wait", "_wait_for_main", "_after_restart_wait", "_on_trigger_button",
                               "_on_trigger_button_released", "_remote_turn_active"], {
        "MicroserviceBase": Health, "threading": types.SimpleNamespace(Thread=FakeThread),
        "time": types.SimpleNamespace(monotonic=clock), "full_stack": lambda: ""})
    client = cls()
    client.DEFAULT_RESTART_WAIT_SECONDS, client.DEFAULT_RESTART_POLL_SECONDS, client.DEFAULT_RESTART_ANIMATION = 120.0, 2.0, "gear"
    client._xlog = Log()
    client._xconfig = types.SimpleNamespace(get=lambda key, default=None: config.get(key, default))
    client._is_pitxu_active = True
    client._waiting_for_main = False
    client._restart_cancelled = FakeEvent(clock)
    client._turn = types.SimpleNamespace(is_active=lambda: False, released=0, on_button_released=lambda: calls.append("released"))
    client._holding = True
    client._greeted, client._languages = 0, []
    answers = list(statuses)

    def probe():
        calls.append("probe")
        return answers.pop(0) if len(answers) > 1 else answers[0]

    client._client = types.SimpleNamespace(probe_status=probe)
    client._wake_up = lambda reason, reset_mark=True: calls.append(("wake", reason))
    client._interaction = types.SimpleNamespace(
        show_animation_for_seconds=lambda a, s: calls.append(("animation", a, s)),
        clear_animations_display=lambda: calls.append("clear_animation"),
        set_idle_mode_on=lambda: calls.append("idle"),
        show_error=lambda text: calls.append(("error", text)))
    client._greet_and_hold = lambda: calls.append("greet")
    client._led_input = lambda name, active: calls.append(("led", name, active))
    client.turn_language = lambda language: calls.append(("language", language))
    client._end_listening_phase = lambda reason, mute=False, clear_bar=False: calls.append(("end_listening", reason))
    client._turn_message = lambda kind, reply=None: f"message:{kind}"
    client.clock, client.calls, client.started = clock, calls, started
    return client


def status(running_since="B", ready=True, language="de", ok=True):
    return {"status": "ok" if ok else "error", "app": {"running_since": running_since, "ready": ready},
            "parameters": {"language": language}}


class BeginTests(unittest.TestCase):

    def test_it_shows_the_animation_and_starts_the_wait(self):
        Health.paused = []
        client = make_client([status()])
        client._begin_restart_wait("A")
        self.assertTrue(client._waiting_for_main)
        self.assertFalse(client._holding)
        self.assertIn(("animation", "gear", None), client.calls)
        self.assertEqual(client.started[0][1], ("A",))
        self.assertEqual(Health.paused, [True])

    def test_the_led_says_restarting_from_the_start_of_the_wait(self):
        client = make_client([status()])
        client._begin_restart_wait("A")
        self.assertIn(("led", "restarting", True), client.calls)

    def test_the_animation_is_configurable(self):
        client = make_client([status()], {"animations.restarting": "hourglass"})
        client._begin_restart_wait("A")
        self.assertIn(("animation", "hourglass", None), client.calls)

    def test_an_empty_animation_shows_none(self):
        client = make_client([status()], {"animations.restarting": ""})
        client._begin_restart_wait("A")
        self.assertFalse([c for c in client.calls if isinstance(c, tuple) and c[0] == "animation"])


class WaitTests(unittest.TestCase):

    def run_wait(self, client, previous="A"):
        client._waiting_for_main = True
        Health.paused = []
        client._wait_for_main(previous)

    def test_the_same_process_is_not_back(self):
        client = make_client([status("A"), status("A"), status("B")])
        self.run_wait(client)
        self.assertEqual(client.calls.count("probe"), 3)
        self.assertIn("greet", client.calls)

    def test_unreachable_then_a_new_process_is_back(self):
        client = make_client([None, None, status("B")])
        self.run_wait(client)
        self.assertEqual(client.calls.count("probe"), 3)
        self.assertEqual(client.calls[-2:], [("language", "de"), "greet"])

    def test_a_process_that_is_not_ready_is_not_back(self):
        client = make_client([status("B", ready=False), status("B", ready=True)])
        self.run_wait(client)
        self.assertEqual(client.calls.count("probe"), 2)
        self.assertIn("greet", client.calls)

    def test_an_answer_that_is_not_ok_is_not_back(self):
        client = make_client([status("B", ok=False), status("B")])
        self.run_wait(client)
        self.assertEqual(client.calls.count("probe"), 2)

    def test_the_led_stops_saying_restarting_before_the_greeting_and_when_giving_up(self):
        for statuses, extra in (([status("B")], None), ([None], {"client.restart_wait_seconds": 1})):
            client = make_client(statuses, extra)
            self.run_wait(client)
            self.assertIn(("led", "restarting", False), client.calls)
            if "greet" in client.calls:
                self.assertLess(client.calls.index(("led", "restarting", False)), client.calls.index("greet"))

    def test_the_animation_is_taken_away_before_the_greeting(self):
        client = make_client([status("B")])
        self.run_wait(client)
        self.assertLess(client.calls.index("clear_animation"), client.calls.index("greet"))

    def test_without_the_previous_start_it_has_to_be_seen_away_first(self):
        client = make_client([status("B"), None, status("C")])
        self.run_wait(client, previous=None)
        self.assertEqual(client.calls.count("probe"), 3)

    def test_the_health_is_paused_only_during_the_wait(self):
        client = make_client([status("B")])
        self.run_wait(client)
        self.assertEqual(Health.paused, [False])
        self.assertFalse(client._waiting_for_main)

    def test_it_gives_up_at_the_deadline_with_the_connection_error(self):
        client = make_client([None], {"client.restart_wait_seconds": 10, "client.restart_poll_seconds": 2})
        self.run_wait(client)
        self.assertNotIn("greet", client.calls)
        self.assertIn(("error", "message:unreachable"), client.calls)
        self.assertFalse(client._waiting_for_main)

    def test_polls_at_the_configured_pace(self):
        client = make_client([None], {"client.restart_wait_seconds": 10, "client.restart_poll_seconds": 5})
        self.run_wait(client)
        self.assertEqual(client.calls.count("probe"), 3)       # t = 0, 5, 10

    def test_the_button_gives_up_the_wait_and_goes_idle(self):
        client = make_client([None])
        client._restart_cancelled.cancel_at = 4
        self.run_wait(client)
        self.assertNotIn("greet", client.calls)
        self.assertIn("idle", client.calls)
        self.assertNotIn(("error", "message:unreachable"), client.calls)

    def test_a_closing_application_does_nothing_more(self):
        client = make_client([None])
        client._is_pitxu_active = False
        self.run_wait(client)
        self.assertNotIn("greet", client.calls)
        self.assertNotIn("clear_animation", client.calls)
        self.assertFalse(client._waiting_for_main)

    def test_an_unsupported_language_still_greets(self):
        # turn_language ignores what it does not support: the greeting is said in the language that the device has.
        client = make_client([status("B", language="xx")])
        self.run_wait(client)
        self.assertIn("greet", client.calls)

    def test_a_failure_inside_does_not_leave_the_wait_on(self):
        client = make_client([status("B")])
        def broken():
            raise RuntimeError("no")
        client._client.probe_status = broken
        self.run_wait(client)
        self.assertFalse(client._waiting_for_main)
        self.assertEqual(Health.paused, [False])


class ButtonTests(unittest.TestCase):

    def test_a_press_while_waiting_cancels_it_and_starts_no_turn(self):
        client = make_client([status()])
        client._waiting_for_main = True
        client._voice = False
        client._turn.on_button = lambda: client.calls.append("turn_button")
        client._on_trigger_button(None, cls=client, button_name="WAKE_UP")
        self.assertTrue(client._restart_cancelled.flag)
        self.assertNotIn("turn_button", client.calls)

    def test_the_release_while_waiting_is_ignored(self):
        client = make_client([status()])
        client._waiting_for_main = True
        client._on_trigger_button_released(None, cls=client, button_name="WAKE_UP")
        self.assertNotIn("released", client.calls)

    def test_the_idle_recovery_does_not_open_the_microphone_while_waiting(self):
        client = make_client([status()])
        client._waiting_for_main = True
        self.assertTrue(client._remote_turn_active())
        client._waiting_for_main = False
        self.assertFalse(client._remote_turn_active())


if __name__ == "__main__":
    unittest.main()
