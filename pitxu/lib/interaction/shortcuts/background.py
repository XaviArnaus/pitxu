from pyxavi import Config, Dictionary

from pitxu.lib.objects import XprocAction
from pitxu.lib.interaction.shortcuts.shortcut_base import ShortcutBase

from definitions import QUEUE_DSI_LCD, SHARED_NETWORK_BUSY, SHARED_CHATBOT_BUSY

class Background(ShortcutBase):
    """
    Shortcuts to send interactions to the background display
    """
    
    VERBOSE_DEBUG: bool = True

    def __init__(self, config: Config = None, params: Dictionary = None):
        super(Background, self).__init__(config=config, params=params)

        self._xlog.info("Initializing Background interaction shortcuts.")
    
    # --------- (Proxy) Functions to trigger interactions ---------
    
    def show_networking(self, with_animation: bool = True):
        """
        Triggers a "networking" interaction on the background display.

        This needs the SHARED_NETWORK_BUSY flag to be set by the Communication/Main process.
        `with_animation` False asks for the effect alone, without the animation that goes with it (the thinking emoji).
        """

        self._log_debug("🤖 Triggering networking interaction on background display.")

        if with_animation:
            self.process_pool.send(self.get_queue(), XprocAction.NETWORKING)
        else:
            self.process_pool.send(self.get_queue(), XprocAction.NETWORKING, {"with_animation": False})
    
    def show_interaction_holding_percentage(self, percentage: int):
        """
        Shows the interaction holding percentage on the background display.

        Args:
            percentage (int): The percentage of time left for the interaction.
        """
        self._log_debug(f"🚥 Showing interaction holding percentage {percentage}% on background display")
        self.process_pool.send(self.get_queue(), XprocAction.INTERACTION_HOLDING_PERCENTAGE, percentage)

    def end_interaction_holding_percentage(self):
        self._log_debug("🚥 Ending interaction holding percentage on background display")
        self.process_pool.send(self.get_queue(), XprocAction.INTERACTION_HOLDING_PERCENTAGE_END)

    def show_listening(self):
        """ The microphone is open for the user: the display shows that Pitxu listens (the displays that have nothing for it ignore it). """
        self._log_debug("👂 Showing the listening state on background display")
        self.process_pool.send(self.get_queue(), XprocAction.LISTENING_STARTED)

    def end_listening(self):
        """ The turn ended without the thinking state taking the place of the listening one. """
        self._log_debug("👂 Ending the listening state on background display")
        self.process_pool.send(self.get_queue(), XprocAction.LISTENING_ENDED)


    # --------- (Proxy) Functions to clear screens ---------

    def soft_clear(self):
        self.process_pool.send(self.get_queue(), XprocAction.BACKGROUND_CLEAR)
    
    def clear_device(self):
        """
        Clear the display device, the hard way.
        """
        self._xlog.debug("🧹 Clearing the display device.")

        self.process_pool.send(QUEUE_DSI_LCD, XprocAction.CLEAR)
        
