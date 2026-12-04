import time

from pitxu.lib.abstract.xprocess_display_combined import XprocessDisplayCombined
from pitxu.lib.canvas_v2.layout_info import DisplayArea
from pitxu.lib.dsi_lcd.dsi_lcd import DsiLcd
from pitxu.lib.spi_lcd.device_wrapper import DeviceWrapper


def _ignore_when_the_area_is_not_shown(name: str, area: str, parent, group: str | None = None):
    """
    The method `name`, that does what the parent does when the layout has a place for `area` (and, for the messages,
    when its `group` is one of the allowed ones), and nothing when it does not.

    A small screen has no area for the messages, the status or the buttons. What is meant for them is not an error,
    it is something that this screen does not show. The error messages are the exception: they are logged as warnings,
    so they are never lost.
    """
    def method(self, *args, **kwargs):
        # A parent of None: the DSI display does not have it (the base class only raises). Allowed or not, there is nothing to call.
        if parent is not None and self._is_area_enabled(area) and (group is None or self._is_group_allowed(group)) \
                and not self._is_protected_by_an_error(group):
            return parent(self, *args, **kwargs)
        self._log_not_shown(name, args, kwargs)
        return None
    method.__name__ = name
    return method


class SpiLcd(DsiLcd):
    '''
    The SPI LCD (an ST7789 panel, like the one of the PiSugar Whisplay HAT) as a Canvas V2 display.

    It is the same display as the DSI one, with another device, and a layout that fits a small screen. The config is in
    the `lcd` section: its size is the one of the LOGICAL screen, and `rotate` turns it for the panel (see spi_lcd/frame.py).
    With the `portrait` layout profile it shows two areas only (the animations on the top and the background below), and the
    foreground (texts, errors, startup), the status line and the buttons are ignored, as there is no area for them.
    With another profile, it behaves as the DSI display does.
    '''

    VERBOSE_DEBUG: bool = False

    # The methods that need the messages area (the foreground). What the DSI display does not have, it does not have here either:
    #   they have no parent to call, and ignoring them is what the Client needs.
    # Grouped by what they show. The screen is small: `lcd.messages.allowed` says which groups it shows (see _allowed_groups).
    FOREGROUND_GROUPS: dict[str, tuple[str, ...]] = {
        # Short texts, like the answers of the tools (weather, time, volume, battery...).
        "text": ("show_arbitrary_text_while_speaking", "show_arbitrary_text_while_announcing", "show_arbitrary_text_while_thinking",
                 "show_arbitrary_text_while_networking", "show_arbitrary_text_on_foreground"),
        "icon": ("show_arbitrary_icon_on_foreground", "show_arbitrary_icon_on_foreground_while_user_speaking"),
        "error": ("show_error",),
        # The text of the idle status (the sleeping animation is always shown): see show_arbitrary_text_while_idle.
        "idle_text": (),
        # The splash and the phases of the startup, and what the Client asks for and the DSI display never had.
        "startup": ("show", "show_arbitrary_image_while_speaking", "splash_ready", "show_startup", "startup_with_phase"),
        # The long ones. They are painted over the whole screen (the OVERALL area).
        "text_block": ("show_text_block", "show_text_block_while_speaking"),
        "code_block": ("show_code_block", "show_code_block_while_speaking"),
    }
    # Clearing the area goes with whatever is allowed: without it, what was shown could not be taken off.
    CLEAR_METHODS: tuple[str, ...] = ("clear_foreground",)
    # What a portrait screen shows when `lcd.messages.allowed` is not configured.
    DEFAULT_PORTRAIT_GROUPS: tuple[str, ...] = ("text", "error")
    FOREGROUND_METHODS: tuple[str, ...] = tuple(method for methods in FOREGROUND_GROUPS.values() for method in methods) + CLEAR_METHODS
    STATUS_METHODS: tuple[str, ...] = ("show_status_line", "clear_status")
    # What is logged as a warning when it is not shown: something went wrong and it is the only trace of it.
    WORTH_A_WARNING: tuple[str, ...] = ("show_error",)
    # An error that is showing is not covered by these: an answer that comes meanwhile would take the place of the error.
    PROTECTED_BY_AN_ERROR: tuple[str, ...] = ("text", "icon")
    # Until when (time.monotonic()) the error that is showing is protected.
    _error_protected_until: float = 0.0

    def get_process_name(self) -> str:
        return "SpiLcd"

    def _create_device(self):
        return DeviceWrapper(config=self._xconfig, params=self._xparams)

    def initialize(self):
        super(SpiLcd, self).initialize()
        self.log_summary("SPI LCD Layout", [
            ("profile", self.visualizer.layout_profile),
            ("areas shown", ", ".join(self.visualizer.enabled_areas)),
            ("messages allowed", ", ".join(sorted(self._allowed_groups())) if self._is_area_enabled(DisplayArea.MESSAGES) else "none"),
            ("rotation", f"{self._xconfig.get('lcd.rotate', 0)} degrees"),
        ])

    def show_arbitrary_text_while_idle(self, param: dict):
        # The idle status is a text (the network, the server...) and the sleeping animation. Without a place for the text
        #   (or without allowing it), the animation is what says that it sleeps: it is shown for the same time, and the screen is blank the rest of it.
        if self._is_area_enabled(DisplayArea.MESSAGES) and self._is_group_allowed("idle_text"):
            return super(SpiLcd, self).show_arbitrary_text_while_idle(param)
        self._xlog.info("👀 Showing the sleeping animation on the LCD while idle (the text is not shown).")
        if "for_seconds" not in param:
            param["for_seconds"] = self.interaction_delays.get("idle_status_foreground_notification", 15.0)
        self.visualizer.arbitrary_text_while_idle(param, with_text=False)

    def init_phase(self, phase: int, text: str = None):
        # The startup phases are texts (and a progress bar): there is no place for them here.
        self._log_not_shown("init_phase", (phase, text), {})

    def _is_area_enabled(self, area: str) -> bool:
        # The Visualizer is the one that knows the layout. Before it exists, nothing is shown.
        visualizer = getattr(self, "visualizer", None)
        return visualizer is not None and area in visualizer.enabled_areas

    def _allowed_groups(self) -> set[str]:
        """
        What the messages area shows: the groups of `lcd.messages.allowed`. Anything else is not shown.
        Not configured: a portrait screen shows the short texts and the errors; any other layout shows everything, as the DSI display does.
        """
        configured = self._xconfig.get(f"{self._config_prefix()}.messages.allowed", None)
        if configured is None:
            visualizer = getattr(self, "visualizer", None)
            if getattr(visualizer, "layout_profile", None) == "portrait":
                return set(self.DEFAULT_PORTRAIT_GROUPS)
            return set(self.FOREGROUND_GROUPS)
        if isinstance(configured, str) or not isinstance(configured, (list, tuple)):
            raise ValueError(f"'{self._config_prefix()}.messages.allowed' must be a list, got '{configured}'.")
        unknown = [group for group in configured if group not in self.FOREGROUND_GROUPS]
        if unknown:
            raise ValueError(f"'{self._config_prefix()}.messages.allowed' has unknown groups {unknown}. "
                             f"The available ones are: {', '.join(self.FOREGROUND_GROUPS)}.")
        return set(configured)

    def _is_protected_by_an_error(self, group: str | None) -> bool:
        """ An error is showing (see show_error) and this group would cover it. """
        return group in self.PROTECTED_BY_AN_ERROR and time.monotonic() < self._error_protected_until

    def _is_group_allowed(self, group: str) -> bool:
        allowed = self._allowed_groups()
        # Clearing the area goes with whatever is shown in it.
        return bool(allowed) if group == "clear" else group in allowed

    def _log_not_shown(self, name: str, args: tuple, kwargs: dict):
        detail = ""
        params = args[0] if args and isinstance(args[0], dict) else kwargs
        if isinstance(params, dict) and params.get("text"):
            detail = f": {params.get('text')}"
        elif args and isinstance(args[0], str):
            detail = f": {args[0]}"
        if name in self.WORTH_A_WARNING:
            self._xlog.warning(f"🟠 Not shown on the LCD (no messages area, or not allowed) [{name}]{detail}")
        else:
            self._log_debug(f"Not shown on the LCD (no area for it, or not allowed) [{name}]{detail}")


# The methods are made here, once, so every one of them has the same rule and none can be forgotten.
#   What the DSI display does not implement is made of the `XprocessDisplayCombined` methods that only raise: those are never called.
def _implemented_by_the_dsi_display(name: str):
    return DsiLcd.__dict__.get(name) if name in DsiLcd.__dict__ else None

for _group, _names in {**SpiLcd.FOREGROUND_GROUPS, "clear": SpiLcd.CLEAR_METHODS}.items():
    for _name in _names:
        _parent = _implemented_by_the_dsi_display(_name)
        setattr(SpiLcd, _name, _ignore_when_the_area_is_not_shown(_name, DisplayArea.MESSAGES, _parent, _group))
for _name in SpiLcd.STATUS_METHODS:
    _parent = _implemented_by_the_dsi_display(_name)
    setattr(SpiLcd, _name, _ignore_when_the_area_is_not_shown(_name, DisplayArea.STATUS, _parent))
del _name, _names, _group, _parent


def _show_error_and_protect_it(self, text: str, for_seconds: float = 3.0):
    """ An error that is shown keeps its place for as long as it lasts: the answers that come meanwhile are not shown over it. """
    shown = self._is_area_enabled(DisplayArea.MESSAGES) and self._is_group_allowed("error")
    result = _show_error_when_the_area_is_shown(self, text, for_seconds)
    if shown:
        self._error_protected_until = time.monotonic() + float(for_seconds or 0)
    return result


_show_error_when_the_area_is_shown = SpiLcd.show_error
_show_error_and_protect_it.__name__ = "show_error"
SpiLcd.show_error = _show_error_and_protect_it
