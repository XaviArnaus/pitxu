"""The portrait layout of the small screen: two areas, a line between them, and nothing else (no hardware)."""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

from pyxavi import Config, Dictionary
from pitxu.lib.canvas_v2.canvas import Canvas
from pitxu.lib.canvas_v2.layout_info import DisplayArea, LayoutInfo
from pitxu.lib.objects import Point, Rectangle
from PIL import ImageDraw

SIZE = (240, 280)


def make_layout(layout_config: dict | None = None, size=SIZE, prefix="lcd", mode="RGBA") -> LayoutInfo:
    canvas = types.SimpleNamespace(
        DEVICE_CONFIG_PREFIX=prefix, COLOR_MODE=mode, COLOR_CODES=Canvas.COLOR_CODES,
        get_screen_size=lambda: Point(*size),
        COLOR_BACKGROUND=Canvas.COLOR_CODES["black"][mode], COLOR_ORANGE=Canvas.COLOR_CODES["orange"][mode],
        COLOR_WHITE=Canvas.COLOR_CODES["white"][mode])
    config = Config(params={prefix: {"layout": {"profile": "portrait"} if layout_config is None else layout_config}})
    return LayoutInfo(config, Dictionary({"canvas": canvas}))


def box(rectangle):
    return (rectangle.point_1.x, rectangle.point_1.y, rectangle.point_2.x, rectangle.point_2.y)


class PortraitGeometryTests(unittest.TestCase):

    def setUp(self):
        self.layout = make_layout()
        self.info = self.layout.get_layout_info()

    def test_it_is_the_portrait_profile_with_two_areas_shown(self):
        self.assertTrue(self.layout.is_portrait())
        self.assertEqual(self.layout.get_enabled_areas(), [DisplayArea.ANIMATIONS, DisplayArea.BACKGROUND])

    def test_the_animations_take_the_top_70_percent_and_the_background_the_rest(self):
        self.assertEqual(box(self.info["base"][DisplayArea.ANIMATIONS]), (0, 0, 240, 196))
        self.assertEqual(box(self.info["base"][DisplayArea.BACKGROUND]), (0, 196, 240, 280))

    def test_the_two_areas_cover_the_screen_without_overlapping(self):
        top, bottom = self.info["base"][DisplayArea.ANIMATIONS], self.info["base"][DisplayArea.BACKGROUND]
        self.assertEqual(top.point_2.y, bottom.point_1.y)
        self.assertEqual((top.point_1.y, bottom.point_2.y), (0, 280))

    def test_what_is_drawn_stays_away_from_the_edges_and_the_line(self):
        top = box(self.info["relative"][DisplayArea.ANIMATIONS])
        bottom = box(self.info["relative"][DisplayArea.BACKGROUND])
        self.assertEqual(top, (10, 10, 230, 192))          # margin 10, and 4 pixels (the gap) before the line
        self.assertEqual(bottom, (10, 5, 230, 74))         # 1 pixel of line, 4 of gap, and the margin at the bottom

    def test_the_content_is_inside_its_own_image(self):
        for area in (DisplayArea.ANIMATIONS, DisplayArea.BACKGROUND):
            base, relative = box(self.info["base"][area]), box(self.info["relative"][area])
            self.assertGreaterEqual(relative[0], 0)
            self.assertGreaterEqual(relative[1], 0)
            self.assertLessEqual(relative[2], base[2] - base[0])
            self.assertLessEqual(relative[3], base[3] - base[1])

    def test_the_padded_rectangles_are_the_relative_ones_in_screen_coordinates(self):
        self.assertEqual(box(self.info["padded"][DisplayArea.BACKGROUND]), (10, 201, 230, 270))
        self.assertEqual(box(self.info["padded"][DisplayArea.ANIMATIONS]), (10, 10, 230, 192))

    def test_the_areas_that_are_not_shown_are_one_pixel(self):
        for area in (DisplayArea.MESSAGES, DisplayArea.STATUS, DisplayArea.BUTTONS_LEFT, DisplayArea.BUTTONS_RIGHT):
            self.assertEqual(box(self.info["base"][area]), (0, 0, 1, 1), area)
            self.assertEqual(box(self.info["relative"][area]), (0, 0, 1, 1), area)

    def test_every_area_of_the_painter_has_a_rectangle(self):
        for kind in ("base", "relative", "padded"):
            self.assertEqual(sorted(self.info[kind]), sorted([
                DisplayArea.ANIMATIONS, DisplayArea.BACKGROUND, DisplayArea.MESSAGES, DisplayArea.STATUS,
                DisplayArea.BUTTONS_LEFT, DisplayArea.BUTTONS_RIGHT, DisplayArea.OVERALL]), kind)

    def test_the_overall_area_is_the_whole_screen(self):
        self.assertEqual(box(self.info["base"][DisplayArea.OVERALL]), (0, 0, 240, 280))

    def test_the_areas_are_square(self):
        self.assertEqual(self.info["params"]["corners_radius"], 0)


class PortraitConfigTests(unittest.TestCase):

    def test_the_split_the_margin_and_the_gap_come_from_the_config(self):
        info = make_layout({"profile": "portrait", "portrait": {"top_height_share": 0.6, "margin": 6, "gap": 2}}).get_layout_info()
        self.assertEqual(box(info["base"][DisplayArea.ANIMATIONS]), (0, 0, 240, 168))
        self.assertEqual(box(info["relative"][DisplayArea.ANIMATIONS]), (6, 6, 234, 166))

    def test_a_wrong_value_is_refused_with_the_name_of_the_key(self):
        for portrait, key in (({"top_height_share": 0.95}, "top_height_share"), ({"top_height_share": 0.1}, "top_height_share"),
                              ({"margin": -1}, "layout.portrait"), ({"margin": 150}, "no room"),
                              ({"divider": {"color": "fuchsia"}}, "divider.color")):
            with self.assertRaises(ValueError, msg=portrait) as raised:
                make_layout({"profile": "portrait", "portrait": portrait}).get_layout_info()
            self.assertIn(key, str(raised.exception))

    def test_an_unknown_profile_is_refused(self):
        with self.assertRaises(ValueError):
            make_layout({"profile": "diagonal"}).get_profile()

    def test_the_default_profile_is_the_grid_of_the_big_screens(self):
        layout = make_layout({})
        self.assertEqual(layout.get_profile(), "grid")
        self.assertEqual(len(layout.get_enabled_areas()), 6)

    def test_the_grid_has_no_divider(self):
        self.assertIsNone(make_layout({}, size=(800, 480), prefix="dsi_lcd").get_layout_info()["divider"])

    def test_each_display_reads_its_own_section(self):
        # The same config, asked by two displays: the one that has the portrait profile is the portrait one.
        config = Config(params={"lcd": {"layout": {"profile": "portrait"}}, "dsi_lcd": {"layout": {"profile": "grid"}}})
        for prefix, expected in (("lcd", True), ("dsi_lcd", False)):
            layout = make_layout(prefix=prefix)
            layout._xconfig = config
            self.assertEqual(layout.is_portrait(), expected, prefix)


class MessagesInTopTests(unittest.TestCase):
    """ The messages take the top area when asked to. Not asked, nothing changes. """

    def layout(self, **portrait):
        return make_layout({"profile": "portrait", "portrait": portrait})

    def test_by_default_the_messages_have_no_area(self):
        layout = self.layout()
        self.assertFalse(layout.messages_in_top())
        self.assertNotIn(DisplayArea.MESSAGES, layout.get_enabled_areas())
        self.assertEqual(box(layout.get_layout_info()["base"][DisplayArea.MESSAGES]), (0, 0, 1, 1))

    def test_asked_to_they_take_the_place_of_the_animations(self):
        layout = self.layout(messages_in_top=True)
        info = layout.get_layout_info()
        self.assertEqual(layout.get_enabled_areas(), [DisplayArea.ANIMATIONS, DisplayArea.BACKGROUND, DisplayArea.MESSAGES])
        for kind in ("base", "relative", "padded"):
            self.assertEqual(box(info[kind][DisplayArea.MESSAGES]), box(info[kind][DisplayArea.ANIMATIONS]), kind)

    def test_the_background_is_not_touched(self):
        plain, asked = self.layout().get_layout_info(), self.layout(messages_in_top=True).get_layout_info()
        self.assertEqual(box(plain["base"][DisplayArea.BACKGROUND]), box(asked["base"][DisplayArea.BACKGROUND]))
        self.assertEqual(box(plain["relative"][DisplayArea.BACKGROUND]), box(asked["relative"][DisplayArea.BACKGROUND]))

    def test_the_area_is_transparent_so_the_animation_is_seen_when_there_is_no_message(self):
        scheme = self.layout(messages_in_top=True).get_color_scheme_info()
        self.assertEqual(scheme[DisplayArea.MESSAGES]["fill"], (0, 0, 0, 0))
        self.assertIsNone(scheme[DisplayArea.MESSAGES]["outline"])

    def test_a_message_has_a_translucent_black_backdrop_of_the_configured_opacity(self):
        self.assertEqual(self.layout(messages_in_top=True).get_color_scheme_info()[DisplayArea.MESSAGES]["backdrop"], (0, 0, 0, 153))   # 0.6
        scheme = self.layout(messages_in_top=True, messages_backdrop_opacity=0.25).get_color_scheme_info()
        self.assertEqual(scheme[DisplayArea.MESSAGES]["backdrop"], (0, 0, 0, 64))

    def test_an_opacity_of_zero_means_no_backdrop(self):
        scheme = self.layout(messages_in_top=True, messages_backdrop_opacity=0).get_color_scheme_info()
        self.assertIsNone(scheme[DisplayArea.MESSAGES]["backdrop"])

    def test_no_other_area_and_no_other_layout_has_a_backdrop(self):
        for layout in (self.layout(messages_in_top=True), self.layout(), make_layout({})):
            scheme = layout.get_color_scheme_info()
            for area, entry in scheme.items():
                if area != DisplayArea.MESSAGES or not layout.messages_in_top():
                    self.assertNotIn("backdrop", entry if isinstance(entry, dict) else {}, area)

    def test_a_wrong_opacity_is_refused_with_the_name_of_the_key(self):
        for opacity in (-0.1, 1.5):
            with self.assertRaises(ValueError) as raised:
                self.layout(messages_in_top=True, messages_backdrop_opacity=opacity).get_color_scheme_info()
            self.assertIn("messages_backdrop_opacity", str(raised.exception))

    def test_it_needs_transparency(self):
        for mode in ("RGB", "L"):
            with self.assertRaises(ValueError) as raised:
                make_layout({"profile": "portrait", "portrait": {"messages_in_top": True}}, mode=mode).get_enabled_areas()
            self.assertIn("RGBA", str(raised.exception))
        # Not asked, no need for it.
        self.assertEqual(len(make_layout(mode="RGB").get_enabled_areas()), 2)

    def test_the_grid_profile_ignores_the_key(self):
        layout = make_layout({"profile": "grid", "portrait": {"messages_in_top": True}})
        self.assertFalse(layout.messages_in_top())
        self.assertEqual(len(layout.get_enabled_areas()), 6)


class DividerTests(unittest.TestCase):

    def test_it_is_a_one_pixel_orange_line_at_the_top_of_the_background_area(self):
        divider = make_layout().get_layout_info()["divider"]
        self.assertEqual(divider["area"], DisplayArea.BACKGROUND)
        self.assertEqual(box(divider["rectangle"]), (10, 0, 230, 1))
        self.assertEqual(divider["color"], "orange")

    def test_it_can_be_turned_off_and_its_room_goes_with_it(self):
        info = make_layout({"profile": "portrait", "portrait": {"divider": {"enabled": False}}}).get_layout_info()
        self.assertIsNone(info["divider"])
        self.assertEqual(info["relative"][DisplayArea.BACKGROUND].point_1.y, 4)   # only the gap

    def test_the_thickness_and_the_color_come_from_the_config(self):
        info = make_layout({"profile": "portrait", "portrait": {"divider": {"thickness": 3, "color": "white"}}}).get_layout_info()
        self.assertEqual(box(info["divider"]["rectangle"]), (10, 0, 230, 3))
        self.assertEqual(info["divider"]["color"], "white")
        self.assertEqual(info["relative"][DisplayArea.BACKGROUND].point_1.y, 7)


class PortraitColorsTests(unittest.TestCase):

    def test_no_frames_and_the_hidden_areas_are_transparent(self):
        scheme = make_layout().get_color_scheme_info()
        for area in (DisplayArea.ANIMATIONS, DisplayArea.BACKGROUND):
            self.assertIsNone(scheme[area]["outline"], area)
            self.assertEqual(scheme[area]["fill"], (0, 0, 0, 255), area)
        for area in (DisplayArea.MESSAGES, DisplayArea.STATUS, DisplayArea.BUTTONS_LEFT, DisplayArea.BUTTONS_RIGHT):
            self.assertEqual(scheme[area]["fill"], (0, 0, 0, 0), area)

    def test_without_transparency_the_hidden_areas_are_plain_background(self):
        scheme = make_layout(mode="RGB").get_color_scheme_info()
        self.assertEqual(scheme[DisplayArea.MESSAGES]["fill"], (0, 0, 0))


class DividerDrawingTests(unittest.TestCase):
    """ The line is part of the frame of the background area, so it is there after every clear of that area. """

    def draw(self, area):
        from PIL import Image, ImageDraw
        layout = make_layout()
        info = layout.get_layout_info()
        holder = methods_of("pitxu/lib/canvas_v2/macros/macros_base.py", ["base_frame_for_display_area", "_draw_divider"], {"DisplayArea": DisplayArea, "ImageDraw": ImageDraw, "Rectangle": Rectangle})()
        holder.layout_info = info
        holder.color_scheme_info = layout.get_color_scheme_info()
        holder.canvas = types.SimpleNamespace(COLOR_MODE="RGBA", COLOR_BACKGROUND=(0, 0, 0, 255), COLOR_CODES=Canvas.COLOR_CODES)
        holder._xlog = types.SimpleNamespace(warning=lambda m: None)
        base = info["base"][area]
        image = Image.new("RGBA", (base.point_2.x - base.point_1.x, base.point_2.y - base.point_1.y), (9, 9, 9, 255))
        holder.base_frame_for_display_area(ImageDraw.Draw(image), params={"display_area": area})
        return image

    def test_the_background_area_has_the_line_at_the_top_inside_the_margins(self):
        image = self.draw(DisplayArea.BACKGROUND)
        orange = Canvas.COLOR_CODES["orange"]["RGBA"]
        self.assertEqual(image.getpixel((120, 0)), orange)
        self.assertEqual(image.getpixel((10, 0)), orange)
        self.assertEqual(image.getpixel((229, 0)), orange)
        self.assertNotEqual(image.getpixel((5, 0)), orange)       # not in the margin
        self.assertNotEqual(image.getpixel((120, 1)), orange)     # one pixel thick
        self.assertEqual(image.getpixel((120, 20)), (0, 0, 0, 255))

    def test_the_backdrop_covers_the_area_translucent_and_only_when_asked_for(self):
        from PIL import Image
        for asked, expected in ((True, (0, 0, 0, 153)), (False, (0, 0, 0, 0))):
            layout = make_layout({"profile": "portrait", "portrait": {"messages_in_top": asked}})
            holder = methods_of("pitxu/lib/canvas_v2/macros/macros_base.py", ["draw_backdrop_for_display_area"], {"ImageDraw": ImageDraw, "Rectangle": Rectangle})()
            holder.layout_info = layout.get_layout_info()
            holder.color_scheme_info = layout.get_color_scheme_info()
            image = Image.new("RGBA", (240, 196), (0, 0, 0, 0))
            holder.draw_backdrop_for_display_area(ImageDraw.Draw(image), DisplayArea.MESSAGES)
            for point in ((0, 0), (120, 98), (239, 195)):
                self.assertEqual(image.getpixel(point), expected, (asked, point))

    def test_the_backdrop_leaves_the_animation_visible_under_it(self):
        from PIL import Image
        layout = make_layout({"profile": "portrait", "portrait": {"messages_in_top": True}})
        holder = methods_of("pitxu/lib/canvas_v2/macros/macros_base.py", ["draw_backdrop_for_display_area"], {"ImageDraw": ImageDraw, "Rectangle": Rectangle})()
        holder.layout_info, holder.color_scheme_info = layout.get_layout_info(), layout.get_color_scheme_info()
        message = Image.new("RGBA", (240, 196), (0, 0, 0, 0))
        holder.draw_backdrop_for_display_area(ImageDraw.Draw(message), DisplayArea.MESSAGES)
        screen = Image.new("RGBA", (240, 196), (255, 255, 255, 255))   # a white animation
        screen.alpha_composite(message)
        # 60% black over white: dimmed, not covered.
        self.assertEqual(screen.getpixel((100, 100))[:3], (102, 102, 102))

    def test_the_animations_area_has_no_line(self):
        image = self.draw(DisplayArea.ANIMATIONS)
        orange = Canvas.COLOR_CODES["orange"]["RGBA"]
        self.assertNotIn(orange, [image.getpixel((x, y)) for x in range(0, 240, 10) for y in range(0, 196, 7)])


if __name__ == "__main__":
    unittest.main()
