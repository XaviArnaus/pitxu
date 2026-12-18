from pyxavi import Config, Dictionary, full_stack

from pitxu.lib.abstract.pyxavi import PyXavi
from pitxu.lib.abstract.command import Command
from pitxu.lib.interaction.interaction import Interaction
from pitxu.lib.interaction.shortcuts.status import Status
from pitxu.lib.utils.xtime import Xtime

import logging
from pitxu.lib.tooling.tool_roles import ToolRole


class SystemDate(PyXavi, Command):

    status_shortcuts: Status = None

    def __init__(self, config: Config = None, params: Dictionary = None):
        super(SystemDate, self).init_pyxavi(config=config, params=params)

        if self._xparams.key_exists("status_shortcuts"):
            self.status_shortcuts = self._xparams.get("status_shortcuts")
        else:
            self._xlog.warning("Missing 'status_shortcuts' parameter in SystemDate initialization.")

    format = "%Y-%m-%d"  # E.g., 2023-12-25
    displayed_format = "%d.%m.%Y"  # E.g., 25.12.2023

    def get_local_system_date(self) -> str:
        '''
        Get the local system date in Year-Month-Day format, followed by the day of the week.
        
        Returns:
            str: The current date in Year-Month-Day format and the day of the week in brackets,
                like "2026-11-23 (Monday)"
        '''
        try:
            if self.status_shortcuts:
                self.status_shortcuts.add_new_status_line(f"🔧 Date: Getting date from local system")
            now = Xtime.now()
            return f"{Xtime.datetime_to_str(now, self.format)} ({Xtime.weekday_name(now)})"
        except Exception as e:
            self._xlog.error(f"Error getting current date: {e}")
            return "Error"
    
    def callback_show_date(self, log: logging, interaction: Interaction, value: any, args: dict = None) -> None:
        """
        Callback for `get_local_system_date` that gets called AFTER chatbot from `main`.

        With this, we have the `main` context to play with for the given function call.
        For example, show the date in the eInk while we TTS the anwer from the Chatbot.

        It is meant to trigger stuff, not to return anything.
        Yeah, it couples it with other parts (why would I couple it with the eInk class?),
        but is thought as a feature of the application. Is the application that needs to evolve
        to abstract these actions (and therefore the communication() method there).

        Args:
            main_instance: The `main` application instance.
            value: The value returned from the Chatbot AFTER it ran `get_local_system_date`.

        """
        log.info(f"The current date in the callback is: {value}")

        try:
            # The value is the date followed by the day of the week: "2026-11-23 (Monday)". We show only the date.
            date_obj = Xtime.str_to_datetime(str(value).split(" ")[0], self.format)
            value = Xtime.datetime_to_str(date_obj, self.displayed_format)

            log.debug(f"📆 Showing date on Foreground Display: {value}")
            interaction.show_arbitrary_text_on_foreground_while_speaking(
                icon="📆",
                text=value,
                font_size=interaction.get_canvas_from_foreground_display().FONT_SIZE_BIG)
        except Exception as e:
            log.error(f"🛑 Error showing date on Foreground Display: {e}")
            log.debug(full_stack())

    def get_tool_definition(self) -> list[callable]:
        """
        Returns the methods of the class that will be used as tools by the chatbot.

        It is used by ChatbotSessionManager to register the tools and link functions with callbacks.
        """
        return [self.get_local_system_date]

    def get_tool_roles(self) -> dict[str, str]:
        """
        The date is what the user asks for when it is alone, and a helper (to compute a reminder, for example) when it is not.
        """
        return {
            "get_local_system_date": ToolRole.LOOKUP,
        }

    def get_callback_by_given_function_name(self, function_name: str) -> callable:
        """
        Gets the callback function for a given function name.

        It expects the function_name because a class may provide multiple functions as tools.

        Args:
            function_name: The name of the function to get the callback for.
        """
        if function_name == "get_local_system_date":
            return self.callback_show_date
        return self.default_empty_callback