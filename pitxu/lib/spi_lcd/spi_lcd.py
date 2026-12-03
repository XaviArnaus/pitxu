from pitxu.lib.abstract.xprocess_display_combined import XprocessDisplayCombined
from pitxu.lib.canvas_v2.layout_info import DisplayArea
from pitxu.lib.dsi_lcd.dsi_lcd import DsiLcd
from pitxu.lib.spi_lcd.device_wrapper import DeviceWrapper


def _ignore_when_the_area_is_not_shown(name: str, area: str, parent):
    """
    The method `name`, that does what the parent does when the layout has a place for `area`, and nothing when it does not.

    A small screen has no area for the messages, the status or the buttons. What is meant for them is not an error,
    it is something that this screen does not show. The error messages are the exception: they are logged as warnings,
    so they are never lost.
    """
    def method(self, *args, **kwargs):
        if self._is_area_enabled(area):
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
    FOREGROUND_METHODS: tuple[str, ...] = (
        "show", "show_arbitrary_image_while_speaking", "splash_ready",
        "show_arbitrary_text_while_speaking", "show_arbitrary_text_while_announcing", "show_arbitrary_text_while_thinking",
        "show_arbitrary_text_while_networking",
        "show_arbitrary_icon_on_foreground", "show_arbitrary_icon_on_foreground_while_user_speaking",
        "show_arbitrary_text_on_foreground",
        "show_code_block", "show_code_block_while_speaking", "show_text_block", "show_text_block_while_speaking",
        "show_startup", "startup_with_phase", "show_error", "clear_foreground",
    )
    STATUS_METHODS: tuple[str, ...] = ("show_status_line", "clear_status")
    # What is logged as a warning when it is not shown: something went wrong and it is the only trace of it.
    WORTH_A_WARNING: tuple[str, ...] = ("show_error",)

    def get_process_name(self) -> str:
        return "SpiLcd"

    def _create_device(self):
        return DeviceWrapper(config=self._xconfig, params=self._xparams)

    def initialize(self):
        super(SpiLcd, self).initialize()
        self.log_summary("SPI LCD Layout", [
            ("profile", self.visualizer.layout_profile),
            ("areas shown", ", ".join(self.visualizer.enabled_areas)),
            ("rotation", f"{self._xconfig.get('lcd.rotate', 0)} degrees"),
        ])

    def show_arbitrary_text_while_idle(self, param: dict):
        # The idle status is a text (the network, the server...) and the sleeping animation. Without a place for the text,
        #   the animation is what says that it sleeps: it is shown for the same time, and the screen is blank the rest of it.
        if self._is_area_enabled(DisplayArea.MESSAGES):
            return super(SpiLcd, self).show_arbitrary_text_while_idle(param)
        self._xlog.info("👀 Showing the sleeping animation on the LCD while idle (there is no place for the text).")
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

    def _log_not_shown(self, name: str, args: tuple, kwargs: dict):
        detail = ""
        params = args[0] if args and isinstance(args[0], dict) else kwargs
        if isinstance(params, dict) and params.get("text"):
            detail = f": {params.get('text')}"
        elif args and isinstance(args[0], str):
            detail = f": {args[0]}"
        if name in self.WORTH_A_WARNING:
            self._xlog.warning(f"🟠 Not shown on the LCD (it has no messages area) [{name}]{detail}")
        else:
            self._log_debug(f"Not shown on the LCD (the layout has no area for it) [{name}]{detail}")


# The methods are made here, once, so every one of them has the same rule and none can be forgotten.
for _name in SpiLcd.FOREGROUND_METHODS:
    _parent = getattr(DsiLcd, _name, None) or getattr(XprocessDisplayCombined, _name)
    setattr(SpiLcd, _name, _ignore_when_the_area_is_not_shown(_name, DisplayArea.MESSAGES, _parent))
for _name in SpiLcd.STATUS_METHODS:
    _parent = getattr(DsiLcd, _name, None) or getattr(XprocessDisplayCombined, _name)
    setattr(SpiLcd, _name, _ignore_when_the_area_is_not_shown(_name, DisplayArea.STATUS, _parent))
del _name, _parent
