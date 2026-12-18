"""What goes to the ST7789: the orientation (any rotation, whole or by region) and the pixels in RGB565 (no hardware)."""
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

from PIL import Image

from pitxu.lib.spi_lcd.frame import native_size, rgb565_bytes, rotate_box, to_native, validate_rotation


def noisy_image(size, seed=1):
    random.seed(seed)
    image = Image.new("RGBA", size)
    image.putdata([(random.randrange(256), random.randrange(256), random.randrange(256), 255) for _ in range(size[0] * size[1])])
    return image


class RotationTests(unittest.TestCase):

    def test_only_the_four_rotations_exist(self):
        for rotation in (0, 90, 180, 270):
            self.assertEqual(validate_rotation(rotation), rotation)
        for wrong in (45, -90, 360, "left"):
            with self.assertRaises(ValueError):
                validate_rotation(wrong)

    def test_the_size_is_swapped_by_the_sideways_rotations(self):
        self.assertEqual(native_size((240, 280), 0), (240, 280))
        self.assertEqual(native_size((240, 280), 180), (240, 280))
        self.assertEqual(native_size((280, 240), 90), (240, 280))
        self.assertEqual(native_size((280, 240), 270), (240, 280))

    def test_the_whole_image_is_what_PIL_rotates(self):
        for rotation, size in ((0, (240, 280)), (90, (280, 240)), (180, (240, 280)), (270, (280, 240))):
            image = noisy_image(size)
            piece, box = to_native(image, rotation)
            expected = image.rotate(rotation, expand=True) if rotation else image
            self.assertEqual(piece.tobytes(), expected.tobytes(), rotation)
            self.assertEqual(box, (0, 0, 240, 280), rotation)

    def test_a_region_lands_where_the_whole_rotation_puts_it(self):
        # The strongest check: paste the turned region over the turned previous frame, and it has to be the turned new frame.
        for rotation, size in ((0, (240, 280)), (90, (280, 240)), (180, (240, 280)), (270, (280, 240))):
            before, after = noisy_image(size, 1), noisy_image(size, 2)
            region = (30, 20, 111, 77)
            # `after` is the frame that the panel shows when only the region was sent over `before`.
            frame = before.copy()
            frame.paste(after.crop(region), region[:2])

            panel = (before.rotate(rotation, expand=True) if rotation else before.copy())
            piece, box = to_native(frame, rotation, region)
            panel.paste(piece, box[:2])

            expected = frame.rotate(rotation, expand=True) if rotation else frame
            self.assertEqual(panel.tobytes(), expected.tobytes(), rotation)
            self.assertEqual((box[2] - box[0], box[3] - box[1]), piece.size, rotation)

    def test_a_region_is_cut_to_the_image(self):
        image = noisy_image((240, 280))
        piece, box = to_native(image, 0, (-10, -10, 300, 40))
        self.assertEqual(box, (0, 0, 240, 40))
        self.assertEqual(piece.size, (240, 40))

    def test_a_region_with_nothing_inside_is_an_error(self):
        with self.assertRaises(ValueError):
            to_native(noisy_image((240, 280)), 0, (300, 0, 400, 10))
        with self.assertRaises(ValueError):
            to_native(noisy_image((240, 280)), 0, (10, 10, 10, 50))

    def test_the_box_of_a_corner_goes_to_the_corner_of_its_rotation(self):
        # The top left pixel of a landscape image, turned 90 degrees counterclockwise, is at the bottom left of the panel.
        self.assertEqual(rotate_box((0, 0, 1, 1), (280, 240), 90), (0, 279, 1, 280))
        self.assertEqual(rotate_box((0, 0, 1, 1), (240, 280), 180), (239, 279, 240, 280))
        self.assertEqual(rotate_box((0, 0, 1, 1), (280, 240), 270), (239, 0, 240, 1))


class PixelsTests(unittest.TestCase):

    def test_the_colors_are_rgb565_big_endian(self):
        image = Image.new("RGBA", (6, 1))
        image.putdata([(255, 255, 255, 255), (0, 0, 0, 255), (255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255), (255, 165, 0, 255)])
        self.assertEqual(rgb565_bytes(image).hex(), "ffff" "0000" "f800" "07e0" "001f" "fd20")

    def test_it_is_two_bytes_per_pixel_and_the_transparency_is_ignored(self):
        image = Image.new("RGBA", (5, 3), (10, 20, 30, 0))
        self.assertEqual(len(rgb565_bytes(image)), 5 * 3 * 2)
        self.assertEqual(rgb565_bytes(image), rgb565_bytes(image.convert("RGB")))

    def test_other_modes_are_converted(self):
        self.assertEqual(rgb565_bytes(Image.new("L", (2, 2), 255)), b"\xff\xff" * 4)
        self.assertEqual(rgb565_bytes(Image.new("1", (2, 2), 0)), b"\x00\x00" * 4)


if __name__ == "__main__":
    unittest.main()
