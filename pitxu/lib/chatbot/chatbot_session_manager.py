import functools
import inspect

from pyxavi import Config, Dictionary

from pitxu.lib.abstract.pyxavi import PyXavi
from pitxu.lib.abstract.command import Command
from pitxu.lib.utils.device_monitor import DeviceMonitor
from pitxu.lib.tooling.remote_tools import route_tool
from pitxu.lib.command import SystemDate, SystemTime, SystemNetwork, SystemPowerManagement, SystemVolume, SystemLanguage, \
                                SystemJsonMetrics, SystemConversationFlow,\
                                WorldPosition, WorldWeather, WorldWikipedia, WorldWget, WorldGithub,\
                                GoogleMaps, GoogleSearch, GoogleCode,\
                                TrivagoMCPAccommodationSearch,\
                                StatefulReminders, StatefulLists, StatefulMemory,\
                                ServiceMail, ServicePrint

class ChatbotSessionManager(PyXavi):

    ENABLE_TOOLS = True
    ENABLE_TRIVAGO_MCP = False

    mcp_clients = {}
    clients = {}

    session_handlers = {}
    tools = []

    # The tools that act on the device of Main. While a Client has the turn they must not run on Main by mistake: the
    # model is told they are not available. It can be changed in `remote.blocked_tools` (an empty list blocks nothing).
    DEFAULT_REMOTE_BLOCKED_TOOLS = (
        "set_local_system_speaker_volume_level",
        "set_local_system_speaker_mute_status",
        "set_local_system_microphone_volume_level",
        "set_local_system_microphone_mute_status",
        "shutdown_local_machine",
        "reboot_local_machine",
        "restart_application",
        "turn_off_screen",
        "turn_on_screen",
        "is_screen_on",
    )
    # The tools that change Main as a whole (not the device that has the turn). They run on Main also while a Client has the
    #   turn, and Main applies what they decide itself (the language change restarts Main). The Client must not react to
    #   them: it would do to itself what Main did to Main.
    MAIN_TOOLS_WITHOUT_CLIENT_REACTION = ("change_system_language",)
    BLOCKED_TOOL_ANSWER = "Error: this action is not available from this device."

    # Tells if a Client has the turn right now. Main sets it. Without it nothing is ever blocked.
    _remote_turn_active: callable = None
    # The broker that asks the devices to run the tools of `remote.device_tools`. Without it they are guarded like the blocked ones.
    _tool_broker = None

    def __init__(self, config: Config, params: Dictionary):
        super(ChatbotSessionManager, self).init_pyxavi(config=config, params=params)

    def set_remote_turn_guard(self, is_remote_turn_active: callable):
        """ Main gives the function that tells if a Client has the turn. It is asked every time a blocked tool is called. """
        self._remote_turn_active = is_remote_turn_active

    def set_tool_broker(self, broker):
        """ Main gives the broker that asks the devices to run tools (see `remote.device_tools`). """
        self._tool_broker = broker

    def _device_tool_names(self) -> set:
        """ The tools that run on the device that has the turn, not on Main. None by default. """
        return set(self._xconfig.get("remote.device_tools", None) or ())

    def _place_tool(self, tool: callable, blocked_names: set, device_names: set) -> callable:
        """
        Where the tool runs. Device tools go through the broker: Main's own turns run them here, a Client's turn runs them on
        the Client (or the chatbot is told they are not available there). Blocked tools do not run while a Client has the turn.
        The rest runs on Main always. The tool keeps its name, signature and description: the model sees no difference.
        """
        if tool.__name__ in device_names and self._tool_broker is not None:
            return route_tool(tool, self._tool_broker, not_available=self.BLOCKED_TOOL_ANSWER)
        if tool.__name__ in blocked_names or tool.__name__ in device_names:
            return self._guard_tool(tool)
        return tool

    def _blocked_remote_tool_names(self) -> set:
        names = self._xconfig.get("remote.blocked_tools", None)
        if names is None:
            names = self.DEFAULT_REMOTE_BLOCKED_TOOLS
        return set(names or ())

    def _guard_tool(self, tool: callable) -> callable:
        """
        The same tool (same name, signature and description for the model) that, while a Client has the turn, does not run and
        answers that it is not available.
        """
        manager = self

        def is_blocked() -> bool:
            guard = manager._remote_turn_active
            try:
                return bool(guard()) if guard is not None else False
            except Exception:
                # If it cannot be known, better not to touch the device.
                return True

        if inspect.iscoroutinefunction(tool):
            @functools.wraps(tool)
            async def guarded(*args, **kwargs):
                if is_blocked():
                    manager._xlog.warning(f"ChatbotSessionManager: tool [{tool.__name__}] blocked, a Client has the turn.")
                    return manager.BLOCKED_TOOL_ANSWER
                return await tool(*args, **kwargs)
        else:
            @functools.wraps(tool)
            def guarded(*args, **kwargs):
                if is_blocked():
                    manager._xlog.warning(f"ChatbotSessionManager: tool [{tool.__name__}] blocked, a Client has the turn.")
                    return manager.BLOCKED_TOOL_ANSWER
                return tool(*args, **kwargs)
        return guarded

    async def initialize(self):

        if self.ENABLE_TOOLS is False:
            self._xlog.warning("ChatbotSessionManager: Tooling is disabled.")
            return

        self._xlog.debug("ChatbotSessionManager: Initializing instantiable tooling.")

        # The tools that read or change the device (volumes, battery, temperature...) share ONE DeviceMonitor.
        # Main passes its own. Any other entry point gets one here, so the tools never create their own.
        if not self._xparams.key_exists("device_monitor") or self._xparams.get("device_monitor") is None:
            self._xlog.warning("ChatbotSessionManager: no DeviceMonitor received, creating one without shared memory.")
            self._xparams.set("device_monitor", DeviceMonitor(config=self._xconfig, params=self._xparams))
        # The clients defined in self.clients and self.mcp_clients are instances to the classes that provide the tools
        #
        # They are used to:
        # 1) define the functions available to the LLM as tools
        # 2) map the function names to their related callbacks after the LLM calls them and get back to us.
        #
        # Therefore, ALL TOOLS MUST BE DEFINED HERE AS INSTANCES (no static method calling anymore in the tools list) 
        #
        # Also, the xparams contain the `status_schortcuts` so they can add status lines.
        self.clients = {
            "google_maps": GoogleMaps(config=self._xconfig, params=self._xparams),
            "google_search": GoogleSearch(config=self._xconfig, params=self._xparams),
            "google_code": GoogleCode(config=self._xconfig, params=self._xparams),
            "world_wikipedia": WorldWikipedia(config=self._xconfig, params=self._xparams),
            "world_position": WorldPosition(config=self._xconfig, params=self._xparams),
            "world_weather": WorldWeather(config=self._xconfig, params=self._xparams),
            "system_time": SystemTime(config=self._xconfig, params=self._xparams),
            "system_date": SystemDate(config=self._xconfig, params=self._xparams),
            "system_language": SystemLanguage(config=self._xconfig, params=self._xparams),
            "json_metrics": SystemJsonMetrics(config=self._xconfig, params=self._xparams),
            "power_management": SystemPowerManagement(config=self._xconfig, params=self._xparams),
            "volume": SystemVolume(config=self._xconfig, params=self._xparams),
            "reminders": StatefulReminders(config=self._xconfig, params=self._xparams),
            "lists": StatefulLists(config=self._xconfig, params=self._xparams),
            "memory": StatefulMemory(config=self._xconfig, params=self._xparams),
            "mail": ServiceMail(config=self._xconfig, params=self._xparams),
            "print": ServicePrint(config=self._xconfig, params=self._xparams),
            "system_network": SystemNetwork(config=self._xconfig, params=self._xparams),
            "system_conversation_flow": SystemConversationFlow(config=self._xconfig, params=self._xparams),
            "world_wget": WorldWget(config=self._xconfig, params=self._xparams),
            "world_github": WorldGithub(config=self._xconfig, params=self._xparams),
        }
        
        self._xlog.debug("ChatbotSessionManager: Registering MCP clients.")
        if self.ENABLE_TRIVAGO_MCP:
            trivago_mcp_accommodation_search = TrivagoMCPAccommodationSearch(config=self._xconfig, params=self._xparams)
            self.mcp_clients["trivago"] = trivago_mcp_accommodation_search.get_client()
    
    def get_clients(self) -> dict[str, Command]:
        return self.clients

    def get_tools_by_name(self) -> dict[str, callable]:
        """ Every tool of the commands, by name. A device that runs tools for Main's chatbot looks them up here. """
        tools = {}
        for client in self.clients.values():
            if isinstance(client, Command):
                for tool in client.get_tool_definition():
                    tools[tool.__name__] = tool
        return tools
    
    async def initialize_tooling(self):

        if self.ENABLE_TOOLS is False:
            self._xlog.warning("ChatbotSessionManager: Tooling is disabled.")
            self.tools = []
            return

        self._xlog.debug("ChatbotSessionManager: Setting up tools.")
        self.tools = []
        logging_tools_summary = []
        blocked_names = self._blocked_remote_tool_names()
        device_names = self._device_tool_names()
        for client_name, client in self.clients.items():
            if isinstance(client, Command):
                tools_from_client = [
                    self._place_tool(tool, blocked_names, device_names)
                    for tool in client.get_tool_definition()]
                logging_tools_summary.append((client_name, len(tools_from_client)))
                self.tools.extend(tools_from_client)
        self.log_summary("Tools Initialization", logging_tools_summary)
        if self.ENABLE_TRIVAGO_MCP:
            self.tools.append(
                # To embed a MCP tool, we need to pass the session. As simple as that.
                # But then we can't really change the output, it can be too big and too boring.
                self.mcp_clients["trivago"].session
            )

    async def __aenter__(self):
        await self.start_session()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.stop_session()
    
    async def start_session(self):
        try:
            self._xlog.debug("ChatbotSessionManager: Initializing.")
            await self.initialize()

            self._xlog.debug("ChatbotSessionManager: Connecting to all MCP servers.")
            if self.ENABLE_TRIVAGO_MCP:
                self.session_handlers["trivago"] = await self.mcp_clients["trivago"]._connect()

            self._xlog.debug("ChatbotSessionManager: Initializing all tooling.")
            await self.initialize_tooling()
        except Exception as e:
            self._xlog.error(f"🛑 ChatbotSessionManager: Error during initialization: {e}")
    
    async def stop_session(self):
        self._xlog.debug("ChatbotSessionManager: Disconnecting from all MCP servers.")
        if self.ENABLE_TOOLS and self.ENABLE_TRIVAGO_MCP:
            self.session_handlers["trivago"] = await self.mcp_clients["trivago"]._disconnect()

        self._xlog.debug("ChatbotSessionManager: Clearing all session handlers.")
        for key in list(self.session_handlers.keys()):
            del self.session_handlers[key]
        
        self._xlog.debug("ChatbotSessionManager: Closing ChatbotSessionManager itself.")
        await self.close()
        
        self._xlog.debug("ChatbotSessionManager: Closed.")
    
    def get_client_callbacks_by_function_name(self) -> dict[str, callable]:
        clients_by_function_name = {}
        clients_stacks = [self.clients, self.mcp_clients]
        # Iterate over all clients and map function names to clients
        for clients in clients_stacks:
            for name, client in dict(clients).items():
                # Only grab the ones that have the Command as base class
                if isinstance(client, Command):
                    # They are already instantiated clients
                    for function_name in client.get_function_names():
                        # Get the related callable for the given function name
                        clients_by_function_name[function_name] = client.get_callback_by_given_function_name(function_name)
        return clients_by_function_name

    def get_tool_roles_by_function_name(self) -> dict[str, str]:
        """
        The role of the tools that are not primary (see `ToolRole`), by function name, as their commands declare it.
        It decides which tool call takes the screen when an answer uses several.
        """
        roles = {}
        for clients in [self.clients, self.mcp_clients]:
            for name, client in dict(clients).items():
                if isinstance(client, Command):
                    for function_name, role in client.get_tool_roles().items():
                        roles[function_name] = role
        return roles

    def close(self):
        self._xlog.debug("ChatbotSessionManager: Closing clients.")
        for client_name, client in self.clients.items():
            if hasattr(client, "close") and callable(getattr(client, "close")):
                self._xlog.debug(f"ChatbotSessionManager: Closing client [{client_name}].")
                try:
                    client.close()
                except Exception as e:
                    self._xlog.error(f"🛑 ChatbotSessionManager: Error closing client [{client_name}]: {e}")