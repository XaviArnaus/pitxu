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

    def test_the_animations_area_has_no_line(self):
        image = self.draw(DisplayArea.ANIMATIONS)
        orange = Canvas.COLOR_CODES["orange"]["RGBA"]
        self.assertNotIn(orange, [image.getpixel((x, y)) for x in range(0, 240, 10) for y in range(0, 196, 7)])


if __name__ == "__main__":
    unittest.main()
