from pyxavi import Config, Dictionary, TerminalColor, full_stack

from pitxu.lib.abstract.pyxavi import PyXavi


import time, os

class Util(PyXavi):

    VERBOSE_DEBUG: bool = False

    def __init__(self, config: Config = None, params: Dictionary = None):
        super(Util, self).init_pyxavi(config=config, params=params)
    
    # -------- The utils themselves --------

    # -------- The clients that may use Main from outside (see docs/client_turns.md) --------

    def _client_registry(self):
        from pitxu.lib.core.client_registry import ClientRegistry
        return ClientRegistry(self._xconfig.get("server.clients_file", "storage/clients.yaml"))

    def util_generate_token(self, args: list = None):
        """
        Creates the token of a client, registers it and shows it. It is shown only now: Main keeps just its hash.
        For a client that exists, it is a new token, and the previous one stops working.

        Usage: bin/pitxu generate_token <client_id>
        """
        from pitxu.lib.core.client_registry import ClientRegistryError
        if not args or len(args) != 1:
            print("Usage: bin/pitxu generate_token <client_id>      (like pitxu-zero-1)")
            return
        client_id = args[0]
        try:
            registry = self._client_registry()
            existed = any(client["client_id"] == client_id for client in registry.list_clients())
            token = registry.generate_token(client_id)
        except ClientRegistryError as e:
            print(TerminalColor.RED_BRIGHT + str(e) + TerminalColor.END)
            return
        print("")
        print(f"{'Token replaced' if existed else 'Client registered'}: {client_id}" +
              (" (the previous token does not work anymore)" if existed else ""))
        print("Copy these two lines into the .env of the Client. The token is not shown again:\n")
        print(f"PITXU_CLIENT_ID={client_id}")
        print(f"PITXU_SERVER_TOKEN={token}")
        print("")

    def util_clients(self):
        """ Lists the clients that may use Main, and when they were last used. """
        from pitxu.lib.core.client_registry import ClientRegistryError
        try:
            clients = self._client_registry().list_clients()
        except ClientRegistryError as e:
            print(TerminalColor.RED_BRIGHT + str(e) + TerminalColor.END)
            return
        if not clients:
            print("No clients registered. Create one with: bin/pitxu generate_token <client_id>")
            return
        width = max(len(client["client_id"]) for client in clients)
        print(f"{'CLIENT'.ljust(width)}  {'CREATED'.ljust(19)}  LAST USED")
        for client in clients:
            print(f"{client['client_id'].ljust(width)}  {(client['created_at'] or '-').ljust(19)}  {client['last_used_at'] or 'never'}")

    def util_revoke_token(self, args: list = None):
        """
        Removes a client: its token does not work anymore.

        Usage: bin/pitxu revoke_token <client_id>
        """
        from pitxu.lib.core.client_registry import ClientRegistryError
        if not args or len(args) != 1:
            print("Usage: bin/pitxu revoke_token <client_id>")
            return
        try:
            revoked = self._client_registry().revoke(args[0])
        except ClientRegistryError as e:
            print(TerminalColor.RED_BRIGHT + str(e) + TerminalColor.END)
            return
        print(f"Client revoked: {args[0]}" if revoked else f"There is no client called {args[0]}.")

    def util_clear_displays(self):
        """
        TODO: Replace this with main.clear_displays().
        """
        try:
            from pitxu.lib.legacy.eink.eink import EinkDisplay
            from pitxu.lib.legacy.matrix_led import Max7219
            from pitxu.lib.legacy.lcd.st7789 import ST7789
            from pitxu.lib.dsi_lcd.device_wrapper import DeviceWrapper as DsiLcd

            # Delegate the run to Main
            try:
                self._xlog.debug("Clearing eInk display")
                EinkDisplay(config=self._xconfig, params=self._xparams).clear()
            except Exception as e:
                self._xlog.warning(f"Could not clear eInk display: {str(e)}")
            try:
                self._xlog.debug("Clearing LED Matrix display")
                Max7219(config=self._xconfig, params=self._xparams).clear()
            except Exception as e:
                self._xlog.warning(f"Could not clear LED Matrix display: {str(e)}")
            try:
                self._xlog.debug("Clearing LCD display")
                ST7789(config=self._xconfig, params=self._xparams).clear()
            except Exception as e:
                self._xlog.warning(f"Could not clear LCD display: {str(e)}")
            self._xlog.info("End of work.")

            try:
                self._xlog.debug("Clearing DSI LCD display")
                DsiLcd(config=self._xconfig, params=self._xparams).clear()
            except Exception as e:
                self._xlog.warning(f"Could not clear DSI LCD display: {str(e)}")
            self._xlog.info("End of work.")

        except RuntimeError as e:
            print(TerminalColor.RED_BRIGHT + str(e) + TerminalColor.END)
        except Exception:
            print(full_stack())

    def util_query_sound_devices(self):
        try:
            import sounddevice

            # Delegate the run to Main
            self._xlog.debug("Querying SoundDevice")
            print()
            print(sounddevice.query_devices())
            print()
            self._xlog.info("End of work.")

        except RuntimeError as e:
            print(TerminalColor.RED_BRIGHT + str(e) + TerminalColor.END)
        except Exception:
            print(full_stack()) 

    def util_battery_status(self):
        try:

            from pitxu.lib.utils.device_monitor import DeviceMonitor
            # A read-only utility: it must not touch the microphone volume.
            self._xparams.set("set_initial_mic_volume", False)
            monitor = DeviceMonitor(config=self._xconfig, params=self._xparams)
            reading = monitor.get_battery_voltage_and_capacity()
            cable = monitor.is_power_cable_connected()
            if reading is None:
                self._xlog.error("Could not read the UPS battery gauge")
            else:
                self._xlog.info(f"Battery voltage: {reading[0]:.2f} V")
                self._xlog.info(f"Battery capacity: {reading[1]:.2f} %")
            cable_text = "unknown" if cable is None else ("OK" if cable else "FAIL")
            self._xlog.info(f"Power Loss/Adapter Failure State: {cable_text}")
            self._xlog.info("End of work.")
            monitor.close()

        except RuntimeError as e:
            print(TerminalColor.RED_BRIGHT + str(e) + TerminalColor.END)
        except Exception:
            print(full_stack())
    
    def util_migrate_db(self):
        # Not through Memory: it refuses to write in the long term memory, and the migrations do.
        from pitxu.lib.database.db_sqlite import DbSqlite
        database = DbSqlite(config=self._xconfig, params=self._xparams)
        try:
            database.migrate_db()
        finally:
            database.close()
    
    def util_consolidate_memory(self):
        """
        Runs the memory consolidation now, in this process, instead of waiting for the night.
        With `memory.consolidation.dry_run: True` in the config it only logs what it would do.
        Do not run it while the application does its own: a lock in the database avoids the two at once.
        """
        from pitxu.lib.utils.memory_consolidator import MemoryConsolidator
        consolidator = MemoryConsolidator(config=self._xconfig, params=self._xparams)
        try:
            stats = consolidator.run(reason="manual util")
            print(stats if stats is not None else "The consolidation did not run. Check the log.")
        finally:
            consolidator.close()

    def util_translate_lists(self):
        """
        Translates the lists into the supported languages now, in this process, instead of waiting for the night.
        Do not run it while the application does its own: both only add translations that are missing, so it is safe,
        but the LLM would be asked twice.
        """
        from pitxu.lib.utils.list_translator import ListTranslator
        translator = ListTranslator(config=self._xconfig, params=self._xparams)
        try:
            stats = translator.run(reason="manual util")
            print(stats if stats is not None else "The translation did not run. Check the log.")
        finally:
            translator.close()

    def util_check_config(self):
        """
        Compares every live config file with its `.dist` and tells what each one lacks or has extra.
        Read-only. Useful before copying config files to the Raspberry Pi.
        """
        from pitxu.lib.utils.config_checker import ConfigChecker
        from definitions import CONFIG_DIR

        report = ConfigChecker.compare(CONFIG_DIR)
        differences = 0
        for name, result in report.items():
            if result["live_file_missing"]:
                print(TerminalColor.RED_BRIGHT + f"{name}.yaml: there is no live file, only the .dist" + TerminalColor.END)
                differences += 1
                continue
            if not result["missing_in_live"] and not result["only_in_live"]:
                continue
            differences += 1
            print(f"\n{name}.yaml")
            for path in result["missing_in_live"]:
                print(TerminalColor.RED_BRIGHT + f"  missing in the live file (the code default is used): {path}" + TerminalColor.END)
            for path in result["only_in_live"]:
                print(f"  only in the live file (not in the .dist): {path}")
        print()
        print("Every live config file matches its .dist." if differences == 0 else f"{differences} config file(s) differ from their .dist.")

    def util_import_old_memory(self):
        """
        This is a one-time utility to import the old memory from the file-based storage to the new SQLite-based storage.
        After running this, you can delete the old memory file and this utility function.
        """
        from pitxu.lib.utils.memory import Memory
        from pyxavi import Storage, dd

        # Initialize the new Memory (which uses SQLite)
        memory = Memory(config=self._xconfig, params=self._xparams)

        # Path to the old memory file
        old_memory_path = os.path.join(
            self._xconfig.get("storage.path", "storage/"),
            self._xconfig.get("memory.file.path", "memory.yaml"))

        if not os.path.exists(old_memory_path):
            self._xlog.error(f"Old memory file not found at {old_memory_path}. Cannot import.")
            return
        
        self._xlog.info(f"Importing old memory from {old_memory_path} to SQLite database.")

        try:
            old_memory_entries = dict(Storage(filename=old_memory_path).get("entries", {}))
            counter_succeeded = 0
            counter_failed = 0
            for key, entry in old_memory_entries.items():
                summary = entry.get("summary", "")
                content = entry.get("content", "")
                created_at = entry.get("created_at", None)
                if summary and content:
                    created_entry = memory.create_short_memory_entry(
                        summary=summary, 
                        content=content, 
                        created_at=created_at)
                    self._xlog.debug(f"Imported memory entry with ID {created_entry['id']} from old memory.")
                    counter_succeeded += 1
                else:
                    self._xlog.warning(f"Skipping invalid memory entry in old memory: {entry}")
                    counter_failed += 1
            self._xlog.info(f"Old memory import complete. Imported {counter_succeeded} entries, {counter_failed} failed.")
        except Exception as e:
            self._xlog.error(f"Unexpected error during old memory import: {str(e)}")
            self._xlog.debug(full_stack())
        finally:
            memory.close()