import logging

from pyxavi import Config

from pitxu.lib.abstract.xprocess import Xprocess
from pitxu.lib.objects import XprocAction

class XprocessDisplayBackground(Xprocess):
    '''
    Class to define the protocol for Display background processes.
    '''

    VERBOSE_DEBUG: bool = False

    def run_with_context(self, config: Config, logger: logging, action: XprocAction, param: any):
        # We're busy
        self._log_debug("XprocessDisplayBackground: Starting to process action, setting busy status.")
        self.set_busy()

        self._run_background_interaction(config, logger, action, param)

        # Now we're not
        self._log_debug("XprocessDisplayBackground: Finished processing action, unsetting busy status.")
        self.unset_busy()

    def _run_background_interaction(self, config: Config, logger: logging, action: XprocAction, param: any):

        # Shows the message received
        if action == XprocAction.LED and param != "":
            self.show(param)
        
        # Show the speaking effect. Every display decides what it is.
        if action == XprocAction.SAY:
            self.show_speaking()
        
        # Show the networking effect. Every display decides what it is.
        if action == XprocAction.NETWORKING:
            if isinstance(param, dict) and param.get("with_animation", True) is False:
                self.show_networking(with_animation=False)
            else:
                self.show_networking()
        
        if action == XprocAction.INTERACTION_HOLDING_PERCENTAGE and param != "":
            self.interaction_holding_percentage(int(param))

        if action == XprocAction.INTERACTION_HOLDING_PERCENTAGE_END:
            self.interaction_holding_percentage_end()

        if action == XprocAction.LISTENING_STARTED:
            self.listening_started()

        if action == XprocAction.LISTENING_ENDED:
            self.listening_ended()
        
        # Clears the background screen only
        if action == XprocAction.BACKGROUND_CLEAR or action == XprocAction.SOFT_CLEAR:
            self._log_debug("XprocessDisplayBackground: Clearing background screen only.")
            self.clear_background()
        
        if action == XprocAction.INIT_STEP and param is not None:
            step, text = param
            step = int(step)
            # For now, just show the step number as a message
            self.init_phase(step, text)
        
        # Now see if we need to do any extended action for the given action.
        self.extended_background_run(config, logger, action, param)
    
    def extended_background_run(self, config: Config, logger: logging, action: XprocAction, param: any):
        """
        This is called from _run_background_interaction(), allowing for child classes
        to easily extend the actions they manage without needing to override the whole method.
        """
        pass
    
    # ------- Common functions ---------
    
    def clear(self):
        raise NotImplementedError("clear() must be implemented in Display Background subclasses.")
    
    def soft_clear(self):
        raise NotImplementedError("soft_clear() must be implemented in Display Background subclasses.")

    # This is supposed to be the new clear for background only
    def clear_background(self):
        raise NotImplementedError("clear_background() must be implemented in Display Background subclasses.")
    
    def get_canvas_handler(self):
        raise NotImplementedError("get_canvas_handler() must be implemented in Display Background subclasses.")

    # ------- Background Interaction functions ---------
    
    def show_speaking(self):
        raise NotImplementedError("show_speaking() must be implemented in Display Background subclasses.")
    
    def show_networking(self, with_animation: bool = True):
        raise NotImplementedError("show_networking() must be implemented in Display Background subclasses.")

    def show(self, text: str):
        raise NotImplementedError("show() must be implemented in Display Background subclasses.")

    def init_phase(self, phase: int, text: str = None):
        raise NotImplementedError("init_phase() must be implemented in Display Background subclasses.")
    
    def interaction_holding_percentage(self, percentage: int):
        raise NotImplementedError("interaction_holding_percentage() must be implemented in Display Background subclasses.")

    def interaction_holding_percentage_end(self):
        # Let's not affect the other displays currently implemented.
        pass

    def listening_started(self):
        # Only the displays that have a listening state show it.
        pass

    def listening_ended(self):
        pass

    # ------- Communication with Flags ---------

    # Display busy control: is it already busy?
    def is_busy(self):
        # return self.read_shared_memory_flag(SHARED_LCD_BUSY)
        return self.read_shared_memory_flag(self.get_busy_flag())
    
    # Display busy control: set as busy
    def set_busy(self):
        # self.write_shared_memory_flag(SHARED_LCD_BUSY, True)
        self.write_shared_memory_flag(self.get_busy_flag(), True)

    # Display busy control: unset as busy
    def unset_busy(self):
        # self.write_shared_memory_flag(SHARED_LCD_BUSY, False)
        self.write_shared_memory_flag(self.get_busy_flag(), False)
