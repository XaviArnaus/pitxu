"""The machine is shut down, rebooted or restarted only when the tool answered True (not on an error text from a device)."""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

SOURCE = "pitxu/lib/interaction/reactions.py"


class Pair:
    def __init__(self, name, result):
        self.function_name = name
        self.function_response = types.SimpleNamespace(response={"result": result})

    def has_response(self): return True


class Log:
    def __init__(self): self.lines = []
    def debug(self, m): self.lines.append(m)
    info = warning = error = debug


def make():
    holder = methods_of(SOURCE, ["react_on_function_call", "_power_request_confirmed"], {
        "FunctionCallPair": Pair, "SystemConversationFlow": types.SimpleNamespace(END_OF_CONVERSATION_TOOL_NAME="end"),
        "full_stack": lambda: ""})()
    holder.POWER_TOOLS = ("shutdown_local_machine", "reboot_local_machine", "restart_application")
    holder._xlog, holder.client_callbacks, holder.done = Log(), {}, []
    holder.handle_shutdown_request = lambda: holder.done.append("shutdown")
    holder.handle_reboot_request = lambda: holder.done.append("reboot")
    holder.handle_restart_request = lambda: holder.done.append("restart")
    return holder


class PowerTests(unittest.TestCase):

    def test_a_tool_that_answered_true_acts(self):
        holder = make()
        for name in ("shutdown_local_machine", "reboot_local_machine", "restart_application"):
            self.assertTrue(holder.react_on_function_call(Pair(name, True)))
        self.assertEqual(holder.done, ["shutdown", "reboot", "restart"])

    def test_anything_else_does_not_touch_the_machine(self):
        holder = make()
        for result in ("Error: this action is not available from this device.", "Error: the device did not answer.", False, None, 1, "True"):
            for name in ("shutdown_local_machine", "reboot_local_machine", "restart_application"):
                self.assertFalse(holder.react_on_function_call(Pair(name, result)), f"{name} {result!r}")
        self.assertEqual(holder.done, [])

    def test_a_response_without_the_expected_shape_does_not_act(self):
        holder = make()
        pair = Pair("shutdown_local_machine", True)
        pair.function_response = None
        self.assertFalse(holder.react_on_function_call(pair))
        self.assertEqual(holder.done, [])


class NoticeTests(unittest.TestCase):
    """ The user hears what is about to happen before everything is closed. """

    def make(self, sentences=None):
        events = []
        holder = methods_of(SOURCE, ["_say_power_notice", "handle_shutdown_request", "handle_reboot_request",
                                     "handle_restart_request"], {"call": lambda command, shell=False: events.append(("call", command))})()
        holder._xlog = Log()
        holder._log_debug = lambda m: None
        holder._xparams = types.SimpleNamespace(get=lambda key, default=None: "en")
        sentences = {"shutdown": "Bye!", "reboot": "Rebooting.", "restart": "Restarting."} if sentences is None else sentences
        holder._xconfig = types.SimpleNamespace(get=lambda key, default=None: sentences.get(key.split(".")[2]) if key.startswith("language.power_notice.") else default)
        holder.interaction = types.SimpleNamespace(say=lambda text: events.append(("say", text)))
        holder.DEFAULT_ANIMATION = "default"
        holder.show_animation = lambda name: events.append(("animation", name))
        holder.close_nicely_callback = lambda avoid_final_exit: events.append(("close", avoid_final_exit))
        return holder, events

    def test_it_is_said_first_then_everything_is_closed_and_then_the_command_runs(self):
        for handler, text, command in (("handle_shutdown_request", "Bye!", "shutdown"), ("handle_reboot_request", "Rebooting.", "reboot"),
                                       ("handle_restart_request", "Restarting.", "systemctl restart pitxu")):
            holder, events = self.make()
            getattr(holder, handler)()
            self.assertEqual([e[0] for e in events], ["animation", "say", "close", "call"], handler)
            self.assertEqual(events[0], ("animation", "default"))
            self.assertEqual(events[1], ("say", text))
            self.assertIn(command, events[3][1])

    def test_a_failing_animation_does_not_stop_the_notice(self):
        holder, events = self.make()
        def broken(name): raise RuntimeError("no animations")
        holder.show_animation = broken
        holder.handle_reboot_request()
        self.assertEqual([e[0] for e in events], ["say", "close", "call"])

    def test_without_a_sentence_nothing_is_said_and_the_action_goes_on(self):
        holder, events = self.make(sentences={})
        holder.handle_restart_request()
        self.assertEqual([e[0] for e in events], ["close", "call"])

    def test_a_voice_that_fails_never_prevents_the_action(self):
        holder, events = self.make()
        def broken(text): raise RuntimeError("no speaker")
        holder.interaction = types.SimpleNamespace(say=broken)
        holder.handle_shutdown_request()
        self.assertEqual([e[0] for e in events], ["animation", "close", "call"])
        self.assertTrue(holder._xlog.lines)


class SignalAfterReactionTests(unittest.TestCase):
    """ After a reaction closed the app, the SIGTERM of the system must end the run loop (before, the process hung until killed). """

    def make(self, active, loop):
        import signal
        holder = methods_of("pitxu/lib/core/base_main.py", ["_handle_signal"], {"signal": signal, "sys": sys})()
        holder._is_pitxu_active, holder._run_loop_active = active, loop
        holder._exit_requested, holder._skip_summary_wait = False, False
        holder._xlog = Log()
        return holder

    def test_a_signal_after_the_closing_ends_the_run_loop(self):
        import signal
        holder = self.make(active=False, loop=True)
        holder._handle_signal(signal.SIGTERM, None)
        self.assertTrue(holder._exit_requested)
        self.assertTrue(holder._skip_summary_wait)

    def test_without_a_run_loop_it_only_stops_the_summary_wait(self):
        import signal
        holder = self.make(active=False, loop=False)
        holder._handle_signal(signal.SIGTERM, None)
        self.assertFalse(holder._exit_requested)
        self.assertTrue(holder._skip_summary_wait)

    def test_the_first_signal_of_a_running_app_still_asks_the_loop_to_close(self):
        import signal
        holder = self.make(active=True, loop=True)
        holder._handle_signal(signal.SIGTERM, None)
        self.assertTrue(holder._exit_requested)
        self.assertFalse(holder._skip_summary_wait)


class DistTests(unittest.TestCase):

    def test_every_language_has_every_notice(self):
        import yaml
        notices = yaml.safe_load(read_file(os.path.join(REPO, "config/language.yaml.dist")))["language"]["power_notice"]
        for kind in ("shutdown", "reboot", "restart"):
            self.assertEqual(sorted(notices[kind]), ["ca", "de", "en", "es"], kind)


if __name__ == "__main__":
    unittest.main()
