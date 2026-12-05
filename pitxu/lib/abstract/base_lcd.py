from pitxu.lib.abstract.xprocess_display_combined import XprocessDisplayCombined
from pitxu.lib.canvas_v2.canvas import Canvas
from pitxu.lib.canvas_v2.painter.paint_object import *
from pitxu.lib.canvas_v2.visualizer import Visualizer
from pitxu.lib.objects.point import Point

class BaseLcd(XprocessDisplayCombined):
    '''
    What every LCD display of Canvas V2 shares, inside a sub-process (child): the Visualizer paints on a Canvas and the
    device shows it. The displays (`DsiLcd`, `SpiLcd`) are siblings that inherit it and say what is theirs: the device,
    the name, the section of the config and, if they need it, what they do not show.
    '''

    # How this display is called in the logs ("DSI LCD", "SPI LCD").
    DISPLAY_NAME: str = "LCD"
    # The section of the config of this display when the Interaction does not say it (`device_config_prefix`).
    DEFAULT_CONFIG_PREFIX: str = None

    device = None
    canvas: Canvas = None
    visualizer: Visualizer = None
    _display_size: Point = None

    interaction_delays: dict[str, float] = None

    VERBOSE_DEBUG: bool = False

    def _config_prefix(self) -> str:
        """ The section of the config of this display. It is the name that the Interaction gave it (`dsi_lcd`, `lcd`...). """
        return self._xparams.get("device_config_prefix", self.DEFAULT_CONFIG_PREFIX)

    def _create_device(self):
        """ The device that handles the hardware (or its mock). Every display gives its own. """
        raise NotImplementedError("_create_device() must be implemented in LCD display subclasses.")

    def get_canvas_handler(self) -> Canvas | None:
        if self.canvas is not None:
            return self.canvas
        return None

    def initialize(self):
        self._xlog.info(f"Initializing {self.DISPLAY_NAME} Worker")

        # Just have the display size handy
        self._display_size = Point(self._xconfig.get(f"{self._config_prefix()}.size.x"), self._xconfig.get(f"{self._config_prefix()}.size.y"))
        self._xparams.set("screen_size", self._display_size)

        # The given device. It handles the interaction with the actual hardware or the mocking.
        self.device = self._create_device()
        self._xparams.set("device", self.device)
        # The canvas to draw on
        self.canvas = Canvas(config=self._xconfig, params=self._xparams)
        self._xparams.set("canvas", self.canvas)

        # Add the parent's shared memory manager to the params for the painter
        self._xparams.set("shared_memory", self._shared_memory)

        # The Visualizer that will handle the painting of the interactions on the canvas and device, using the Painter.
        # It expects in xparams:
        #   - interaction_delays: dict[str, float]: the delays to use for the different interactions, to be passed to the Painter and used in the painting objects.
        self.visualizer = Visualizer(config=self._xconfig, params=self._xparams)

        self.log_summary(f"{self.DISPLAY_NAME} Initialization", [
            ("Display Size", f"{self._display_size.x}x{self._display_size.y}")
        ])

        # Interaction delays
        self.interaction_delays = self._xparams.get("interaction_delays")
        self.log_summary(f"{self.DISPLAY_NAME} Interaction Delays", [(key, f"{value} seconds") for key, value in self.interaction_delays.items()])
    
    def initialize_from_main_process(self):
        self._xlog.info(f"Initializing {self.DISPLAY_NAME} Worker from Main Process")

        # Just have the display size handy
        self._display_size = Point(self._xconfig.get(f"{self._config_prefix()}.size.x"), self._xconfig.get(f"{self._config_prefix()}.size.y"))
        self._xparams.set("screen_size", self._display_size)

        # The canvas to draw on, but basically to let it be available in the main process
        # and deliver font sizes.
        self.canvas = Canvas(config=self._xconfig, params=self._xparams)
        self._xparams.set("canvas", self.canvas)

    def finish(self):
        self._xlog.info(f"Finalizing {self.DISPLAY_NAME} Worker")
        # The Visualizer closes the Painter, and with it the painting thread and its shared memory monitor.
        # It goes before the device: the painter may still be flushing to it.
        if getattr(self, "visualizer", None) is not None:
            self._log_debug(f"Closing {self.DISPLAY_NAME} Visualizer")
            try:
                self.visualizer.close()
            except Exception as e:
                self._xlog.error(f"🛑 Error closing the {self.DISPLAY_NAME} Visualizer: {e}")
        self._log_debug(f"Closing {self.DISPLAY_NAME} Canvas")
        self.canvas.close_canvas()
        self._log_debug(f"Closing {self.DISPLAY_NAME} Device")
        self.device.close()
        self._xlog.info(f"Done finishing {self.DISPLAY_NAME} Worker")

    # ------- Foreground functions ---------

    def show_arbitrary_text_while_speaking(self, param: dict):
        self._xlog.info(f"👀 Showing arbitrary text on {self.DISPLAY_NAME} while speaking.")

        self.visualizer.arbitrary_text_while_speaking(param)
    
    def show_arbitrary_text_while_announcing(self, param: dict):
        self._xlog.info(f"📣 Showing arbitrary text on {self.DISPLAY_NAME} while announcing.")

        self.visualizer.arbitrary_text_while_announcing(param)

    def show_arbitrary_text_while_thinking(self, param: dict):
        self._xlog.info(f"👀 Showing arbitrary text on {self.DISPLAY_NAME} while thinking.")

        self.visualizer.arbitrary_text_while_thinking(param)
    
    def show_arbitrary_text_while_idle(self, param: dict):
        self._xlog.info(f"👀 Showing arbitrary text on {self.DISPLAY_NAME} while idle.")

        if "for_seconds" not in param:
            param["for_seconds"] = self.interaction_delays.get("idle_status_foreground_notification", 15.0)

        self.visualizer.arbitrary_text_while_idle(param)
    
    def show_arbitrary_icon_on_foreground_while_user_speaking(self, param: dict):
        self._xlog.info(f"👀 Showing arbitrary icon on {self.DISPLAY_NAME} while the user is speaking.")

        self.visualizer.arbitrary_while_user_speaking(param)
    
    def show_arbitrary_text_on_foreground(self, param: dict):
        self._xlog.info(f"👀 Showing arbitrary text on {self.DISPLAY_NAME}.")
        
        if "for_seconds" not in param:
            param["for_seconds"] = self.interaction_delays.get("foreground_notification", 3.0)

        self.visualizer.arbitrary_text(param)

    def idle(self):
        pass
    
    # How long every error stays when `<display>.delays.error` is not configured.
    DEFAULT_ERROR_SECONDS: float = 5.0

    def _error_seconds(self) -> float:
        """ The time of every error: it comes from the config (`<display>.delays.error`), the callers do not choose it. """
        seconds = self.interaction_delays.get("error")
        return self.DEFAULT_ERROR_SECONDS if seconds is None else seconds

    def show_error(self, text: str):
        # Draw the error splash screen
        for_seconds = self._error_seconds()
        self._xlog.info(f"👀 Showing error screen for {for_seconds} seconds")

        param = {
            "text": text,
            "font_size": self.canvas.FONT_SIZE_MEDIUM,
            "font_header_size": self.canvas.FONT_SIZE_BIG,
            "for_seconds": for_seconds
        }

        self.visualizer.error(param)

    def show_code_block(self, param: dict):
        self._xlog.info(f"👀 Showing code block on {self.DISPLAY_NAME}.")
        
        # We receive "code" but we want "text".
        # If we fix this in the future (in the caller side), be prepared here.
        if "code" in param and "text" not in param:
            param["text"] = param["code"]
        if "for_seconds" not in param:
            param["for_seconds"] = self.interaction_delays.get("code_block", 10.0)

        self.visualizer.code_block(param)
    
    def show_code_block_while_speaking(self, param: dict):
        self._xlog.info(f"👀 Showing code block on {self.DISPLAY_NAME} while speaking.")

        # We receive "code" but we want "text".
        # If we fix this in the future (in the caller side), be prepared here.
        if "code" in param and "text" not in param:
            param["text"] = param["code"]
        
        self.visualizer.code_block_while_speaking(param)
    
    def show_text_block(self, param: dict):
        self._xlog.info(f"👀 Showing text block on {self.DISPLAY_NAME}.")
        
        if "for_seconds" not in param:
            param["for_seconds"] = self.interaction_delays.get("text_block", 10.0)

        self.visualizer.text_block(param)
    
    def show_text_block_while_speaking(self, param: dict):
        self._xlog.info(f"👀 Showing text block on {self.DISPLAY_NAME} while speaking.")
        
        self.visualizer.text_block_while_speaking(param)
    
    def show_startup(self, for_seconds = None):
        self._xlog.info(f"👀 Showing startup on {self.DISPLAY_NAME}.")

        param = None
        if for_seconds is not None:
            param = {
                "for_seconds": for_seconds
            }
        
        self.visualizer.startup_initial(param)
    
    def startup_with_phase(self, param: dict):
        phase = param.get("phase", 0)
        text = param.get("text", None)
        self._xlog.info(f"🚥 Showing init phase {phase} ({text if text else 'No text'}) on LCD")
        
        self.visualizer.startup_with_phase(param)

    # ------- Common functions ---------
    
    def clear(self):
        # Clear the display.
        # Passing the display size just in case we want to clear the mocked LCD, to have a black image of the correct size.
        self.device.clear(screen_size=(self._display_size.x, self._display_size.y))
        # The Painter composes only what changed: it has to know that the display is not what it left.
        self.visualizer.invalidate_screen()

    def soft_clear(self):
        self.clear_background()
        self.clear_animations()
        self.clear_foreground()
    
    def clear_status(self):
        self._xlog.info(f"Clearing {self.DISPLAY_NAME} status area.")
        # An empty list of entries paints the area empty.
        self.visualizer.show_status_line({"entries": []})

    def clear_background(self):
        self._xlog.info(f"Clearing {self.DISPLAY_NAME} background interaction.")
        self.visualizer.clear_background()
    
    def clear_foreground(self):
        self._xlog.info(f"Clearing {self.DISPLAY_NAME} foreground interaction.")
        self.visualizer.clear_foreground()


    # ------- Animations functions ---------

    def initialize_animations(self):
        self.visualizer.load_animations()

    def show_thinking(self):
        self._xlog.info(f"🤖 Showing thinking animation on {self.DISPLAY_NAME}.")
        self.visualizer.thinking()

    def show_animation_while_speaking(self, param: dict):
        self._xlog.info(f"🎞️ Showing animation [{param.get('animation')}] on {self.DISPLAY_NAME} while speaking.")
        self.visualizer.animation_while_speaking(param)

    def show_animation_while_announcing(self, param: dict):
        self._xlog.info(f"🎞️ Showing animation [{param.get('animation')}] on {self.DISPLAY_NAME} while announcing.")
        self.visualizer.animation_while_announcing(param)

    def show_animation_for_seconds(self, param: dict):
        self._xlog.info(f"🎞️ Showing animation [{param.get('animation')}] on {self.DISPLAY_NAME} for {param.get('for_seconds')}s.")
        self.visualizer.animation_for_seconds(param)

    def clear_animations(self):
        self._xlog.info(f"Clearing {self.DISPLAY_NAME} animations interaction.")
        self.visualizer.clear_animations()

    # ------- Background functions ---------

    def show_speaking(self):
        self._xlog.info(f"👄 Showing speaking effect on {self.DISPLAY_NAME}.")
        self.visualizer.speaking()

    def show_networking(self, with_animation: bool = True):
        self._xlog.info(f"🌐 Showing networking effect on {self.DISPLAY_NAME}" + ("." if with_animation else ", without its animation."))
        self.visualizer.networking(with_animation)

    def interaction_holding_percentage(self, percentage: int):
        self._xlog.info(f"🚥 Showing interaction holding percentage {percentage}% on {self.DISPLAY_NAME}")
        param = {
            "percentage": percentage
        }
        self.visualizer.holding_percentage(param)

    def interaction_holding_percentage_end(self):
        self._xlog.info(f"🚥 Ending interaction holding percentage on {self.DISPLAY_NAME}")
        self.visualizer.holding_percentage_end()

    def listening_started(self):
        self._xlog.info(f"👂 Showing the listening animation on {self.DISPLAY_NAME}")
        self.visualizer.listening_started()

    def listening_ended(self):
        self._xlog.info(f"👂 Ending the listening animation on {self.DISPLAY_NAME}")
        self.visualizer.listening_ended()
    
    # ------- Status functions ---------

    def show_status_line(self, param: dict):
        # Log only the entry just added, not the whole history.
        added = param.get("added", None)
        if added is not None:
            self._xlog.info(f"👀 Showing status line on {self.DISPLAY_NAME}: {added[0]} (color: {added[1]})")

        self.visualizer.show_status_line({"entries": param.get("entries", []), "wake_screen": param.get("wake_screen", True)})
