from pitxu.lib.abstract.base_lcd import BaseLcd
from pitxu.lib.dsi_lcd.device_wrapper import DeviceWrapper


class DsiLcd(BaseLcd):
    '''
    The DSI LCD display (the one of the Main), inside a sub-process (child).
    All that it does is in BaseLcd: this class only says what is its own, the device and the name.
    '''

    VERBOSE_DEBUG: bool = False

    DISPLAY_NAME: str = "DSI LCD"
    DEFAULT_CONFIG_PREFIX: str = "dsi_lcd"

    def get_process_name(self) -> str:
        return "DsiLcd"

    def _create_device(self):
        return DeviceWrapper(config=self._xconfig, params=self._xparams)
