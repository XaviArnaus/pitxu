from datetime import datetime

from pyxavi import Config, Dictionary
from pitxu.lib.abstract.device import Device
from pitxu.lib.abstract.pyxavi import PyXavi

from PIL import Image


class DeviceWrapper(PyXavi, Device):
    '''
    Wrapper for the SPI LCD's device class (the ST7789), in order to apply emulation if required.

    The images that it takes are in the logical orientation of the display: the one of `lcd.size`.
    The real device turns them to the one of the panel (`lcd.rotate`), the mocked one keeps them as they are.
    '''

    DEFAULT_STORAGE_PATH = "storage/"
    DEFAULT_MOCKED_IMAGES_PATH = "mocked/lcd/"

    path_for_mocked_images: str = None

    device = None
    _mocked_brightness: float = 100.0

    VERBOSE_DEBUG: bool = False

    def __init__(self, config: Config, params: Dictionary):
        super(DeviceWrapper, self).init_pyxavi(config=config, params=params)

        if self.is_spi_allowed():
            # Imported here: the drivers only exist in the Raspberry Pi.
            from pitxu.lib.spi_lcd.st7789 import ST7789
            self.device = ST7789(config=config, params=params)
            self._check_size_fits_the_panel()
        else:
            import os
            self.path_for_mocked_images = self._xconfig.get("storage.path", self.DEFAULT_STORAGE_PATH) + self.DEFAULT_MOCKED_IMAGES_PATH
            if os.path.exists(self.path_for_mocked_images) == False:
                os.makedirs(self.path_for_mocked_images)

    def _check_size_fits_the_panel(self):
        """ The configured size and rotation have to describe the panel, or every frame would fail. Better to know now. """
        size = (int(self._xconfig.get("lcd.size.x")), int(self._xconfig.get("lcd.size.y")))
        expected = self.device.get_logical_size()
        if size != expected:
            raise ValueError(
                f"'lcd.size' is {size[0]}x{size[1]}, but the panel with 'lcd.rotate' {self.device.rotation} takes "
                f"{expected[0]}x{expected[1]}. In portrait it is 240x280 with rotate 0; in landscape, 280x240 with rotate 90 or 270.")

    def display(self, image: Image.Image, partial: bool = True, region: tuple[int, int, int, int] | None = None):
        """
        Shows the image, which is always the whole frame.

        The mocked display ALWAYS stores the whole frame, whatever happens with the real device: the mocked pictures
        are what allows to test the app without the hardware (reading them), so they can never be partial.
        Any optimization that writes only a part of the frame is only for the real device.

        Args:
            region: (left, top, right, bottom). Only for the real device: the rest of the image is what it already shows,
                so it writes only that rectangle. The mocked display ignores it and stores the whole image.
        """
        if self.is_spi_allowed():
            self.device.draw_image(image, region=region)
        else:
            if (self._xconfig.get("displays.discard_mocked_images", False)):
                self._log_debug("Won't store mocked image due to [displays.discard_mocked_images].")
            else:
                file_path = self.path_for_mocked_images + datetime.now().strftime("%Y%m%d-%H%M%S.%f") + ".png"
                image.save(file_path)

            # The latest we always save.
            file_path = self.path_for_mocked_images + "_latest.png"
            image.save(file_path)

    def clear(self, screen_size: tuple[int, int] | None = None):
        if self.is_spi_allowed():
            self.device.clear()
        else:
            if screen_size is None:
                self._xlog.debug("No screen size provided for clearing the mocked LCD, ignoring.")
            else:
                self.display(Image.new("RGBA", screen_size, "black"))

    def set_brightness(self, percent: float) -> bool:
        """
        Sets the brightness of the backlight, in percent (0-100). The mocked display only remembers it.
        Returns True if it was applied.
        """
        if self.is_spi_allowed():
            try:
                self.device.set_backlight(percent)
                return True
            except Exception as e:
                self._xlog.warning(f"Could not set the brightness to {percent}%: {e}")
                return False
        self._mocked_brightness = percent
        self._log_debug(f"Mocked brightness set to {percent}%.")
        return True

    def close(self):
        if self.is_spi_allowed():
            self.device.close()

    def is_spi_allowed(self) -> bool:
        import platform

        os = platform.system()
        if (os.lower() != "linux"):
            self._log_debug("OS is not Linux, auto mocking LCD")
            return False
        if (self._xconfig.get("lcd.mock", True)):
            self._log_debug("Mocking LCD by Config")
            return False
        return True
