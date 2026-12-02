"""
Fixes found with the Client on the Pi Zero: the polarity of the button, the clear of the foreground, and the params of the tools.
"""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

BUTTONS = "pitxu/lib/gpio/buttons.py"
FOREGROUND = "pitxu/lib/interaction/shortcuts/foreground.py"
CLIENT = "pitxu/main_client.py"


class Config:
    def __init__(self, **values): self.values = values
    def get(self, key, default=None): return self.values.get(key, default)


class Log:
    def __init__(self): self.lines = []
    def debug(self, message): self.lines.append(message)
    info = warning = error = debug


class FakeButton:
    created = []

    def __init__(self, pin, pull_up=True, bounce_time=None):
        self.pin, self.pull_up, self.bounce_time, self.is_pressed = pin, pull_up, bounce_time, False
        FakeButton.created.append(self)


class ButtonPolarityTests(unittest.TestCase):

    def setUp(self):
        FakeButton.created = []
        self._saved = sys.modules.get("gpiozero")
        sys.modules["gpiozero"] = types.SimpleNamespace(Button=FakeButton, Device=types.SimpleNamespace(pin_factory=object()))

    def tearDown(self):
        if self._saved is None:
            sys.modules.pop("gpiozero", None)
        else:
            sys.modules["gpiozero"] = self._saved

    def _new_button(self, own=None, own_bounce=None, **config):
        holder = methods_of(BUTTONS, ["_new_button"], {"os": os, "sys": sys, "MockedButton": object})()
        holder.is_mocked = lambda: False
        holder._xconfig = Config(**config)
        holder._xlog = Log()
        holder._new_button("WAKE_UP", 17, "space", pull_up=own, bounce_time=own_bounce)
        return holder, FakeButton.created[-1]

    def test_there_is_no_debounce_by_default(self):
        self.assertIsNone(self._new_button()[1].bounce_time)

    def test_the_general_bounce_time_applies(self):
        self.assertEqual(self._new_button(**{"gpio.buttons.bounce_time": 0.05})[1].bounce_time, 0.05)

    def test_the_own_bounce_time_of_the_button_wins(self):
        self.assertEqual(self._new_button(own_bounce=0.2, **{"gpio.buttons.bounce_time": 0.05})[1].bounce_time, 0.2)

    def test_zero_is_no_debounce(self):
        self.assertIsNone(self._new_button(own_bounce=0, **{"gpio.buttons.bounce_time": 0.05})[1].bounce_time)

    def test_the_log_tells_the_bounce_time(self):
        holder, _ = self._new_button(**{"gpio.buttons.bounce_time": 0.05})
        self.assertTrue(any("bounce_time: 0.05" in line for line in holder._xlog.lines))

    def test_the_definition_hands_over_its_own_bounce_time(self):
        self.assertIn('bounce_time=button.get("bounce_time")', read_file(os.path.join(REPO, BUTTONS)))

    def test_it_is_pulled_up_by_default(self):
        _, button = self._new_button()
        self.assertTrue(button.pull_up)

    def test_the_config_can_turn_it_into_a_button_that_goes_high_when_pressed(self):
        holder, button = self._new_button(**{"gpio.buttons.pull_up": False})
        self.assertFalse(button.pull_up)
        self.assertTrue(any("pull_up: False" in line for line in holder._xlog.lines))

    def test_the_own_value_of_the_button_wins_over_the_general_one(self):
        self.assertFalse(self._new_button(own=False, **{"gpio.buttons.pull_up": True})[1].pull_up)
        self.assertTrue(self._new_button(own=True, **{"gpio.buttons.pull_up": False})[1].pull_up)

    def test_a_button_without_its_own_value_uses_the_general_one(self):
        self.assertFalse(self._new_button(own=None, **{"gpio.buttons.pull_up": False})[1].pull_up)

    def test_the_definition_of_the_button_hands_over_its_own_value(self):
        source = read_file(os.path.join(REPO, BUTTONS))
        self.assertIn('pull_up=button.get("pull_up")', source)

    def test_the_dist_documents_it(self):
        self.assertIn("pull_up: True", read_file(os.path.join(REPO, "config/gpio.yaml.dist")))


class SoftClearTests(unittest.TestCase):

    def make(self, queue):
        sent = []
        holder = methods_of(FOREGROUND, ["soft_clear"], {
            "QUEUE_EINK": "eink_queue",
            "XprocAction": types.SimpleNamespace(SOFT_CLEAR="soft", FOREGROUND_CLEAR="clear")})()
        holder.get_queue = lambda: queue
        holder.process_pool = types.SimpleNamespace(send=lambda q, action: sent.append((q, action)))
        return holder, sent

    def test_it_clears_the_queue_of_its_own_display(self):
        holder, sent = self.make("lcd_queue")
        holder.soft_clear()
        self.assertEqual(sent, [("lcd_queue", "clear")])

    def test_the_eink_gets_a_soft_clear_first(self):
        holder, sent = self.make("eink_queue")
        holder.soft_clear()
        self.assertEqual(sent, [("eink_queue", "soft"), ("eink_queue", "clear")])

    def test_it_does_not_ask_for_what_only_the_interaction_has(self):
        self.assertNotIn("_get_active_foreground_display_queue", read_file(os.path.join(REPO, FOREGROUND)))


class ClientToolsParamsTests(unittest.TestCase):

    def setUp(self):
        self.source = read_file(os.path.join(REPO, CLIENT))

    def test_the_tools_get_their_own_params_with_the_status_shortcuts(self):
        part = self.source[self.source.index("async def _initialize_chatbot"):]
        part = part[:part.index("def _initialize_trigger_button")]
        for text in ("ChatbotSessionManager(config=self._xconfig, params=Dictionary(", '"status_shortcuts"',
                     "self._interaction.get_status_shortcuts()", '"language"', '"github_token"', '"mail"'):
            self.assertIn(text, part)

    def test_the_trigger_button_is_the_one_of_the_default_config(self):
        self.assertIn('TRIGGER_BUTTON: str = "WAKE_UP"', self.source)
        self.assertIn("name: WAKE_UP", read_file(os.path.join(REPO, "config/gpio.yaml.dist")))


if __name__ == "__main__":
    unittest.main()
