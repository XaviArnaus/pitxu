"""BaseLcd: what the LCD displays share, and that the DSI and the SPI ones are siblings that do not depend on each other."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

try:
    from pitxu.lib.abstract.base_lcd import BaseLcd
    from pitxu.lib.dsi_lcd.dsi_lcd import DsiLcd
    from pitxu.lib.spi_lcd.spi_lcd import SpiLcd
    IMPORTED, WHY = True, None
except Exception as error:  # The displays need the whole stack of the application: not every box has it.
    IMPORTED, WHY = False, error


@unittest.skipUnless(IMPORTED, f"the displays cannot be imported here: {WHY}")
class SiblingsTests(unittest.TestCase):

    def test_both_displays_inherit_the_base_and_neither_inherits_the_other(self):
        self.assertTrue(issubclass(DsiLcd, BaseLcd) and issubclass(SpiLcd, BaseLcd))
        self.assertFalse(issubclass(SpiLcd, DsiLcd))
        self.assertFalse(issubclass(DsiLcd, SpiLcd))

    def test_the_spi_display_does_not_import_the_dsi_one(self):
        for path in ("pitxu/lib/spi_lcd/spi_lcd.py", "pitxu/lib/abstract/base_lcd.py"):
            source = read_file(os.path.join(REPO, path))
            self.assertNotIn("dsi_lcd", source.replace("dsi_lcd\"", "").replace("`dsi_lcd`", "").replace("'dsi_lcd'", ""), path)

    def test_the_base_has_the_behaviour_and_the_displays_only_what_is_theirs(self):
        own = {"get_process_name", "_create_device", "DISPLAY_NAME", "DEFAULT_CONFIG_PREFIX", "VERBOSE_DEBUG"}
        defined = {name for name in DsiLcd.__dict__ if not name.startswith("__") and name not in ("_abc_impl", "_is_protocol")}
        self.assertEqual(defined - own, set())
        for name in ("initialize", "finish", "show_error", "show_thinking", "show_networking", "listening_started", "clear"):
            self.assertIn(name, BaseLcd.__dict__)
            self.assertNotIn(name, DsiLcd.__dict__)

    def test_every_display_names_itself_and_its_config(self):
        self.assertEqual((DsiLcd.DISPLAY_NAME, DsiLcd.DEFAULT_CONFIG_PREFIX), ("DSI LCD", "dsi_lcd"))
        self.assertEqual((SpiLcd.DISPLAY_NAME, SpiLcd.DEFAULT_CONFIG_PREFIX), ("SPI LCD", "lcd"))
        self.assertEqual((DsiLcd.get_process_name(None), SpiLcd.get_process_name(None)), ("DsiLcd", "SpiLcd"))

    def test_the_base_has_no_device_it_is_each_display_that_makes_its_own(self):
        with self.assertRaises(NotImplementedError):
            BaseLcd._create_device(None)

    def test_the_spi_display_wraps_what_the_base_implements_and_ignores_what_it_does_not(self):
        for name in SpiLcd.FOREGROUND_METHODS + SpiLcd.STATUS_METHODS:
            self.assertIn(name, SpiLcd.__dict__, name)
        # Implemented by the base: the wrapper has something to call. Not implemented: it can only ignore.
        self.assertIn("show_arbitrary_text_on_foreground", BaseLcd.__dict__)
        self.assertNotIn("splash_ready", BaseLcd.__dict__)

    def test_the_log_lines_name_the_display(self):
        source = read_file(os.path.join(REPO, "pitxu/lib/abstract/base_lcd.py"))
        self.assertNotIn("on DSI LCD", source)
        self.assertNotIn("Showing arbitrary text on DSI", source)


if __name__ == "__main__":
    unittest.main()
