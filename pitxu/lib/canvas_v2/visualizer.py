import time

from pyxavi import Config, Dictionary
from pitxu.lib.abstract.device import Device
from pitxu.lib.abstract.pyxavi import PyXavi
from pitxu.lib.canvas_v2.canvas import Canvas
from pitxu.lib.canvas_v2.animations import Animations
from pitxu.lib.canvas_v2.idle_dimmer import IdleDimmer
from pitxu.lib.canvas_v2.layout_info import LayoutInfo, DisplayArea
from pitxu.lib.canvas_v2.macros.macros_animation import MacrosAnimation
from pitxu.lib.canvas_v2.macros.macros_background import MacrosBackground
from pitxu.lib.canvas_v2.macros.macros_buttons import MacrosButtons
from pitxu.lib.canvas_v2.macros.macros_foreground import MacrosForeground
from pitxu.lib.canvas_v2.macros.macros_status import MacrosStatus
from pitxu.lib.canvas_v2.macros.macros_layout import MacrosLayout
from pitxu.lib.canvas_v2.macros.macros_overlay import MacrosOverlay
from pitxu.lib.canvas_v2.painter.painter import Painter, PainterQueue
from pitxu.lib.canvas_v2.painter.painting_command import OverallCommand, ForegroundCommand, StatusCommand, ButtonsCommand, BackgroundCommand, AnimationsCommand
from pitxu.lib.canvas_v2.painter.paint_object import PaintObject, BasePaint, ForegroundPaint, BackgroundPaint, OverallPaint, StatusPaint, AnimationPaint, ButtonsPaint
from pitxu.lib.canvas_v2.buttons import BUTTONS, COLUMN_TO_DISPLAY_AREA
from pitxu.lib.objects.point import Point

from definitions import (
    SHARED_SPEAKER_BUSY,
    SHARED_ANNOUNCEMENT_BUSY,
    SHARED_CHATBOT_BUSY,
    SHARED_DSI_LCD_IDLE_MODE,
    SHARED_NETWORK_BUSY,
    SHARED_TRANSCRIBER_BUSY,
    SHARED_SPEAKER_LEVEL,
)
from pitxu.lib.objects.rectangle import Rectangle
from pitxu.lib.objects.size import Size

class Visualizer(PyXavi):
    """
    This is the entry point for the visualization work.
    It is meant to be instantiated by the display-dependant-xprocess class (dsi_lcd, ...),
        so visualization engine (canvas, macros, painter, ...) can be shared across different display implementations.
    """

    device: Device = None
    canvas: Canvas = None
    painter: Painter = None
    macros_layout: MacrosLayout = None
    macros_overlay: MacrosOverlay = None
    macros_foreground: MacrosForeground = None
    macros_status: MacrosStatus = None
    macros_background: MacrosBackground = None
    macros_animation: MacrosAnimation = None
    macros_buttons: MacrosButtons = None
    animations: Animations = None
    idle_dimmer: IdleDimmer | None = None

    interaction_delays: dict[str, float] = None
    layout_info: dict[str, dict[str, Rectangle]] = None
    display_size: Point = None
    animation_sizes_per_display_area: dict[str, Size] = None

    DEFAULT_FOREGROUND_MAINTAIN_SECONDS: float = 5.0

    BUTTONS_COLUMN_TO_QUEUE: dict[str, str] = {
        "left": PainterQueue.BUTTONS_LEFT,
        "right": PainterQueue.BUTTONS_RIGHT,
    }

    VERBOSE_DEBUG: bool = False

    def __init__(self, config: Config, params: Dictionary):
        super(Visualizer, self).init_pyxavi(config, params)

        # The display size depends on the display implementation, so it should be provided by the display-dependant-xprocess class (dsi_lcd, ...).
        if params.key_exists("display_size"):
            self._display_size = params.get("display_size")
            params.set("screen_size", self._display_size)

        elif params.key_exists("screen_size"):
            self._display_size = params.get("screen_size")

        else:
            raise ValueError("'display_size' or 'screen_size' parameter is required for Visualizer.")
        
        # The device is also display-dependant, so it should be provided by the display-dependant-xprocess class (dsi_lcd, ...).
        if params.key_exists("device"):
            self.device = params.get("device")

        else:
            raise ValueError("'device' parameter is required for Visualizer.")
        
        # We instantiate now the generic stuff that we need from here on.
        # Canvas needs:
        #   - device_config_prefix: to read the specific configuration for the canvas ("dsi_lcd", ...)
        #   - screen_size: to know the size of the canvas to create. Can also read from the config.
        #   - font_file: to be instantiate the fonts in every needed size. Can also read from the config.
        #   - color_mode: to know if we need to create RGBA or RGB images. Can also read from the config.
        self.canvas = Canvas(config, params)
        params.set("canvas", self.canvas)

        # LayoutInfo needs:
        #   - canvas: to know where to paint to.
        layout_info_class: LayoutInfo = LayoutInfo(config, params)
        self.layout_info = layout_info_class.get_layout_info()
        # What this layout shows: the display asks it to know what to ignore (a small screen shows only two areas).
        self.layout_profile: str = layout_info_class.get_profile()
        self.enabled_areas: list[str] = layout_info_class.get_enabled_areas()
        params.set("layout_info_class", layout_info_class)
        params.set("layout_info", self.layout_info)
        
        # Animations needs:
        #   - Layout info: to calculate the size to which we need to resize the animation frames, based on the display area sizes.
        self.animation_sizes_per_display_area = self._prepare_animation_sizes()
        params.set("animation_sizes", self.animation_sizes_per_display_area.values())
        self.animations = Animations(config, params)
        params.set("animations", self.animations)

        # All Macros need:
        #   - canvas: to know where to paint to.
        #   - layout_info_class: to know the layout of the screen and where to paint the different interactions.
        #   - animations: to be able to use the loaded animations in the macros that need them.
        self.macros_layout = MacrosLayout(config, params)
        self.macros_overlay = MacrosOverlay(config, params)
        self.macros_foreground = MacrosForeground(config, params)
        self.macros_status = MacrosStatus(config, params)
        self.macros_background = MacrosBackground(config, params)
        self.macros_animation = MacrosAnimation(config, params)
        self.macros_buttons = MacrosButtons(config, params)

        # The painter is the one that will control the painting loop and trigger the macros to paint.
        # It needs:
        #   - canvas: to know where to paint to.
        #   - layout_info: to know the layout of the screen and where to paint the different interactions.
        #   - layout_position_to_queue_name: to know where to queue the different interactions based on their layout position.
        #   - drawing_callbacks: to know which macros to trigger for each interaction type.
        #   - painter_queues: to know the queues to use for the different interactions.
        #   - exception_loop_interactions: to know the interactions that will not be considered in the loop execution time calculation.
        #   - painter_queues_with_paints_that_slows_down_the_loop: to know which queues we should consider that their paints can slow down the loop, to be able to log warnings when the loop is taking too long, and identify which interaction is causing it.
        params.set("drawing_callbacks", {
            "foreground_frame":  {
                "callback": self.macros_layout.draw_foreground_frame,
                "parameters": {
                    "padding": 10,
                    "radius": 10,
                }
            },
            "overlay_frame": {
                "callback": self.macros_layout.draw_overall_full_frame,
                "parameters": {
                    "padding": 10,
                    "radius": 10,
                    "frame_color": self.canvas.COLOR_WHITE,
                    "opacity": 0.75,
                }
            },
            "base_frame_for_display_area": {
                "callback": self.macros_layout.base_frame_for_display_area,
                "parameters": {
                    "display_area": DisplayArea.OVERALL,
                }
            },
            "soft_full_clear": {
                "callback": self.macros_layout.soft_full_clear,
                "parameters": {}
            },
            "display": {
                "callback": self.device.display,
                "parameters": {}
            },
        })
        params.set("layout_position_to_queue_name", {
            DisplayArea.ANIMATIONS: PainterQueue.ANIMATIONS,
            DisplayArea.BACKGROUND: PainterQueue.BACKGROUND,
            DisplayArea.MESSAGES: PainterQueue.FOREGROUND,
            DisplayArea.STATUS: PainterQueue.STATUS,
            DisplayArea.BUTTONS_LEFT: PainterQueue.BUTTONS_LEFT,
            DisplayArea.BUTTONS_RIGHT: PainterQueue.BUTTONS_RIGHT,
            DisplayArea.OVERALL: PainterQueue.OVERALL
        })
        # ⚠️ The ORDER here is the painting order, from the bottom layer to the top one.
        #   - OVERALL has to be the LAST one: it covers the whole screen (overlays, code and text blocks).
        #   - Anything new that has its own display area goes BEFORE OVERALL, otherwise it would paint over the overlays.
        params.set("painter_queues", [
            PainterQueue.BACKGROUND,
            PainterQueue.ANIMATIONS,
            PainterQueue.STATUS,
            PainterQueue.FOREGROUND, 
            PainterQueue.BUTTONS_LEFT,
            PainterQueue.BUTTONS_RIGHT,
            PainterQueue.OVERALL,
        ])
        params.set("painter_exception_loop_interactions", {
            PainterQueue.BACKGROUND: [BackgroundCommand.SPEAKING, BackgroundCommand.NETWORKING],
            PainterQueue.ANIMATIONS: [AnimationsCommand.THINKING]
        })
        # The queues in which a paint is static and don't need fast loop iterations.
        # ⚠️ A persistent paint in any queue NOT listed here (like the buttons panel) prevents the loop from slowing down.
        params.set("painter_queues_with_paints_that_slow_down_the_loop", [
            PainterQueue.FOREGROUND,
            PainterQueue.STATUS,
            PainterQueue.OVERALL,
            PainterQueue.BUTTONS_LEFT,
            PainterQueue.BUTTONS_RIGHT
        ])
        # The queues whose area shows nothing (it is not shown in this layout, or it goes over another area, like the messages
        #   over the animations): with nothing to paint, they put nothing on the screen instead of merging an empty frame every time.
        params.set("painter_queues_without_empty_frame", self._queues_without_empty_frame(
            params.get("layout_position_to_queue_name"), self.enabled_areas, layout_info_class.messages_in_top()))
        self.painter = Painter(config, params)

        self.interaction_delays = params.get("interaction_delays", {})

        logging_parts = [
            ("display_size", self._display_size),
            ("device", self.device.__class__.__name__),
            ("canvas", self.canvas.__class__.__name__),
            ("macros_layout", self.macros_layout.__class__.__name__),
            ("macros_overlay", self.macros_overlay.__class__.__name__),
            ("macros_foreground", self.macros_foreground.__class__.__name__),
            ("macros_status", self.macros_status.__class__.__name__),
            ("macros_background", self.macros_background.__class__.__name__),
            ("macros_animation", self.macros_animation.__class__.__name__),
            ("drawing_callbacks", list(params.get("drawing_callbacks", {}).keys())),
            ("layout_position_to_queue_name", params.get("layout_position_to_queue_name", {})),
            ("painter_queues", params.get("painter_queues", [])),
            ("painter_exception_loop_interactions", params.get("painter_exception_loop_interactions", {})),
            ("painter_queues_with_paints_that_slow_down_the_loop", params.get("painter_queues_with_paints_that_slow_down_the_loop", [])),
            ("interaction_delays", self.interaction_delays),
        ]
        for display_area, size in self.animation_sizes_per_display_area.items():
            logging_parts.append((f"Animation Size for {display_area}", size))
        self.log_summary("Visualizer initialized", logging_parts, attend_verbose_debug_flag=True)

        # ⚠️ There has to be a list of shared memory flags that we monitor forever, and the related callbacks never get removed.
        # Examples:
        #   - SHARED_SPEAKER_BUSY: to trigger the speaking animation when the speaker is busy.
        #   - SHARED_CHATBOT_BUSY: to trigger the thinking animation when the chatbot is busy.
        #   - SHARED_DSI_LCD_IDLE_MODE: to trigger the idle animation when the DSI LCD is in idle mode.
        #   - SHARED_NETWORK_BUSY: to trigger a network animation when the network is busy for too long.
        #   - other status-like flags that we want to monitor to trigger some visualization when they are activated.
        # The idea is to set them up only once here, in the Visualizer, and never worry about them again, without needing to set them up on every interaction that needs them.
        # The buttons only exist where the layout has their areas (a small screen may show none).
        if DisplayArea.BUTTONS_LEFT in self.enabled_areas or DisplayArea.BUTTONS_RIGHT in self.enabled_areas:
            self._setup_buttons_monitoring()
        else:
            self._xlog.info("The layout has no areas for buttons: they are not monitored.")
        self._setup_countdown_cleanup()
        self._setup_idle_dimming()

        self._xlog.debug("Initialized Visualizer.")
    
    @staticmethod
    def _queues_without_empty_frame(layout_position_to_queue_name: dict, enabled_areas: list, messages_in_top: bool) -> list:
        """
        The queues that put nothing on the screen when they have nothing to paint (see Painter):
          - OVERALL, always.
          - The ones whose area is not shown in this layout: they are a 1px stub.
          - The messages (FOREGROUND) when they go over the animations: an empty frame there would cover them.
        Every area of the grid layouts is shown, so there it is only OVERALL.
        """
        queues = [PainterQueue.OVERALL]
        for display_area, queue_name in layout_position_to_queue_name.items():
            if queue_name in queues:
                continue
            not_shown = display_area not in enabled_areas
            over_the_animations = messages_in_top and display_area == DisplayArea.MESSAGES
            if not_shown or over_the_animations:
                queues.append(queue_name)
        return queues

    def load_animations(self):
        # It takes time, and because the Visualizer is loaded with the display, 
        #   which is loaded during the initialization of the Interactions, 
        #   which is the very first thing to do in main,
        # We individualize it outside so we can print something before 
        #   and don't let the user with a black screen meanwhile.
        # Then, it's mandatory to be called through a XprocessAction

        self._xlog.info("Loading animations in Visualizer...")
        self.animations.load_animations()
        self._xlog.info("Animations loaded in Visualizer.")
    
    def close(self):
        self._xlog.debug("Closing Visualizer...")
        # Whatever the state, the screen is left at its normal brightness.
        if self.idle_dimmer is not None:
            self.idle_dimmer.restore()
        self.painter.close()
        self.canvas.close_canvas()
        self._xlog.debug("Visualizer closed.")
    
    def _prepare_animation_sizes(self):

        # Only the display areas that draw animations need their frames prepared (and cached on disk).
        # A size that was not prepared still works, but it is resized on demand and kept in memory only.
        display_areas_with_animations = self._xconfig.get("animations.display_areas", [DisplayArea.ANIMATIONS])

        animation_sizes_per_display_area = {}
        for display_area, rectangle in self.layout_info["relative"].items():
            if display_area not in display_areas_with_animations:
                continue

            # Calculate the size to draw the frame, based on the layout info and the size of the frame.
            width = rectangle.point_2.x - rectangle.point_1.x
            height = rectangle.point_2.y - rectangle.point_1.y

            # Also, we want to keep the aspect ratio of the original GIF, but resized to fit inside the given width and height.
            # Assuming here that:
            #   - The animation is squared
            # original_width, original_height = animation.frames[0].size
            aspect_ratio = 1.0
            if width / height > aspect_ratio:
                # We are limited by the height, we need to calculate the width based on the aspect ratio.
                desired_height_gif = height
                desired_width_gif = int(height * aspect_ratio)
            else:
                # We are limited by the width, we need to calculate the height based on the aspect ratio.
                desired_width_gif = width
                desired_height_gif = int(width / aspect_ratio)
            # Apply a final correction factor to make sure it fits into the display area, 
            # taking in account some padding and the rounded corners of the LCD.
            correction_factor = 0.8
            desired_width_gif = int(desired_width_gif * correction_factor)
            desired_height_gif = int(desired_height_gif * correction_factor)

            animation_sizes_per_display_area[display_area] = Size(desired_width_gif, desired_height_gif)

        return animation_sizes_per_display_area
    
    # We need to place here the methods that trigger the visualization. 
    # They are meant to encapsulate the Paint creation with all the Painter parameters, 
    # leaving a simple interface to trigger from the dsi_lcd or other display-dependant-xprocess class.

    # TODO: Notes for a the next iteration on the implementation:
    #   - When the `for_seconds` is not provided, the `ignore_maintain_time` is always True, False otherwise.
    #       Therefore, we could simplify the implementation controlling both inside (in the engine itself)
    #   - Apparently, all foreground have `final_screen_clearing=True` and `remove_interaction_after_painting=True`.
    #       Do we want to keep it flexible or just set it as default for all foreground paints?

    # ---- FOREGROUND PAINTS ----

    def arbitrary_text(self, params: dict):

        self.painter.paint(
            PaintObject(
                paints_by_queue={
                    PainterQueue.FOREGROUND: ForegroundPaint(
                        name="ArbitraryContentForegroundPaint",
                        command=ForegroundCommand(ForegroundCommand.ARBITRARY_TEXT_ICON),

                        drawing_callback=self.macros_foreground.draw_arbitrary_text_with_icon,
                        drawing_callback_parameters=params,

                        maintain_paint_for_seconds=params.get("for_seconds", self.DEFAULT_FOREGROUND_MAINTAIN_SECONDS),

                        # final_screen_clearing=True,
                        # remove_interaction_after_painting=True,
                        ignore_maintain_time=False
                    )
                }
            )
        )

    def _arbitrary_text_while_flag(self, params: dict, name: str, flag: int) -> ForegroundPaint:
        """ The foreground paint of an arbitrary text with an icon, that lives while the flag is up. """
        return ForegroundPaint(
            name=name,
            command=ForegroundCommand(ForegroundCommand.ARBITRARY_TEXT_ICON),

            while_shared_memory_flag=flag,
            while_shared_memory_flag_value=True,

            drawing_callback=self.macros_foreground.draw_arbitrary_text_with_icon,
            drawing_callback_parameters=params,

            # final_screen_clearing=True,
            # remove_interaction_after_painting=True,
            # ignore_maintain_time=True
        )

    def arbitrary_text_while_speaking(self, params: dict):

        self.painter.paint(
            PaintObject(
                paints_by_queue={
                    PainterQueue.FOREGROUND: self._arbitrary_text_while_flag(
                        params, "ArbitraryContentWhileSpeakingForegroundPaint", SHARED_SPEAKER_BUSY)
                }
            )
        )
    
    def arbitrary_text_while_thinking(self, params: dict):

        self.painter.paint(
            PaintObject(
                paints_by_queue={
                    PainterQueue.FOREGROUND: ForegroundPaint(
                        name="ArbitraryContentWhileThinkingForegroundPaint",
                        command=ForegroundCommand(ForegroundCommand.ARBITRARY_TEXT_ICON),

                        while_shared_memory_flag=SHARED_CHATBOT_BUSY,
                        while_shared_memory_flag_value=True,

                        drawing_callback=self.macros_foreground.draw_arbitrary_text_with_icon,
                        drawing_callback_parameters=params,

                        # final_screen_clearing=True,
                        # remove_interaction_after_painting=False,
                        # ignore_maintain_time=True
                    )
                }
            )
        )
    
    def arbitrary_text_while_idle(self, params: dict, with_text: bool = True):
        """
        The idle status: a text in the foreground, and the sleeping animation in the animations area, for as long as the idle
        mode lasts (and at most `for_seconds`).

        Args:
            with_text: False for a screen that has no place for the text: only the sleeping animation is shown.
        """

        paints_by_queue = {
                    PainterQueue.FOREGROUND: ForegroundPaint(
                        name="ArbitraryContentWhileIdleForegroundPaint",
                        command=ForegroundCommand(ForegroundCommand.ARBITRARY_TEXT_ICON),

                        while_shared_memory_flag=SHARED_DSI_LCD_IDLE_MODE,
                        while_shared_memory_flag_value=True,

                        drawing_callback=self.macros_foreground.draw_arbitrary_text_with_icon,
                        drawing_callback_parameters=params,

                        maintain_paint_for_seconds=params.get("for_seconds", self.DEFAULT_FOREGROUND_MAINTAIN_SECONDS),

                        show_during_idle_mode=True,

                        # final_screen_clearing=True,
                        # remove_interaction_after_painting=True,
                        ignore_maintain_time=False,
                    ),
                    PainterQueue.ANIMATIONS: AnimationPaint(
                        name="IdleAnimationPaint",
                        command=AnimationsCommand(AnimationsCommand.IDLE),

                        while_shared_memory_flag=SHARED_DSI_LCD_IDLE_MODE,
                        while_shared_memory_flag_value=True,

                        # This sets the last iteration, so keep in mind that it counts starting from index `0`, so it is actually the total number of frames - 1.
                        loop_iterations=self.animations.get_animation("sleeping").get_frame_count() - 1,

                        maintain_paint_for_seconds=params.get("for_seconds", self.DEFAULT_FOREGROUND_MAINTAIN_SECONDS),
                        delay_between_frames=self.interaction_delays.get("idle", 0.1),

                        show_during_idle_mode=True,

                        drawing_callback=self.macros_animation.merge_animation,
                        drawing_callback_parameters={**params, "animation": "sleeping"},
                        cache_control_parameters=["current_loop_iteration"],
                    )
        }
        if not with_text:
            del paints_by_queue[PainterQueue.FOREGROUND]

        self.painter.paint(PaintObject(paints_by_queue=paints_by_queue))
    
    def arbitrary_while_user_speaking(self, params: dict):

        self.painter.paint(
            PaintObject(
                paints_by_queue={
                    PainterQueue.FOREGROUND: ForegroundPaint(
                        name="ArbitraryContentWhileUserSpeakingForegroundPaint",
                        command=ForegroundCommand(ForegroundCommand.ARBITRARY_TEXT_ICON),

                        while_shared_memory_flag=SHARED_TRANSCRIBER_BUSY,
                        while_shared_memory_flag_value=True,

                        drawing_callback=self.macros_foreground.draw_arbitrary_text_with_icon,
                        drawing_callback_parameters=params,

                        maintain_paint_for_seconds=params.get("for_seconds", self.DEFAULT_FOREGROUND_MAINTAIN_SECONDS),

                        # final_screen_clearing=True,
                        # remove_interaction_after_painting=True,
                        ignore_maintain_time=False
                    )
                }
            )
        )
    
    def _show_error_animation(self, for_seconds: float):
        """
        The animation of an error (`animations.error`, none if not set) in the animations area, for as long as the error is shown.
        Whatever animation was there without a flag (the listening or the waiting one) gives way: the painter replaces it.
        """
        animation_name = self._animation_name("animations.error")
        if animation_name is None:
            return
        paint = self._animation_paint(self.ERROR_PAINT_NAME, AnimationsCommand.ERROR, animation_name, "emotion", for_seconds=for_seconds)
        self.painter.paint(PaintObject(paints_by_queue={PainterQueue.ANIMATIONS: paint}))

    NOTICE_PAINT_NAME: str = "NoticeAnimationPaint"

    def animation_for_seconds(self, params: dict):
        """
        Shows an animation in the animations area for a time (a notice, like "the connection is back"). It takes the place
        of whatever animation stays there without a flag (the painter replaces it); then the area is cleared.

        Args:
            params: "animation" is the name of an animation of `animations.map` or `animations.composites` (None or empty:
                nothing is shown), "for_seconds" how long.
        """
        name = params.get("animation", None)
        try:
            self.animations.get_animation(name)
        except Exception as e:
            if name:
                self._xlog.warning(f"🟠 Cannot show the animation [{name}] for some seconds: {e}")
            return
        paint = self._animation_paint(self.NOTICE_PAINT_NAME, AnimationsCommand.NOTICE, name, "emotion",
                                      for_seconds=params.get("for_seconds", self.DEFAULT_FOREGROUND_MAINTAIN_SECONDS))
        self.painter.paint(PaintObject(paints_by_queue={PainterQueue.ANIMATIONS: paint}))

    def error(self, params: dict):

        self._show_error_animation(params.get("for_seconds", self.DEFAULT_FOREGROUND_MAINTAIN_SECONDS))
        self.painter.paint(
            PaintObject(
                paints_by_queue={
                    PainterQueue.FOREGROUND: ForegroundPaint(
                        name="ErrorForegroundPaint",
                        command=ForegroundCommand(ForegroundCommand.ARBITRARY_TEXT_ICON),

                        drawing_callback=self.macros_foreground.draw_arbitrary_text_with_icon,
                        drawing_callback_parameters={
                            "text": params.get("text", ""),
                            "icon": "❌",
                            "font_size": params.get("font_size", 24),
                            "header": "Error",
                            "font_header_size": params.get("font_header_size", 32),
                            "padding": params.get("padding", 5)
                        },

                        maintain_paint_for_seconds=params.get("for_seconds", self.DEFAULT_FOREGROUND_MAINTAIN_SECONDS),

                        # final_screen_clearing=True,
                        # remove_interaction_after_painting=True,
                        ignore_maintain_time=False
                    )
                }
            )
        )
    
    def startup_initial(self, params: dict):

        self.painter.paint(
            PaintObject(
                paints_by_queue={
                    PainterQueue.FOREGROUND: ForegroundPaint(
                        name=f"StartupInitialForegroundPaint",
                        command=ForegroundCommand(ForegroundCommand.STARTUP),

                        drawing_callback=self.macros_foreground.draw_startup,
                        drawing_callback_parameters=params,

                        maintain_paint_for_seconds=self.interaction_delays.get("startup_splash", self.DEFAULT_FOREGROUND_MAINTAIN_SECONDS),

                        # final_screen_clearing=True,
                        # remove_interaction_after_painting=False,
                    )
                }
            )
        )
    
    def startup_with_phase(self, params: dict):

        self.painter.paint(
            PaintObject(
                paints_by_queue={
                    PainterQueue.FOREGROUND: ForegroundPaint(
                        name=f"StartupWithPhaseForegroundPaint",
                        command=ForegroundCommand(ForegroundCommand.STARTUP_WITH_PHASE),

                        drawing_callback=self.macros_foreground.draw_startup,
                        drawing_callback_parameters=params,
                        # cache_control_parameters=["phase"],

                        # final_screen_clearing=True,
                        # remove_interaction_after_painting=False,
                        overwrite_current_interaction_with_same_type = True,
                    ),
                    PainterQueue.STATUS: StatusPaint(
                        name=f"StartupWithPhaseStatusPaint",
                        command=StatusCommand(StatusCommand.STARTUP_WITH_PHASE),

                        drawing_callback=self.macros_status.draw_combined_init_phase,
                        drawing_callback_parameters=params,
                        cache_control_parameters=["phase"],

                        # ⚠️ When it gets removed after the time, a full clear is performed.
                        # TODO: THIS NEEDS TO BE FIXED, BECAUSE IT CAUSES A FLICKER WHEN THE PHASES ARE CHANGING, AND ALSO IT CAN CAUSE PROBLEMS IF WE WANT TO KEEP THE STATUS PAINTED AFTER THE STARTUP PHASES.
                        # It has to do with the hack for the idle mode. 
                        # What should happen is that there is a specific parameter to clean after removing 
                        #   due to the maintain_paint_for_seconds, or challenge the current approach for 
                        #   final_screen_clearing_needed and final_area_clearing_needed
                        # maintain_paint_for_seconds=params.get("for_seconds", self.DEFAULT_FOREGROUND_MAINTAIN_SECONDS),

                        # final_screen_clearing=True,
                        # remove_interaction_after_painting=False,
                        overwrite_current_interaction_with_same_type = True,
                    )
                }
            )
        )
    
    # ---- OVERALL PAINTS ----
    
    def code_block(self, params: dict):

        self.painter.paint(
            PaintObject(
                paints_by_queue={
                    PainterQueue.OVERALL: OverallPaint(
                        name="CodeBlockOverallPaint",
                        command=OverallCommand(OverallCommand.CODE_BLOCK),

                        drawing_callback=self.macros_overlay.draw_code_block,
                        drawing_callback_parameters={
                            "text": params.get("text", ""),
                            # "font_size": params.get("font_size", 20),
                            # "padding": params.get("padding", 5)
                        },

                        maintain_paint_for_seconds=params.get("for_seconds", self.DEFAULT_FOREGROUND_MAINTAIN_SECONDS),

                        # final_screen_clearing=True,
                        # remove_interaction_after_painting=True,
                        ignore_maintain_time=False
                    )
                }
            )
        )
    
    def code_block_while_speaking(self, params: dict):

        self.painter.paint(
            PaintObject(
                paints_by_queue={
                    PainterQueue.OVERALL: OverallPaint(
                        name="CodeBlockWhileSpeakingOverallPaint",
                        command=OverallCommand(OverallCommand.CODE_BLOCK),

                        while_shared_memory_flag=SHARED_SPEAKER_BUSY,
                        while_shared_memory_flag_value=True,

                        drawing_callback=self.macros_overlay.draw_code_block,
                        drawing_callback_parameters={
                            "text": params.get("text", ""),
                            # "font_size": params.get("font_size", 20),
                            # "padding": params.get("padding", 5)
                        },

                        # final_screen_clearing=True,
                        # remove_interaction_after_painting=True,
                        # ignore_maintain_time=True
                    )
                }
            )
        )
    
    def text_block(self, params: dict):

        self.painter.paint(
            PaintObject(
                paints_by_queue={
                    PainterQueue.OVERALL: OverallPaint(
                        name="TextBlockOverallPaint",
                        command=OverallCommand(OverallCommand.TEXT_BLOCK),

                        drawing_callback=self.macros_overlay.draw_text_block,
                        drawing_callback_parameters={
                            "text": params.get("text", ""),
                            # "font_size": params.get("font_size", 20),
                            # "padding": params.get("padding", 5)
                        },

                        maintain_paint_for_seconds=params.get("for_seconds", self.DEFAULT_FOREGROUND_MAINTAIN_SECONDS),

                        # final_screen_clearing=True,
                        # remove_interaction_after_painting=True,
                        ignore_maintain_time=False
                    )
                }
            )
        )
    
    def text_block_while_speaking(self, params: dict):

        self.painter.paint(
            PaintObject(
                paints_by_queue={
                    PainterQueue.OVERALL: OverallPaint(
                        name="TextBlockWhileSpeakingOverallPaint",
                        command=OverallCommand(OverallCommand.TEXT_BLOCK),

                        while_shared_memory_flag=SHARED_SPEAKER_BUSY,
                        while_shared_memory_flag_value=True,

                        drawing_callback=self.macros_overlay.draw_text_block,
                        drawing_callback_parameters={
                            "text": params.get("text", ""),
                            # "font_size": params.get("font_size", 20),
                            # "padding": params.get("padding", 5)
                        },

                        # final_screen_clearing=True,
                        # remove_interaction_after_painting=True,
                        # ignore_maintain_time=True
                    )
                }
            )
        )
    
    # ---- COMMON PAINTS ----

    def clear_foreground(self):

        self.painter.paint(
            PaintObject(
                paints_by_queue={
                    PainterQueue.FOREGROUND: ForegroundPaint(
                        name="ClearForegroundPaint",
                        command=ForegroundCommand(ForegroundCommand.CLEAR),

                    drawing_callback=self.macros_layout.base_frame_for_display_area,
                    drawing_callback_parameters={
                        "display_area": DisplayArea.MESSAGES,
                    },

                        # final_screen_clearing=False,
                        # Clearing is taking something off the screen: it must be drawn in the idle mode too, or what was there stays
                        #   (like the last frame of the mouth) until something else is drawn. It does not wake a blank screen.
                        show_during_idle_mode=True,
                        remove_interaction_after_painting=True
                    )
                }
            )
        )
    
    def invalidate_screen(self):
        """ Tells the Painter that the display was changed from outside (it was cleared directly): it will send the whole screen next time. """
        self.painter.invalidate_screen()

    def clear_background(self):

        self.painter.paint(
            PaintObject(
                paints_by_queue={
                    PainterQueue.BACKGROUND: BackgroundPaint(
                        name="ClearBackgroundPaint",
                        command=BackgroundCommand(BackgroundCommand.CLEAR),

                        drawing_callback=self.macros_layout.base_frame_for_display_area,
                        drawing_callback_parameters={
                            "display_area": DisplayArea.BACKGROUND,
                        },

                        # final_screen_clearing=False,
                        # Clearing is taking something off the screen: it must be drawn in the idle mode too, or what was there stays
                        #   (like the last frame of the mouth) until something else is drawn. It does not wake a blank screen.
                        show_during_idle_mode=True,
                        remove_interaction_after_painting=True
                    )
                }
            )
        )

    def clear_animations(self):

        self.painter.paint(
            PaintObject(
                paints_by_queue={
                    PainterQueue.ANIMATIONS: BasePaint(
                        name="ClearAnimationsPaint",
                        command=AnimationsCommand(AnimationsCommand.CLEAR),

                        drawing_callback=self.macros_layout.base_frame_for_display_area,
                        drawing_callback_parameters={
                            "display_area": DisplayArea.ANIMATIONS,
                        },

                        # Clearing is taking something off the screen: it must be drawn in the idle mode too, or what was there stays
                        #   (like the last frame of the mouth) until something else is drawn. It does not wake a blank screen.
                        show_during_idle_mode=True,
                        remove_interaction_after_painting=True
                    )
                }
            )
        )

    # ---- BACKGROUND PAINTS ----

    def _speaking_animation_follows_audio(self) -> bool:
        """
        The speaking animation can follow the level of the audio being played (VU meter) instead of looping on a timer.
        Config: text-to-speech.speaking_animation = loop | vu. A mocked TTS has no audio to follow, so it always loops.
        """
        return self._xconfig.get("text-to-speech.speaking_animation", "loop") == "vu" \
            and not self._xconfig.get("text-to-speech.mock", True)

    def _speaker_level_provider(self) -> callable:
        """
        Builds the callable the painter evaluates on every iteration to get the speaker level,
        quantized to 0-4 (the mouth frames), so it can be used as a cache key.
        The shared memory values are attached lazily, once, the first time the level is read.
        """
        shared_memory = self.painter.get_painter_shared_memory().get_shared_memory_manager()
        attached = {"done": False}
        failing = {"now": False}
        last = {"frame": None, "time": time.monotonic()}

        def read_level() -> float:
            """ The level, 0.0 (mouth closed) if it cannot be read: a failing read must not take the painter down. """
            try:
                if not attached["done"]:
                    shared_memory.attach_shared_memory_values_if_needed()
                    attached["done"] = True
                level = shared_memory.read_shared_memory_value(SHARED_SPEAKER_LEVEL) or 0.0
                failing["now"] = False
                return level
            except Exception as e:
                # Said once per streak of failures: the painter asks at every frame.
                if not failing["now"]:
                    self._xlog.warning(f"🟠 The speaker level could not be read ({type(e).__name__}: {e}), the mouth stays closed. Attaching again.")
                failing["now"] = True
                try:
                    shared_memory.reattach_shared_memory_values()
                except Exception as reattach_error:
                    self._xlog.warning(f"🟠 Could not attach the speaker level again: {reattach_error}")
                    attached["done"] = False
                return 0.0

        def provider() -> int:
            level = read_level()
            frame = max(0, min(4, round(level * 4)))
            # Tuning aid: only logs when the frame changes, with the time since the previous change.
            if frame != last["frame"]:
                now = time.monotonic()
                self._log_debug(f"Speaker level read by the painter: frame {last['frame']} -> {frame} "
                                f"(raw {level:.2f}, {now - last['time']:.3f}s since last change)")
                last["frame"], last["time"] = frame, now
            return frame

        return provider

    def speaking(self):

        follows_audio = self._speaking_animation_follows_audio()
        if follows_audio:
            # The level is read live on every painting iteration. Only 5 different images, so the cache does the work.
            drawing_callback = self.macros_background.draw_speaking_level
            cache_control_parameters = ["speaker_level"]
            dynamic_parameters = {"speaker_level": self._speaker_level_provider()}
        else:
            # The parameters on this call are added during the painting stage.
            #   - current_loop_iteration
            #   - max_loop_iterations
            # They are used by the macro method to calculate the phase to draw.
            drawing_callback = self.macros_background.draw_speaking_effect
            cache_control_parameters = ["current_loop_iteration"]
            dynamic_parameters = {}

        self.painter.paint(
            PaintObject(
                paints_by_queue={
                    PainterQueue.BACKGROUND: BackgroundPaint(
                        name="SpeakingBackgroundPaint",
                        command=BackgroundCommand(BackgroundCommand.SPEAKING),

                        while_shared_memory_flag=SHARED_SPEAKER_BUSY,
                        while_shared_memory_flag_value=True,

                        drawing_callback=drawing_callback,
                        drawing_callback_parameters={},
                        cache_control_parameters=cache_control_parameters,
                        dynamic_parameters=dynamic_parameters,

                        loop_iterations=8,
                        delay_between_frames=self.interaction_delays.get("speaking", 
                                                                        self.interaction_delays.get("default_delay_between_frames", 
                                                                                                    0.05)),

                        final_area_clearing=True,
                        remove_interaction_after_painting=False

                        # TODO: Maybe we should do a soft clear after removing the interaction, 
                        # to avoid the persistence of the last phase of the effect on the screen, which can be a bit weird.
                    )
                }
            )
        )
    
    def thinking(self):
        """
        Shows that the chatbot is thinking, while the chatbot busy flag is on.
        The effect is an animation in the top left, chosen per display: `<display>.effects.thinking`
        is the name of one of the animations of `animations.map`.
        """

        animation_name = self._xconfig.get(f"{self.canvas.DEVICE_CONFIG_PREFIX}.effects.thinking", "thinking")

        self.painter.paint(
            PaintObject(
                paints_by_queue={
                    PainterQueue.ANIMATIONS: AnimationPaint(
                        name="AnimationWhileThinkingAnimationPaint",
                        command=AnimationsCommand(AnimationsCommand.THINKING),

                        while_shared_memory_flag=SHARED_CHATBOT_BUSY,
                        while_shared_memory_flag_value=True,

                        # This sets the last iteration, so keep in mind that it counts starting from index `0`, so it is actually the total number of frames - 1.
                        loop_iterations=self.animations.get_animation(animation_name).get_frame_count() - 1,
                        delay_between_frames=self.interaction_delays.get("thinking", 
                                                                        self.interaction_delays.get("default_delay_between_frames", 
                                                                                                    0.05)),

                        # The parameter "current_loop_iteration" is added during the painting stage,
                        # and it is the index of the frame to draw.
                        drawing_callback=self.macros_animation.merge_animation,
                        drawing_callback_parameters={"animation": animation_name},
                        cache_control_parameters=["current_loop_iteration"],

                        final_area_clearing=True,
                        remove_interaction_after_painting=False
                    )
                }
            )
        )
    
    def arbitrary_text_while_announcing(self, params: dict):
        """
        An arbitrary text with an icon on the foreground, for as long as the announcement flag is up
        (SHARED_ANNOUNCEMENT_BUSY). The flag is raised and lowered by whoever announces, after this was processed:
        the painter reacts to the flag changing, not to it being up already.
        """

        self.painter.paint(
            PaintObject(
                paints_by_queue={
                    PainterQueue.FOREGROUND: self._arbitrary_text_while_flag(
                        params, "ArbitraryContentWhileAnnouncingForegroundPaint", SHARED_ANNOUNCEMENT_BUSY)
                }
            )
        )

    def _animation_while_flag(self, animation_name: str, paint_name_prefix: str, flag: int, purpose: str) -> AnimationPaint | None:
        """
        The animation paint of an animation of the animations area that lives while the flag is up, then the area is cleared.
        None (and a warning) if the animation is not available.
        """
        try:
            # Loaded here the first time it is used (the animations that are not preloaded are lazy).
            frame_count = self.animations.get_animation(animation_name).get_frame_count()
        except Exception as e:
            self._xlog.warning(f"🟠 Cannot show the animation [{animation_name}] {purpose}: {e}")
            return None

        return AnimationPaint(
            # The name has the animation, so the cache key of each animation is its own.
            name=f"{paint_name_prefix}_{animation_name}",
            command=AnimationsCommand(AnimationsCommand.EMOTION),

            while_shared_memory_flag=flag,
            while_shared_memory_flag_value=True,

            # This sets the last iteration, so keep in mind that it counts starting from index `0`, so it is actually the total number of frames - 1.
            loop_iterations=frame_count - 1,
            delay_between_frames=self.interaction_delays.get("emotion",
                                                            self.interaction_delays.get("default_delay_between_frames",
                                                                                        0.05)),

            # The parameter "current_loop_iteration" is added during the painting stage,
            # and it is the index of the frame to draw.
            drawing_callback=self.macros_animation.merge_animation,
            drawing_callback_parameters={"animation": animation_name},
            cache_control_parameters=["current_loop_iteration"],

            final_area_clearing=True,
            remove_interaction_after_painting=False
        )

    def animation_while_speaking(self, params: dict):
        """
        Shows an animation in the top left, for as long as the speaker is busy (the same time the answer is spoken,
        like the mouth in the background does). Then the area is cleared.

        Args:
            params: "animation" is the name of one of the animations of `animations.map`.
        """

        paint = self._animation_while_flag(
            params.get("animation", None), "AnimationWhileSpeakingAnimationPaint", SHARED_SPEAKER_BUSY, "while speaking")
        if paint is None:
            return

        self.painter.paint(PaintObject(paints_by_queue={PainterQueue.ANIMATIONS: paint}))

    def animation_while_announcing(self, params: dict):
        """
        Shows an animation in the top left, for as long as the announcement flag is up (SHARED_ANNOUNCEMENT_BUSY).
        Like the one while speaking, but the speech is not part of it: the announcement flag is raised and lowered by
        whoever announces. Registered here, it appears when the flag goes up and the area is cleared when it goes down.

        Args:
            params: "animation" is the name of an animation of `animations.map` or `animations.composites`.
        """

        paint = self._animation_while_flag(
            params.get("animation", None), "AnimationWhileAnnouncingAnimationPaint", SHARED_ANNOUNCEMENT_BUSY, "while announcing")
        if paint is None:
            return

        self.painter.paint(PaintObject(paints_by_queue={PainterQueue.ANIMATIONS: paint}))

    def networking(self, with_animation: bool = True):
        """
        Shows that the network is busy, while the network busy flag is on.
        The effect is the scanner in blue (the squares of the countdown with a lit head going back and forth), in the center left.
        `with_animation` False leaves out the animation that goes with it (the thinking emoji): what is in the animations area stays,
        as the friendly emoji of the startup while the greeting is gathered.
        """

        self.painter.paint(
            PaintObject(
                paints_by_queue={
                    PainterQueue.BACKGROUND: BackgroundPaint(
                        name="ScannerWhileNetworkingBackgroundPaint",
                        command=BackgroundCommand(BackgroundCommand.NETWORKING),

                        while_shared_memory_flag=SHARED_NETWORK_BUSY,
                        while_shared_memory_flag_value=True,

                        # The parameters "current_loop_iteration" and "max_loop_iterations" are added during the painting stage.
                        # They are used by the macro method to calculate the phase to draw.
                        drawing_callback=self.macros_background.draw_scanner_effect,
                        drawing_callback_parameters={"color": self.canvas.COLOR_BLUE},
                        cache_control_parameters=["current_loop_iteration"],

                        loop_iterations=self.macros_background.scanner_loop_iterations(),
                        delay_between_frames=self.interaction_delays.get("networking",
                                                                        self.interaction_delays.get("default_delay_between_frames",
                                                                                                    0.05)),

                        final_area_clearing=True,
                        remove_interaction_after_painting=False
                    ),
                    **(self._animation_paints_while_networking() if with_animation else {})
                }
            )
        )

    def _animation_paints_while_networking(self) -> dict:
        """
        The animation that goes with the network effect, if the display has one: `<display>.effects.networking_animation` is the
        name of an animation. It lives while the same flag is up, in the animations area (a small screen shows the thinking
        emoji while the network works). Nothing if it is not configured, as in the displays that have the room for the scanner only.
        """
        animation_name = self._xconfig.get(f"{self.canvas.DEVICE_CONFIG_PREFIX}.effects.networking_animation", None)
        if not animation_name:
            return {}
        paint = self._animation_while_flag(animation_name, "AnimationWhileNetworkingAnimationPaint", SHARED_NETWORK_BUSY, "while networking")
        return {} if paint is None else {PainterQueue.ANIMATIONS: paint}

    LISTENING_PAINT_NAME: str = "ListeningAnimationPaint"

    # The animation of the countdown when it has its own (`animations.hold_time`): the user can press, but nobody listens yet.
    WAITING_PAINT_NAME: str = "WaitingAnimationPaint"
    # The animation that goes with an error (`animations.error`).
    ERROR_PAINT_NAME: str = "ErrorAnimationPaint"

    def _animation_name(self, key: str, default: str = None) -> str | None:
        """ The animation that a key of the config names. None if there is none, or it is not available (said once). """
        name = self._xconfig.get(key, default)
        if not name:
            return None
        unavailable = getattr(self, "_unavailable_animations", None)
        if unavailable is None:
            unavailable = self._unavailable_animations = set()
        if name in unavailable:
            return None
        try:
            self.animations.get_animation(name)
        except Exception as e:
            # Said once: this is asked at every tick of the countdown.
            unavailable.add(name)
            self._xlog.warning(f"🟠 The animation [{name}] ({key}) is not available, so none is shown: {e}")
            return None
        return name

    def _listening_animation_name(self) -> str | None:
        """ The animation shown while listening (`animations.listening`). None if there is none, or it is not available. """
        return self._animation_name("animations.listening", "listening")

    def _hold_time_animation(self) -> tuple[str | None, bool]:
        """
        The animation of the countdown, and if it is the waiting one (its own) and not the listening one.
        `animations.hold_time` not set: the countdown shows the listening animation (what Main always did).
        Set to a name: that one. Set to "" (empty quotes): none.
        """
        if self._xconfig.get("animations.hold_time", None) is None:
            return self._listening_animation_name(), False
        return self._animation_name("animations.hold_time"), True

    def _animation_paint(self, name: str, command: str, animation_name: str, delay_key: str, for_seconds: float = None) -> AnimationPaint:
        """
        An animation of the animations area that has no flag to live by: it stays until it is taken away, or another takes the area.
        With `for_seconds` the painter takes it away after that time (it counts from the moment that it is on screen).
        """
        return AnimationPaint(
            maintain_paint_for_seconds=for_seconds,
            name=name,
            command=AnimationsCommand(command),
            loop_iterations=self.animations.get_animation(animation_name).get_frame_count() - 1,
            delay_between_frames=self.interaction_delays.get(delay_key,
                                                            self.interaction_delays.get("emotion",
                                                                                        self.interaction_delays.get("default_delay_between_frames",
                                                                                                                    0.05))),
            drawing_callback=self.macros_animation.merge_animation,
            drawing_callback_parameters={"animation": animation_name},
            cache_control_parameters=["current_loop_iteration"],
            final_area_clearing=True,
            remove_interaction_after_painting=False
        )

    def _show_hold_time_animation(self):
        """
        Shows the animation of the countdown in the animations area, for as long as the countdown is there.
        It is part of the countdown: it starts with it (holding_percentage()) and ends with it (holding_percentage_end()),
        or when something else takes the area, like the thinking animation.
        """
        animation_name, waiting = self._hold_time_animation()
        if animation_name is None:
            return

        # The countdown asks for it at every tick, and an animation that is already running must not restart.
        # Nor does it take a turn behind another one: a tick that comes late (after the button was released, while the
        #   chatbot thinks or speaks) would queue it, and it would show up when that animation ends, and stay.
        # It is only shown in an empty area, when nothing is going on.
        if not self.painter.is_area_free(PainterQueue.ANIMATIONS):
            return
        shared_memory = self.painter.get_painter_shared_memory().shared_memory
        if any(shared_memory.read_shared_memory_flag(flag) for flag in (
                SHARED_NETWORK_BUSY, SHARED_CHATBOT_BUSY, SHARED_SPEAKER_BUSY, SHARED_ANNOUNCEMENT_BUSY)):
            return

        if waiting:
            paint = self._animation_paint(self.WAITING_PAINT_NAME, AnimationsCommand.WAITING, animation_name, "waiting")
        else:
            paint = self._animation_paint(self.LISTENING_PAINT_NAME, AnimationsCommand.LISTENING, animation_name, "listening")
        self.painter.paint(PaintObject(paints_by_queue={PainterQueue.ANIMATIONS: paint}))

    def listening_started(self):
        """
        The microphone is open: Pitxu really listens. The waiting animation of the countdown (if it has its own) gives way
        to the listening one. It does not wait for the area to be free: the user asked for this, and the removal of the waiting
        one goes first in the same queue.
        """
        self._end_waiting_animation()
        animation_name = self._listening_animation_name()
        if animation_name is None:
            return
        # With no waiting animation of its own the countdown already shows the listening one: it must not restart.
        if any(paint.name == self.LISTENING_PAINT_NAME for paint in list(self.painter.areas[PainterQueue.ANIMATIONS].paints)):
            return
        paint = self._animation_paint(self.LISTENING_PAINT_NAME, AnimationsCommand.LISTENING, animation_name, "listening")
        self.painter.paint(PaintObject(paints_by_queue={PainterQueue.ANIMATIONS: paint}))

    def listening_ended(self):
        """ The turn is over without the thinking animation taking the place of the listening one: takes it away. """
        self._end_listening_animation()

    def _end_waiting_animation(self):
        # Same name and command as the paint set by _show_hold_time_animation(), so the Painter can find it.
        self.painter.request_removal(
            AnimationPaint(name=self.WAITING_PAINT_NAME, command=AnimationsCommand(AnimationsCommand.WAITING)),
            PainterQueue.ANIMATIONS,
            blank_screen=False)

    def _end_listening_animation(self):
        """ Takes the animation of the countdown away (the listening or the waiting one). If it is not there, nothing happens. """
        self._end_waiting_animation()
        # Same name and command as the paint set by _show_hold_time_animation(), so the Painter can find it.
        self.painter.request_removal(
            AnimationPaint(
                name=self.LISTENING_PAINT_NAME,
                command=AnimationsCommand(AnimationsCommand.LISTENING),
            ),
            PainterQueue.ANIMATIONS,
            blank_screen=False)

    def holding_percentage(self, param: dict):

        # The countdown is for the user's turn. A tick that comes late (after the button was released, while the audio travels
        #   and the chatbot thinks) would queue the bar behind the effect of that moment and show it when the effect ends.
        shared_memory = self.painter.get_painter_shared_memory().shared_memory
        if shared_memory.read_shared_memory_flag(SHARED_NETWORK_BUSY) or shared_memory.read_shared_memory_flag(SHARED_CHATBOT_BUSY):
            return

        # The percentage changes many times per lit square. What is on screen only changes with the number of lit squares,
        #   so that is what the cache key is made of: the Painter does not redraw (nor flush) for the same squares.
        param = {**param, "lit": self.macros_background.countdown_lit_count(param.get("percentage", 0))}

        self.painter.paint(
            PaintObject(
                paints_by_queue={
                    PainterQueue.BACKGROUND: BackgroundPaint(
                        name=f"HoldingPercentageBackgroundPaint",
                        command=BackgroundCommand(BackgroundCommand.HOLDER_PERCENTAGE),

                        drawing_callback=self.macros_background.draw_interaction_holding_percentage,
                        drawing_callback_parameters=param,
                        cache_control_parameters=["lit"],

                        overwrite_current_interaction_with_same_type=True,

                        final_screen_clearing=False,
                        remove_interaction_after_painting=False
                    )
                }
            )
        )

        # The countdown means that the user can speak: by default Pitxu is shown listening (or waiting, if it has its own animation).
        self._show_hold_time_animation()

    def holding_percentage_end(self, blank_screen: bool = True, end_listening_animation: bool = True):
        """
        Takes the countdown bar away. If it is not there (it was already gone), nothing happens.
        The listening animation goes with it, unless something else is about to take its place.

        Args:
            blank_screen: Blank the whole screen if nothing else is drawn after it. Right when the hold time is over,
                False when something else is about to be drawn anyway (like the thinking animation).
            end_listening_animation: Remove the listening animation too. False when the thinking animation is coming:
                it replaces the listening one by itself, in the same painter iteration, so the two crossfade. Removing it
                first, in a request of its own, could leave the area empty until the thinking arrives.
        """
        if end_listening_animation:
            self._end_listening_animation()

        # Same name and command as the paint set by holding_percentage(), so the Painter can find it.
        self.painter.request_removal(
            BackgroundPaint(
                name="HoldingPercentageBackgroundPaint",
                command=BackgroundCommand(BackgroundCommand.HOLDER_PERCENTAGE),
            ),
            PainterQueue.BACKGROUND,
            blank_screen=blank_screen)

    def _setup_countdown_cleanup(self):
        """
        Registers, once and forever, the callback that takes the countdown bar away when the chatbot starts thinking.
        The thinking animation has its own area, so it does not take the place of the bar by itself any more
        (it did when both were in the same queue).
        """
        def end_holding_percentage_when_thinking():
            # The listening animation stays: the thinking one takes its place when it arrives (crossfading with it).
            self.holding_percentage_end(blank_screen=False, end_listening_animation=False)

        self.painter.get_painter_shared_memory().set_callback_for_shared_memory_flag(
            name="end_holding_percentage_when_thinking",
            shared_memory_flag=SHARED_CHATBOT_BUSY,
            activation_value=True,
            callback=end_holding_percentage_when_thinking,
            is_dependant=False)
    
    def _setup_idle_dimming(self):
        """
        Registers, once and forever, the callbacks that dim the display when the idle mode starts and restore it when it ends.
        It listens to the flag itself, so it does not matter who sets the idle mode on or off.
        The restore callback also runs at startup (the flag is off), which leaves the screen at its normal brightness
        even if the previous run died while dimmed.
        """
        # It takes the device from the params, and reads and logs its own configuration.
        idle_dimmer = IdleDimmer(self._xconfig, self._xparams)
        if not idle_dimmer.is_enabled():
            return
        if not hasattr(self.device, "set_brightness"):
            self._xlog.warning("Idle dimming is enabled, but the device can't set the brightness. Ignoring it.")
            return
        self.idle_dimmer = idle_dimmer

        painter_shared_memory = self.painter.get_painter_shared_memory()
        for value, callback in ((True, self.idle_dimmer.dim), (False, self.idle_dimmer.restore)):
            painter_shared_memory.set_callback_for_shared_memory_flag(
                name=f"idle_dimming_{value}",
                shared_memory_flag=SHARED_DSI_LCD_IDLE_MODE,
                activation_value=value,
                callback=callback,
                is_dependant=False)

    # ----- Status paints -----

    def show_status_line(self, param: dict):

        self.painter.paint(
            PaintObject(
                paints_by_queue={
                    PainterQueue.STATUS: StatusPaint(
                        name=f"StatusLineStatusPaint",
                        command=StatusCommand(StatusCommand.STATUS_LINE), # We can use the code to identify the type of status paint, or we can also use different commands for different types of status paints.

                        drawing_callback=self.macros_status.draw_status_line,
                        drawing_callback_parameters=param,
                        cache_control_parameters=["entries"],

                        # Painting the area empty is just housekeeping: it must never wake up a screen
                        #   that is deliberately blank (the idle mode starting). It is shown at the next draw.
                        # Neither does a line that was added without anyone in front of the screen (wake_screen False):
                        #   it is in the history and it is shown at the next draw.
                        trigger_draw_when_blank=len(param.get("entries", [])) > 0 and bool(param.get("wake_screen", True)),

                        overwrite_current_interaction_with_same_type=False,

                        final_screen_clearing=False,
                        remove_interaction_after_painting=False
                    )
                }
            )
        )

    # ----- Buttons paints -----

    def _setup_buttons_monitoring(self):
        """
        Registers, once and forever, the callbacks that refresh the buttons when any of the flags or values they depend on changes.
        - Flags: one callback per flag AND value, as the PainterSharedMemory only detects transitions to a given value.
        - Values: one callback that runs on any change.
        The callbacks do not carry the new state: they just ask for a refresh, that reads the real flags and values.
        Whatever is already there at startup triggers its callback once, so the first paint comes for free.
        """
        painter_shared_memory = self.painter.get_painter_shared_memory()
        for button in BUTTONS:

            # ⚠️ A plain function (with the default argument to bind the column), NOT a functools.partial:
            #   the Painter logs callback.__name__ on every loop iteration and a partial has none.
            def refresh(column: str = button.column):
                self.refresh_buttons(column)

            if button.flag is not None:
                for value in (True, False):
                    painter_shared_memory.set_callback_for_shared_memory_flag(
                        name=f"refresh_buttons_{button.name}_{value}",
                        shared_memory_flag=button.flag,
                        activation_value=value,
                        callback=refresh,
                        is_dependant=False)

            if button.kind == "value":
                for suffix, index in (("value", button.value), ("extra", button.extra_value)):
                    if index is None:
                        continue
                    painter_shared_memory.set_callback_for_shared_memory_value(
                        name=f"refresh_buttons_{button.name}_{suffix}",
                        shared_memory_value=index,
                        callback=refresh)

    def refresh_buttons(self, column: str):
        """
        Reads the current flags and values of the buttons in the column, and paints the column. Safe to call from any thread.
        """
        shared_memory = self.painter.get_painter_shared_memory().get_shared_memory_manager()
        shared_memory.attach_shared_memory_values_if_needed()

        buttons = []
        states = []
        for button in BUTTONS:
            if button.column != column:
                continue

            if button.kind == "value":
                raw_value = shared_memory.read_shared_memory_value(button.value)
                value = int(round(raw_value)) if raw_value is not None else -1
                raw_extra = shared_memory.read_shared_memory_value(button.extra_value) if button.extra_value is not None else None
                extra = int(round(raw_extra)) if raw_extra is not None else None
                label, color, active = button.render(value, extra, self._xconfig)
            else:
                label, color = button.label, button.color
                active = shared_memory.read_shared_memory_flag(button.flag) == button.active_value

            buttons.append({"slot": button.slot, "label": label, "color": color, "active": active})
            # Everything that is drawn goes into the cache key, so any visible change is repainted.
            states.append(f"{button.name}={label}/{color}/{int(active)}")

        self.painter.paint(
            PaintObject(
                paints_by_queue={
                    self.BUTTONS_COLUMN_TO_QUEUE[column]: ButtonsPaint(
                        name=f"Buttons{column.capitalize()}ButtonsPaint",
                        command=ButtonsCommand(ButtonsCommand.BUTTONS_PANEL),

                        drawing_callback=self.macros_buttons.draw_buttons_panel,
                        drawing_callback_parameters={
                            "display_area": COLUMN_TO_DISPLAY_AREA[column],
                            "buttons": buttons,
                            "states": "|".join(states),
                        },
                        cache_control_parameters=["states"],

                        # Same pattern as the holding percentage: a new state replaces the previous panel.
                        overwrite_current_interaction_with_same_type=True,
                        # Draw state changes also in idle mode. Painting never wakes the app up.
                        show_during_idle_mode=True,

                        final_screen_clearing=False,
                        remove_interaction_after_painting=False
                    )
                }
            )
        )
    