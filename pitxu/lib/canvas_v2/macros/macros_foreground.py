from PIL import ImageDraw

from pyxavi import Config, Dictionary
from pitxu.lib.objects import Point, Rectangle

from pitxu.lib.canvas_v2.macros.macros_base import MacrosBase
from pitxu.lib.canvas_v2.layout_info import DisplayArea

class MacrosForeground(MacrosBase):
    """
    Drawings that take place in the foreground, which is the "top-right" area of the layout.
    """

    def __init__(self, config: Config, params: Dictionary):
        super(MacrosForeground, self).__init__(config, params)

        self._xlog.debug("Initialized MacrosForeground.")
    
    def draw_arbitrary_text_centered(self, draw: ImageDraw.ImageDraw, params: dict):
        text = params.get("text", "")

        # Initial Background Paint clear
        self.base_frame_for_display_area(draw=draw, params={"display_area": DisplayArea.MESSAGES})

        offset_x = self.layout_info["relative"][DisplayArea.MESSAGES].point_1.x
        offset_y = self.layout_info["relative"][DisplayArea.MESSAGES].point_1.y
        max_x = self.layout_info["relative"][DisplayArea.MESSAGES].point_2.x
        max_y = self.layout_info["relative"][DisplayArea.MESSAGES].point_2.y
        width = max_x - offset_x
        height = max_y - offset_y
    
        draw.text(Point(offset_x + width / 2, offset_y + height / 2).to_image_point(),
                    text = text,
                    font = self.canvas.FONT_HUGE,
                    fill = self.canvas.COLOR_FOREGROUND,
                    anchor = "mm",
                    align = "center")
    
    def draw_arbitrary_text_with_icon(self, draw: ImageDraw.ImageDraw, params: dict):
        
        text = params.get("text", None)
        icon = params.get("icon", None)
        font_size = params.get("font_size", 24)
        header = params.get("header", None)
        font_header_size = params.get("font_header_size", 32)
        # The caller knows the intent of the message: where it goes in the area. font_size is a maximum.
        align = params.get("align", "center")
        valign = params.get("valign", "center")
        padding = params.get("padding", 5)

        # Initial Background Paint clear
        self.base_frame_for_display_area(draw=draw, params={"display_area": DisplayArea.MESSAGES})
        # When the messages are over the animations, the text goes over a translucent square (nothing in the other layouts).
        self.draw_backdrop_for_display_area(draw, DisplayArea.MESSAGES)

        offset_x = self.layout_info["relative"][DisplayArea.MESSAGES].point_1.x
        offset_y = self.layout_info["relative"][DisplayArea.MESSAGES].point_1.y
        max_x = self.layout_info["relative"][DisplayArea.MESSAGES].point_2.x
        max_y = self.layout_info["relative"][DisplayArea.MESSAGES].point_2.y
        width = max_x - offset_x
        height = max_y - offset_y

        # calculate anchor points and emojis for header and text
        if header and text:
            header_anchor = Point(offset_x + width / 2, offset_y + height / 3)
            text_anchor = Point(offset_x + width / 2, offset_y + (height / 4) * 3)
            header_emoji = icon + " " if icon else ""
            text_emoji = ""
        elif header and not text:
            header_anchor = Point(offset_x + width / 2, offset_y + height / 2)
            header_emoji = icon + " " if icon else ""
        elif not header and text:
            text_anchor = Point(offset_x + width / 2, offset_y + height / 2)
            text_emoji = icon + " " if icon else ""

        if header:
            draw.text(header_anchor.to_image_point(),
                text = f"{header_emoji}{header}",
                font = self.canvas.get_font_by_size(font_header_size),
                fill = self.canvas.COLOR_FOREGROUND,
                anchor = "mm",
                align = "center")

        if text:
            # The text box: the whole area, or what is below the header when there is one.
            margin = padding + 6
            top = offset_y + margin
            if header:
                top = header_anchor.y + font_header_size / 2 + margin
            box = (
                int(offset_x + margin),
                int(top),
                int(max_x - margin),
                int(max_y - margin))
            if self._draw_text_fitted(draw, f"{text_emoji}{text}", box, font_size, align, valign):
                return

            # Fallback, the old drawing: fixed size, wrapped, centered.
            font = self.canvas.get_font_by_size(font_size if font_size else 24)
            value = self.wrap_text_if_needed(
                canvas=draw,
                text=f"{text_emoji}{text}",
                max_width=width - (2 * padding),
                font=font
            )
            draw.multiline_text(text_anchor.to_image_point(),
                text = value,
                font = font,
                fill = self.canvas.COLOR_FOREGROUND,
                anchor = "mm",
                align = "center")

    def _draw_text_fitted(self, draw: ImageDraw.ImageDraw, text: str, box: tuple, max_font_size, align: str, valign: str) -> bool:
        """
        Draws the text with the biggest font that fits in the box, never above max_font_size (None: no limit).
        Returns False when it could not, so the caller falls back to the plain drawing.
        """
        try:
            return self.get_markdown_renderer().draw_plain(
                draw, text, box, self.canvas.COLOR_FOREGROUND,
                max_font_size=max_font_size, align=align, valign=valign)
        except Exception as e:
            self._xlog.warning(f"Could not fit the foreground text, drawing it plain: {e}")
            return False
    
    def draw_startup(self, draw: ImageDraw.ImageDraw, params: dict):
        
        # Initial Background Paint clear
        self.base_frame_for_display_area(draw=draw, params={"display_area": DisplayArea.MESSAGES})

        fore_offset_x = self.layout_info["relative"][DisplayArea.MESSAGES].point_1.x
        fore_offset_y = self.layout_info["relative"][DisplayArea.MESSAGES].point_1.y
        fore_max_x = self.layout_info["relative"][DisplayArea.MESSAGES].point_2.x
        fore_max_y = self.layout_info["relative"][DisplayArea.MESSAGES].point_2.y
        fore_width = fore_max_x - fore_offset_x
        fore_height = fore_max_y - fore_offset_y

        # Main title
        title = self._xconfig.get("app.name")
        version = self._xparams.get("app_version")

        draw.text(Point(fore_offset_x + fore_width / 2, fore_offset_y + fore_height / 3 * 1.5).to_image_point(),
                    text = title + "  v" + version, 
                    font = self.canvas.FONT_HUGE, 
                    fill = self.canvas.COLOR_FOREGROUND,
                    anchor = "mm",
                    align = "center")
    
    # def draw_combined_init_phase(self, draw: ImageDraw.ImageDraw, params: dict):
    #     '''
    #     Draws the combined status (bottom-center) and foreground (top-right) for the init phase. 
    #     It is meant to be used on the new Pitxu main, as it has more space to show both the progress and the details.
    #     The old Pitxu client should still use the draw_foreground_init_phase() due to the small screen.
    #     '''

    #     # Initial Background Paint clear
    #     self.base_frame_for_display_area(draw=draw, params={"display_area": DisplayArea.MESSAGES})

    #     fore_offset_x = self.layout_info["relative"][DisplayArea.MESSAGES].point_1.x
    #     fore_offset_y = self.layout_info["relative"][DisplayArea.MESSAGES].point_1.y
    #     fore_max_x = self.layout_info["relative"][DisplayArea.MESSAGES].point_2.x
    #     fore_max_y = self.layout_info["relative"][DisplayArea.MESSAGES].point_2.y
    #     fore_width = fore_max_x - fore_offset_x
    #     fore_height = fore_max_y - fore_offset_y

    #     # Main title
    #     title = self._xconfig.get("app.name")
    #     version = self._xparams.get("app_version")

    #     # ⚠️ Tried Pilmoji, but implies a complete refactor of the text drawing, and it's not worth it for now. 
    #     # Next, take a look at https://jdhao.github.io/2022/04/03/add_color_emoji_to_image_in_python/
    #     # self.text(
    #     #     draw=draw,
    #     #     xy=Point(fore_offset_x + fore_width / 2, fore_offset_y + fore_height / 3 * 1.5).to_image_point(),
    #     #     text = f"{title}  v{version}",
    #     #     font = self.canvas.FONT_HUGE, 
    #     #     fill = self.canvas.COLOR_FOREGROUND,
    #     #     anchor = "mm",
    #     #     align = "center")
    #     draw.text(Point(fore_offset_x + fore_width / 2, fore_offset_y + fore_height / 3 * 1.5).to_image_point(),
    #                 text = title + "  v" + version, 
    #                 font = self.canvas.FONT_HUGE, 
    #                 fill = self.canvas.COLOR_FOREGROUND,
    #                 anchor = "mm",
    #                 align = "center")

    def draw_foreground_init_phase(self, draw: ImageDraw.ImageDraw, params: dict):
        '''
        Draws the foreground if the init phase. 
        This replaces the Background one used on Pitxu main. 
        Pitxu client should still use it due to the small screen.
        New Pitxu main should use a new status area (bottom-center) for the detailed, and the app name and version in the top-right

        2026-06-05: Offset and coords adapted to follow the self.layout_info. Assuming full screen.
        ⚠️ It won't work, I guess. Check when we iterate the Client.
        '''
        offset_x = self.layout_info["params"]["padding"]
        offset_y = self.layout_info["params"]["padding"]
        max_x = self._display_size.x - self.layout_info["params"]["padding"]
        max_y = self._display_size.y - self.layout_info["params"]["padding"]
        width = max_x - offset_x
        height = max_y - offset_y

        # Configurations
        padding_line = 15

        # Main title
        title = self._xconfig.get("app.name")
        version = self._xparams.get("app_version")
        draw.text(Point(offset_x + width / 2, offset_y + height / 8 * 1.5).to_image_point(),
                    text = title + "  v" + version, 
                    font = self.canvas.FONT_HUGE, 
                    fill = self.canvas.COLOR_FOREGROUND,
                    anchor = "mm",
                    align = "center")
        
        # Mocked features line
        mocked_line = "Chatbot, STT, TTS,\nFore, Back, UPS, GPIO"
        draw.text(Point(offset_x + width / 2, offset_y + height / 8 * 4).to_image_point(),
                    text = mocked_line, 
                    font = self.canvas.FONT_SMALL, 
                    fill = self.canvas.COLOR_FOREGROUND,
                    anchor = "mm",
                    align = "center")
        
        # Draw a line between the title and the subtitle
        draw.line(
            Rectangle(
                Point(offset_x + padding_line, offset_y + height / 3 * 2), 
                Point(offset_x + width - padding_line, offset_y + height / 3 * 2)
            ).to_image_rectangle(),
            fill = self.canvas.COLOR_FOREGROUND,
            width = 1)
        
        # Phases
        phase = params.get("phase", 0)
        text = params.get("text", None)
        draw.text(Point(offset_x + width / 2, offset_y + height / 8 * 6.5).to_image_point(),
                    # text = f"{phase} - {text}", 
                    text = text,
                    font = self.canvas.FONT_SMALL, 
                    fill = self.canvas.COLOR_FOREGROUND,
                    anchor = "mm",
                    align = "center")
    
    def draw_arbitrary_icon(self, draw: ImageDraw.ImageDraw, params: dict):
        '''
        Draws an arbitrary icon and text in the given color over the frame as is.

        2026-06-05: Offset and coords adapted to follow the self.layout_info. Assuming top-right area.
        '''
        offset_x = self.layout_info["relative"][DisplayArea.MESSAGES].point_1.x
        offset_y = self.layout_info["relative"][DisplayArea.MESSAGES].point_1.y
        max_x = self.layout_info["relative"][DisplayArea.MESSAGES].point_2.x
        max_y = self.layout_info["relative"][DisplayArea.MESSAGES].point_2.y
        width = max_x - offset_x
        height = max_y - offset_y

        color = params.get("color", self.canvas.COLOR_FOREGROUND)
        icon = params.get("icon", None)
        text = params.get("text", None)

        draw.text(Point(offset_x + width / 2, offset_y + height / 2 - (30 if text else 0)).to_image_point(),
                    text = icon,
                    font = self.canvas.FONT_ULTRA, 
                    fill = color,
                    anchor = "mm",
                    align = "center")
        if text:
            draw.text(Point(offset_x + width / 2, offset_y + height / 2 + 30).to_image_point(),
                    text = f"{icon}\n{text}" if text else icon, 
                    font = self.canvas.FONT_BIG, 
                    fill = color,
                    anchor = "mm",
                    align = "center")