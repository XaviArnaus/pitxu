from __future__ import annotations

import threading

from pyxavi import Config, Dictionary
from pitxu.lib.abstract.pyxavi import PyXavi

# The RGB LED of the device (the Whisplay HAT has one, with the three channels on pins 25, 24 and 23) says in one look how the
#   application is. The colours are the three channels on or off (no PWM), so there are a few: the mix of two is a third one.
#
# What it shows comes from INPUTS, each one on or off (see INPUTS). The ones that win, in this order, are the STATES:
#
#   closing_failed  a step of the closing failed (the application goes on closing)                red, blinking
#   closing      the application is closing                                                       magenta, blinking
#   error        something that the user has to know (a part that failed and recovered)           red, blinking
#   connection   the calls to Main are failing                                                    blue, blinking
#   starting     the application is loading                                                       magenta, blinking
#   restarting   Main restarts on purpose and the device waits for it (a language change)         magenta, blinking
#   chatbot      the chatbot is working on the answer                                             green, blinking
#   network      the network is working (the audio, the answer, the voice)                        green, blinking
#   ok           nothing of the above                                                             green, still
#
# `idle` is not a state: with `gpio.leds.off_when_idle` the `ok` state is off while the display is in idle mode, so the
#   LED does not shine all night. Everything else is still shown.
# What every state looks like (colour and mode) is in the config (`gpio.leds.states`).
#
# Before the application starts, and after it stopped, systemd paints the LED (bin/pitxu-led, config/system/pitxu.service).
# Magenta is for the application starting and closing: a magenta that blinks and does not end is a closing that is stuck, and
#   systemd ends it (the timeout) with the red that it paints. A closing that failed leaves the LED red and the exit code is not 0.

# Highest priority first. `ok` is what is left.
STATE_PRIORITY: tuple = ("closing_failed", "closing", "error", "connection", "starting", "restarting", "chatbot", "network")
STATE_OK: str = "ok"
INPUTS: tuple = STATE_PRIORITY + ("idle",)

MODE_STILL: str = "still"
MODE_BLINK: str = "blink"
MODE_OFF: str = "off"
MODES: tuple = (MODE_STILL, MODE_BLINK, MODE_OFF)

COLORS: dict[str, tuple] = {
    "red": (1, 0, 0),
    "green": (0, 1, 0),
    "blue": (0, 0, 1),
    "yellow": (1, 1, 0),
    "cyan": (0, 1, 1),
    "magenta": (1, 0, 1),
    "white": (1, 1, 1),
}

DEFAULT_STATES: dict[str, dict] = {
    "closing_failed": {"color": "red", "mode": MODE_BLINK},
    "closing": {"color": "magenta", "mode": MODE_BLINK},
    "error": {"color": "red", "mode": MODE_BLINK},
    "connection": {"color": "blue", "mode": MODE_BLINK},
    "starting": {"color": "magenta", "mode": MODE_BLINK},
    "restarting": {"color": "magenta", "mode": MODE_BLINK},
    "chatbot": {"color": "green", "mode": MODE_BLINK},
    "network": {"color": "green", "mode": MODE_STILL},
    "ok": {"color": "green", "mode": MODE_STILL},
}


def resolve_state(active: set, idle: bool = False, off_when_idle: bool = False) -> str:
    """
    The state to show for the inputs that are on. The one with more priority wins (STATE_PRIORITY). With none, it is `ok`,
    that in idle mode may be nothing at all: `off`.
    """
    for state in STATE_PRIORITY:
        if state in active:
            return state
    return "off" if (idle and off_when_idle) else STATE_OK


def parse_color(value, default: tuple = None) -> tuple | None:
    """ A colour of the config: a name (COLORS) or three 0/1 numbers. None if it is not one. """
    if isinstance(value, str) and value.strip().lower() in COLORS:
        return COLORS[value.strip().lower()]
    if isinstance(value, (list, tuple)) and len(value) == 3 and all(channel in (0, 1, True, False) for channel in value):
        return tuple(int(channel) for channel in value)
    return default


class StatusLed(PyXavi):
    """
    Drives the LED from the inputs (see the top of this file). Setting an input never blocks and may come from any thread.

    The device is what turns a colour into pins: gpiozero's RGBLED (that blinks in its own thread) in the real one, a log line
    in the mocked one. A fake one can be given for the tests.
    """

    DEFAULT_BLINK_ON_SECONDS: float = 0.5
    DEFAULT_BLINK_OFF_SECONDS: float = 0.5
    DEFAULT_ERROR_SECONDS: float = 10.0

    def __init__(self, config: Config = None, params: Dictionary = None, device=None):
        super(StatusLed, self).init_pyxavi(config=config, params=params)

        self._lock = threading.RLock()
        self._active: set = set()
        self._state: str | None = None
        self._error_timer: threading.Timer | None = None
        self._closed = False

        self._off_when_idle = bool(self._xconfig.get("gpio.leds.off_when_idle", False))
        self._on_seconds = float(self._xconfig.get("gpio.leds.blink.on_seconds", self.DEFAULT_BLINK_ON_SECONDS))
        self._off_seconds = float(self._xconfig.get("gpio.leds.blink.off_seconds", self.DEFAULT_BLINK_OFF_SECONDS))
        self._looks = self._read_looks()
        self._device = device if device is not None else self._new_device()

    # ------------- What the user of the LED calls -------------

    def set_input(self, name: str, active: bool) -> None:
        """ Turns an input on or off (INPUTS) and shows what the new set of inputs says. """
        if name not in INPUTS:
            raise ValueError(f"[{name}] is not an input of the LED: {INPUTS}.")
        with self._lock:
            if bool(active):
                self._active.add(name)
            else:
                self._active.discard(name)
            self._refresh()

    def is_input_on(self, name: str) -> bool:
        with self._lock:
            return name in self._active

    def report_error(self, seconds: float = None) -> None:
        """ The `error` input for a while: for the parts that fail and recover, that the user would not notice otherwise. """
        seconds = float(self._xconfig.get("gpio.leds.error_seconds", self.DEFAULT_ERROR_SECONDS) if seconds is None else seconds)
        with self._lock:
            if self._closed:
                return
            if self._error_timer is not None:
                self._error_timer.cancel()
            self._error_timer = threading.Timer(seconds, self._end_error)
            self._error_timer.daemon = True
            self._error_timer.start()
            self.set_input("error", True)

    @property
    def state(self) -> str | None:
        """ The state that is shown right now (`off` is one too). None before anything was shown. """
        with self._lock:
            return self._state

    def close(self) -> None:
        """ The LED is left off (the colour of what happens next is systemd's) and its pins are released. Idempotent. """
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._error_timer is not None:
                self._error_timer.cancel()
                self._error_timer = None
            self._state = None
            try:
                self._device.off()
                self._device.close()
            except Exception as e:
                self._xlog.warning(f"🟠 The LED could not be released: {e}")

    # ------------- Inside -------------

    def _end_error(self):
        with self._lock:
            self._error_timer = None
            if not self._closed:
                self.set_input("error", False)

    def _refresh(self):
        if self._closed:
            return
        state = resolve_state(self._active, idle="idle" in self._active, off_when_idle=self._off_when_idle)
        if state == self._state:
            return
        self._state = state
        color, mode = self._looks.get(state, (None, MODE_OFF))
        self._log_debug(f"💡 LED: {state} ({'off' if mode == MODE_OFF or color is None else f'{color}, {mode}'}).")
        try:
            if mode == MODE_OFF or color is None:
                self._device.off()
            elif mode == MODE_BLINK:
                self._device.blink(color, self._on_seconds, self._off_seconds)
            else:
                self._device.still(color)
        except Exception as e:
            # A LED that fails is never a reason to stop the application.
            self._xlog.warning(f"🟠 The LED could not show [{state}]: {e}")

    def _read_looks(self) -> dict:
        """ Colour and mode of every state: what the config says over the defaults, and the defaults if what it says is wrong. """
        looks = {}
        configured = self._xconfig.get("gpio.leds.states", None) or {}
        for state, default in DEFAULT_STATES.items():
            given = configured.get(state, None) or {}
            mode = str(given.get("mode", default["mode"])).strip().lower()
            if mode not in MODES:
                self._xlog.warning(f"🟠 gpio.leds.states.{state}.mode [{mode}] is not one of {MODES}: using [{default['mode']}].")
                mode = default["mode"]
            color = parse_color(given.get("color", default["color"]))
            if color is None:
                self._xlog.warning(f"🟠 gpio.leds.states.{state}.color [{given.get('color')}] is not one of {tuple(COLORS)} or three 0/1: "
                                   f"using [{default['color']}].")
                color = parse_color(default["color"])
            looks[state] = (color, mode)
        looks["off"] = (None, MODE_OFF)
        return looks

    def _new_device(self):
        mocked = self._xconfig.get("gpio.mock", False) and self._xconfig.get("gpio.leds.mock", False)
        if mocked:
            self._xlog.warning("Using a mocked LED: it only writes what it would show in the log.")
            return MockedLed(self._xlog)
        pins = self._xconfig.get("gpio.leds.pins", None) or {}
        return GpiozeroLed(
            red=int(pins.get("red", 25)), green=int(pins.get("green", 24)), blue=int(pins.get("blue", 23)),
            active_high=bool(self._xconfig.get("gpio.leds.active_high", False)))


class GpiozeroLed:
    """ The device of the real LED: gpiozero's RGBLED, without PWM (each channel is on or off). It blinks in its own thread. """

    def __init__(self, red: int, green: int, blue: int, active_high: bool = False):
        from gpiozero import RGBLED
        self._led = RGBLED(red=red, green=green, blue=blue, active_high=active_high, pwm=False)

    def still(self, color: tuple) -> None:
        self._led.off()          # stops a blink that was going on
        self._led.color = color

    def blink(self, color: tuple, on_seconds: float, off_seconds: float) -> None:
        self._led.blink(on_time=on_seconds, off_time=off_seconds, on_color=color, off_color=(0, 0, 0), background=True)

    def off(self) -> None:
        self._led.off()

    def close(self) -> None:
        self._led.close()


class MockedLed:
    """ The device of a LED that is not there (a development machine): what it would show goes to the log. """

    def __init__(self, logger):
        self._log = logger

    def still(self, color: tuple) -> None:
        self._log.info(f"💡 (mock) LED still {color}")

    def blink(self, color: tuple, on_seconds: float, off_seconds: float) -> None:
        self._log.info(f"💡 (mock) LED blinking {color} ({on_seconds}s on, {off_seconds}s off)")

    def off(self) -> None:
        self._log.info("💡 (mock) LED off")

    def close(self) -> None:
        pass
