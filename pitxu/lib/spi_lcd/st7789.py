from pyxavi import Config, Dictionary
from pitxu.lib.abstract.pyxavi import PyXavi
from pitxu.lib.spi_lcd.frame import native_size, rgb565_bytes, to_native, validate_rotation

from PIL import Image

import RPi.GPIO as GPIO
import spidev
import time


class ST7789(PyXavi):
    """
    Driver for the ST7789 display controller.

    It has been stripped out from the original WhisPlay library so that it only initializes
    and controls the ST7789 display, without any other extra functionality. This way, we
    can integrate it better into our per-module architecture.

    The panel is 240 wide and 280 tall (portrait). The image that the display draws may be in another orientation:
    `lcd.rotate` (0, 90, 180 or 270 degrees, counterclockwise) turns it on the way to the panel. See frame.py.
    Only the rectangle that changed is sent (`region`), through a window of the controller.
    """

    # The panel, in its native orientation
    LCD_WIDTH = 240
    LCD_HEIGHT = 280
    # The controller has more rows than the panel shows (320): the panel starts this many rows down.
    ROW_OFFSET = 20
    DC_PIN = 13
    RST_PIN = 7
    LED_PIN = 15

    DEFAULT_SPI_SPEED_HZ = 100_000_000
    # The backlight PWM is made by software: it wakes up twice per cycle, so every Hz costs CPU. See `lcd.backlight_pwm_hz`.
    DEFAULT_BACKLIGHT_PWM_HZ = 1000

    backlight_mode: bool = True  # True uses PWM to adjust brightness, False uses simple switch control
    backlight_pwm = None  # Object for PWM control of backlight brightness. Only exists while the level is in between 0 and 100.
    spi: spidev.SpiDev = None

    def __init__(self, config: Config, params: Dictionary):
        super(ST7789, self).init_pyxavi(config=config, params=params)

        # What the display draws is turned this many degrees to be shown on the panel.
        self.rotation = validate_rotation(self._xconfig.get("lcd.rotate", 0))
        self.backlight_pwm_hz = self._validate_pwm_hz(self._xconfig.get("lcd.backlight_pwm_hz", self.DEFAULT_BACKLIGHT_PWM_HZ))

        # Initialize GPIO
        GPIO.setmode(GPIO.BOARD)
        GPIO.setwarnings(True)
        GPIO.setup([self.DC_PIN, self.RST_PIN, self.LED_PIN], GPIO.OUT)
        GPIO.output(self.LED_PIN, GPIO.LOW)  # Enable backlight

        # Initialize SPI
        self.spi = spidev.SpiDev()
        self.spi.open(0, 0)
        self.spi.max_speed_hz = int(self._xconfig.get("lcd.spi_speed_hz", self.DEFAULT_SPI_SPEED_HZ))
        self.spi.mode = 0b00

        self._detect_raspberry_pi_version()
        self.set_backlight(self._xconfig.get("lcd.brightness", 50))
        self._reset_lcd()
        self._init_display()
        self.fill_screen(0)

    # ---- Backlight ----

    @staticmethod
    def _validate_pwm_hz(value) -> float:
        try:
            hz = float(value)
        except (TypeError, ValueError):
            hz = 0.0
        if hz <= 0:
            raise ValueError(f"lcd.backlight_pwm_hz must be a number above 0, got {value!r}.")
        return hz

    def _stop_backlight_pwm(self):
        """ The PWM wakes up the CPU all the time, so it only lives while the level needs it. """
        if self.backlight_pwm is not None:
            self.backlight_pwm.stop()
            self.backlight_pwm = None

    def set_backlight(self, brightness):
        if self.backlight_mode:  # PWM mode
            if not 0 <= brightness <= 100:
                return
            if brightness in (0, 100):
                # Fully off or fully on does not need a PWM: the pin is held steady (the backlight is on when it is LOW).
                self._stop_backlight_pwm()
                GPIO.output(self.LED_PIN, GPIO.HIGH if brightness == 0 else GPIO.LOW)
                return
            duty_cycle = 100 - brightness
            if self.backlight_pwm is None:
                self.backlight_pwm = GPIO.PWM(self.LED_PIN, self.backlight_pwm_hz)
                self.backlight_pwm.start(duty_cycle)
            else:
                self.backlight_pwm.ChangeDutyCycle(duty_cycle)
        else:  # Simple switch mode
            if brightness == 0:
                GPIO.output(self.LED_PIN, GPIO.HIGH)  # Backlight off
            else:
                GPIO.output(self.LED_PIN, GPIO.LOW)  # Backlight on

    def set_backlight_mode(self, mode):
        """
        Set the backlight mode
        :param mode: True uses PWM to adjust brightness, False uses simple switch control
        """
        if mode == self.backlight_mode:
            return  # Mode has not changed, no need to operate

        if mode:  # Switch to PWM mode: the PWM is made by the next set_backlight(), when the level needs it
            pass
        else:  # Switch to simple switch mode
            self._stop_backlight_pwm()
            GPIO.output(self.LED_PIN, GPIO.HIGH)  # Ensure backlight is on
        self.backlight_mode = mode

    # ---- The controller ----

    def _reset_lcd(self):
        GPIO.output(self.RST_PIN, GPIO.HIGH)
        time.sleep(0.1)
        GPIO.output(self.RST_PIN, GPIO.LOW)
        time.sleep(0.1)
        GPIO.output(self.RST_PIN, GPIO.HIGH)
        time.sleep(0.12)

    def clear(self):
        # Paint the entire screen black
        self.fill_screen(0)

    def close(self):
        """ Leaves the panel dark and the pins free. """
        try:
            self.fill_screen(0)
            self._stop_backlight_pwm()
            self.spi.close()
        except Exception as e:
            self._xlog.warning(f"Could not close the LCD cleanly: {e}")

    def _init_display(self):
        self._send_command(0x11)
        time.sleep(0.12)
        # 0x00: portrait, the orientation of the panel. The image is turned by us (see frame.py), never by the controller.
        self._send_command(0x36, 0x00)
        self._send_command(0x3A, 0x05)
        self._send_command(0xB2, 0x0C, 0x0C, 0x00, 0x33, 0x33)
        self._send_command(0xB7, 0x35)
        self._send_command(0xBB, 0x32)
        self._send_command(0xC2, 0x01)
        self._send_command(0xC3, 0x15)
        self._send_command(0xC4, 0x20)
        self._send_command(0xC6, 0x0F)
        self._send_command(0xD0, 0xA4, 0xA1)
        self._send_command(
            0xE0,
            0xD0, 0x08, 0x0E, 0x09, 0x09, 0x05, 0x31,
            0x33, 0x48, 0x17, 0x14, 0x15, 0x31, 0x34,
        )
        self._send_command(
            0xE1,
            0xD0, 0x08, 0x0E, 0x09, 0x09, 0x15, 0x31,
            0x33, 0x48, 0x17, 0x14, 0x15, 0x31, 0x34,
        )
        self._send_command(0x21)
        self._send_command(0x29)

    def _send_command(self, cmd, *args):
        GPIO.output(self.DC_PIN, GPIO.LOW)
        self.spi.xfer2([cmd])
        if args:
            GPIO.output(self.DC_PIN, GPIO.HIGH)
            self._send_data(bytes(args))

    def _send_data(self, data: bytes):
        GPIO.output(self.DC_PIN, GPIO.HIGH)

        try:
            self.spi.writebytes2(data)
        except AttributeError:
            max_chunk = 4096
            for i in range(0, len(data), max_chunk):
                self.spi.writebytes(list(data[i : i + max_chunk]))

    def set_window(self, x0, y0, x1, y1):
        """ The rectangle (both corners included) that the next pixels go to, in the native orientation of the panel. """
        self._send_command(0x2A, x0 >> 8, x0 & 0xFF, x1 >> 8, x1 & 0xFF)
        self._send_command(
            0x2B,
            (y0 + self.ROW_OFFSET) >> 8, (y0 + self.ROW_OFFSET) & 0xFF,
            (y1 + self.ROW_OFFSET) >> 8, (y1 + self.ROW_OFFSET) & 0xFF)
        self._send_command(0x2C)

    # ---- Drawing ----

    def draw_pixel(self, x, y, color):
        if x >= self.LCD_WIDTH or y >= self.LCD_HEIGHT:
            return
        self.set_window(x, y, x, y)
        self._send_data(bytes([(color >> 8) & 0xFF, color & 0xFF]))

    def draw_line(self, x0, y0, x1, y1, color):
        dx = abs(x1 - x0)
        dy = abs(y1 - y0)
        sx = 1 if x0 < x1 else -1
        sy = 1 if y0 < y1 else -1
        err = dx - dy

        while True:
            self.draw_pixel(x0, y0, color)
            if x0 == x1 and y0 == y1:
                break
            e2 = 2 * err
            if e2 > -dy:
                err -= dy
                x0 += sx
            if e2 < dx:
                err += dx
                y0 += sy

    def fill_screen(self, color):
        self.set_window(0, 0, self.LCD_WIDTH - 1, self.LCD_HEIGHT - 1)
        self._send_data(bytes([(color >> 8) & 0xFF, color & 0xFF]) * (self.LCD_WIDTH * self.LCD_HEIGHT))

    def get_logical_size(self) -> tuple[int, int]:
        """ The size of the images that this panel takes, given its rotation. """
        return native_size((self.LCD_WIDTH, self.LCD_HEIGHT), self.rotation)

    def draw_image(self, image: Image.Image, region: tuple[int, int, int, int] | None = None):
        """
        Shows the image, which has the logical size of the display (see get_logical_size()).

        Args:
            region: (left, top, right, bottom) of the image. The rest of it is what the panel already shows,
                so only that rectangle is sent.
        """
        if image.size != self.get_logical_size():
            raise ValueError(f"The LCD takes images of {self.get_logical_size()} (rotation {self.rotation}), got {image.size}.")

        piece, (left, top, right, bottom) = to_native(image, self.rotation, region)
        self.set_window(left, top, right - 1, bottom - 1)
        self._send_data(rgb565_bytes(piece))

    # ---- Hardware ----

    def _detect_raspberry_pi_version(self):
        """
        Detect the Raspberry Pi hardware version and set the backlight mode according to the version
        """
        try:
            with open("/proc/cpuinfo", "r") as f:
                lines = f.readlines()
                model_name = None
                for line in lines:
                    if line.startswith("Model"):
                        model_name = line.strip().split(":")[1].strip()
                        break
                if model_name:
                    if "Zero" in model_name and "2" not in model_name:
                        # A Zero or a Zero W
                        self.backlight_mode = False  # Use simple switch mode
                    else:
                        # The other models (Zero 2 W, 3B, 4B...)
                        self.backlight_mode = True  # Use PWM mode
                        self._xlog.debug(f"Detected hardware: {model_name}, Backlight mode: {'PWM' if self.backlight_mode else 'Simple Switch'}")
                else:
                    self._xlog.warning("Model name not found in /proc/cpuinfo")
                    self.backlight_mode = True  # Use PWM mode by default
        except Exception as e:
            self._xlog.error(f"Error detecting hardware version: {e}")
            self.backlight_mode = True  # Use PWM mode by default
