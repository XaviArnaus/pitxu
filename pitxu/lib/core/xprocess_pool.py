from multiprocessing import set_start_method, get_context, JoinableQueue, forkserver
import signal
from multiprocessing.managers import SyncManager
from queue import Empty
import time

from pyxavi import Config, Dictionary

from pitxu.lib.abstract.pyxavi import PyXavi
from pitxu.lib.abstract.xprocess import Xprocess
from pitxu.lib.abstract.xprocess_display_background import XprocessDisplayBackground
from pitxu.lib.abstract.xprocess_display_animations import XprocessDisplayAnimations
from pitxu.lib.abstract.xprocess_display_foreground import XprocessDisplayForeground
from pitxu.lib.core.shared_memory_manager import SharedMemoryManager
from pitxu.lib.core.doorbell_waiter import DoorbellWaiter
from pitxu.lib.core.process_signals import ignore_sigterm
from pitxu.lib.objects import XprocAction
from definitions import SHARED_EINK_BUSY, SHARED_MATRIX_BUSY, SHARED_SPEAKER_BUSY, SHARED_LCD_BUSY, SHARED_DSI_LCD_BUSY, SHARED_SUPPORT_BUSY, SHARED_STT_BUSY, \
                        QUEUE_EINK, QUEUE_MATRIX, QUEUE_SPEAKER, QUEUE_LCD, QUEUE_DSI_LCD, QUEUE_SUPPORT, QUEUE_TRANSCRIBER


class XprocessPool(PyXavi):

    _manager = None
    _process: dict[str, Xprocess]
    _queue: dict[str, JoinableQueue]
    _shared_memory: SharedMemoryManager = None

    # TODO: consider generating this map automatically together with shared_memory_manager, painter_busy_flags, etc.
    _shared_flags: dict[str, int] = {
        "eink_busy": SHARED_EINK_BUSY,
        "matrix_busy": SHARED_MATRIX_BUSY,
        "speaker_busy": SHARED_SPEAKER_BUSY,
        "lcd_busy": SHARED_LCD_BUSY,
        "dsi_lcd_busy": SHARED_DSI_LCD_BUSY,
        "support_busy": SHARED_SUPPORT_BUSY,
        "stt_busy": SHARED_STT_BUSY,
    }
    _shared_flags_per_queue: dict[str, str] = {
        QUEUE_EINK: SHARED_EINK_BUSY,
        QUEUE_MATRIX: SHARED_MATRIX_BUSY,
        QUEUE_SPEAKER: SHARED_SPEAKER_BUSY,
        QUEUE_LCD: SHARED_LCD_BUSY,
        QUEUE_DSI_LCD: SHARED_DSI_LCD_BUSY,
        QUEUE_SUPPORT: SHARED_SUPPORT_BUSY,
        QUEUE_TRANSCRIBER: SHARED_STT_BUSY,
    }

    WAITING_FOR_QUEUES_TIMEOUT_SECONDS: int = 5
    # Without the doorbell, the pause between two checks of a queue size (each one is a round trip to the Manager).
    QUEUES_POLLING_SECONDS: float = 0.5

    def __init__(self, config: Config, params: Dictionary):

        # Initialize the PyXavi parent
        super(XprocessPool, self).init_pyxavi(config=config, params=params)

        self._xlog.info("Initialising Process Pool")

        # Initialize the process and queue dictionaries
        self._process = {}
        self._queue = {}

        # Initialize shared memory
        # self._shared_memory = SharedMemoryManager(config=config, params=params)
        # self._shared_memory.initialize_new_shared_memory_flags()
        # self._shared_memory.initialize_new_shared_memory_values()
        if params.key_exists("shared_memory_manager"):
            self._shared_memory = params.get("shared_memory_manager")
        else:
            raise RuntimeError("XprocessPool requires a shared_memory_manager to be passed in the params.")

        # The `forkserver` method is the only one that allows to initialze the SoundDevice in the child thread
        # without issues. The `spawn` method fails when initializing the OutputStream, and `fork` is not
        # available in Mac.
        set_start_method('forkserver', force=True)  # For Mac M1/M2 compatibility. Works in RPi5

        # The forkserver is the process that spawns all the children, and the SIGTERM that systemd sends to the whole
        #   service reaches it too. If it dies, Main sees every child as dead (their sentinel breaks), so it does not
        #   tell them to finish and they only leave when the queues vanish.
        # An ignored signal is inherited through the exec, so we start the forkserver now with SIGTERM ignored,
        #   and then give Main's own handling back.
        try:
            previous_sigterm_handler = signal.signal(signal.SIGTERM, signal.SIG_IGN)
            try:
                forkserver.ensure_running()
            finally:
                if previous_sigterm_handler is not None:
                    signal.signal(signal.SIGTERM, previous_sigterm_handler)
        except ValueError as e:  # not in the main thread: signals can not be set
            self._xlog.warning(f"Could not protect the forkserver from SIGTERM: {e}")

        # Initialise the manager that will create the queues.
        # It goes through the same `forkserver` as the children, and AFTER it is running: a plain fork of Main would copy
        #   all its memory (the imports, the config...), and that copy ends up dirtied page by page (Python writes the
        #   reference counts), costing as much as Main itself. The forkserver is a small process.
        self._manager = SyncManager(ctx=get_context('forkserver'))
        self._manager.start(initializer=ignore_sigterm)

    def close(self):
        self._xlog.debug("Closing XprocessPool")

        self._log_debug("Close the Manager that creates the queues")
        self._manager.shutdown()

        # Main's waits listen to the doorbell until here, removing its socket file.
        DoorbellWaiter.close()

        self._xlog.info("XprocessPool closed")

    def add(self, name: str, process: Xprocess):
        self._xlog.debug("Adding process [" + name + "] to the pool")
        if name in self._process:
            self._xlog.warning("process [" + name + "] already exists in the pool. Overwriting.")
        self._process[name] = process
        self._queue[name] = process.get_queue()

    def add_and_start(self, name: str, process: Xprocess, params: Dictionary = None):
        self.add(name, process)
        self.start(name)

        if params is not None and params.get("initialize_from_main", True) is True:
            self.initialize_from_main(name)
    
    def new(self, name: str, target, params: Dictionary = None) -> dict | None:
        self._xlog.debug("Creating and adding process [" + name + "] to the pool")
        if name in self._process:
            self._xlog.warning("process [" + name + "] already exists in the pool. Overwriting.")
        
        if params is None:
            params = Dictionary()
        
        output_queue = None
        sentinel_output_queue = None
        if params.key_exists("use_output_queue") and params.get("use_output_queue") is True:
            output_queue = self._manager.JoinableQueue()
            sentinel_output_queue = object()  # A unique value to signal the end of the output queue stream
        
        # Apparently we have a bug in pyxavi.dictionary.merge(), that does not allow to pass the JoinedableQueue through the params.
        # We do it oldschool, but we needto take a look at it!!
        for key, value in self._xparams.get_all().items():
            if not params.key_exists(key):
                params.set(key, value)
        
        queue = self._manager.JoinableQueue()
        self._queue[name] = queue
        self._process[name] = target(
            config=self._xconfig, 
            # params=self._xparams.merge(origin=params),
            params=params,
            queue=queue,
            output_queue=output_queue,
            sentinel_output_queue=sentinel_output_queue,
            busy_flag=self._shared_flags_per_queue.get(name, None)
        )
        self._process[name].name = self._process[name].get_process_name()  # set the process name for better logging

        if output_queue is not None:
            return {
                "output_queue": output_queue,
                "sentinel_output_queue": sentinel_output_queue
            }
        else:
            return None

    def new_and_start(self, name: str, target, params: Dictionary = None) -> dict | None:
        output_queue_params = self.new(name, target, params=params)
        self.start(name)

        if params is not None and params.get("initialize_from_main", True) is True:
            self.initialize_from_main(name)
        
        return output_queue_params
    
    def start(self, name: str):
        if name in self._process:
            self._xlog.debug("Starting process [" + name + "] from the pool")
            self._process[name].start()
            self.send(name, XprocAction.INITIALIZE)
        else:
            self._xlog.error("process [" + name + "] does not exist in the pool.")
    
    def initialize_from_main(self, name: str):
        if name in self._process:
            self._xlog.debug("Performing the initialize_from_main_process() for process [" + name + "] from the main Process")
            self._process[name].initialize_from_main_process()
        else:
            self._xlog.error("process [" + name + "] does not exist in the pool.")

    def get_process(self, name: str) -> Xprocess | XprocessDisplayBackground | XprocessDisplayAnimations | XprocessDisplayForeground | None:
        if name in self._process:
            return self._process[name]
        else:
            self._xlog.error("process [" + name + "] does not exist in the pool.")
            return None
    
    def get_queue(self, name: str):
        if name in self._queue:
            return self._queue[name]
        else:
            self._xlog.error("queue [" + name + "] does not exist in the pool.")
            return None
    
    def remove(self, name: str):
        if name in self._process:
            self._xlog.debug("Removing process and queue [" + name + "] from the pool")
            del self._process[name]
            del self._queue[name]
        else:
            self._xlog.error("process [" + name + "] does not exist in the pool.")
    
    def list_of_processes(self) -> list[str]:
        return list(self._process.keys())

    def get_process_pids(self) -> dict[str, int]:
        """
        The OS pid of every started process in the pool, by name.
        """
        return {name: process.pid for name, process in self._process.items() if process.pid is not None}
    
    def send(self, queue_name: str, action: XprocAction, param: str = None):
        if queue_name in self._queue:
            try:
                self._queue[queue_name].put((action, param))
            except BrokenPipeError as e:
                self._xlog.error("Queue [" + queue_name + "] is in BrokenPipe state " + str(e))
            except ConnectionResetError as e:
                self._xlog.error("Queue [" + queue_name + "] is in ConnectionReset state " + str(e))
        else:
            self._xlog.error("queue [" + queue_name + "] does not exist in the pool.")

    def broadcast(self, action: XprocAction, param: str = None, except_queue_names: list[str] = None):
        for queue_name in self._queue.keys():
            if except_queue_names is not None and queue_name in except_queue_names:
                self._xlog.debug(f"Skipping queue {queue_name} for broadcast since it's in the except list")
                continue
            self.send(queue_name, action, param)

    def get_memory_manager(self) -> SharedMemoryManager:
        return self._shared_memory
    
    def get_queue_manager(self) -> SyncManager:
        return self._manager
    
    def wait_for_all_queues_to_empty(self, except_queue_names: list[str] = None, wait_forever: bool = True):
        # Now wait until the displays finish being busy
        self._xlog.debug("Waiting for all queues to get empty")
        logging_queue_sizes = []
        queues_to_wait_for = []
        for name, queue in self._queue.items():
            if except_queue_names is not None and name in except_queue_names:
                self._xlog.debug(f"Skipping queue {name} for waiting since it's in the except list")
                continue
            try:
                logging_queue_sizes.append((name,str(queue.qsize()) + " elements"))
                queues_to_wait_for.append(queue)
            except BrokenPipeError:
                logging_queue_sizes.append((name, "BrokenPipeError"))
                self.reset_busy_flag_from_related_queue(name)
        if logging_queue_sizes:
            self.log_summary("Current queues sizes",logging_queue_sizes)
        start_time = time.monotonic()
        empty = DoorbellWaiter.wait_until(
            lambda: not any(queue.qsize() > 0 for queue in queues_to_wait_for),
            timeout=None if wait_forever else self.WAITING_FOR_QUEUES_TIMEOUT_SECONDS,
            polling_seconds=self.QUEUES_POLLING_SECONDS)
        waited = round(time.monotonic() - start_time, 3)
        if empty:
            self._xlog.debug(f"All queues are empty now. I've waited {waited}s.")
        else:
            self._xlog.error("Timeout reached while waiting for queues to empty.")
            self._xlog.debug(f"Forced break after timeout. I've waited {waited}s.")
    
    def wait_for_queue_to_empty(self, queue_name: str, wait_forever: bool = True):
        if self.get_queue(queue_name) is None:
            self._xlog.error("Queue " + queue_name + " does not exist. Cannot wait for it to empty. I'll continue.")
            return
        try:
            self._xlog.debug("Waiting for queue " + queue_name + " to empty. Has now: " + str(self.get_queue(queue_name).qsize()) + " elements.")
        except BrokenPipeError:
            self._xlog.error("Queue " + queue_name + " BrokenPipeError when checking size. Cannot wait for it to empty. I'll continue.")
            self.reset_busy_flag_from_related_queue(queue_name)
            return
        start_time = time.monotonic()
        empty = DoorbellWaiter.wait_until(
            lambda: self.get_queue(queue_name).qsize() == 0,
            timeout=None if wait_forever else self.WAITING_FOR_QUEUES_TIMEOUT_SECONDS,
            polling_seconds=self.QUEUES_POLLING_SECONDS)
        waited = round(time.monotonic() - start_time, 3)
        if empty:
            self._xlog.debug(f"The queue {queue_name} is empty now. I've waited {waited}s.")
        else:
            self._xlog.error(f"Timeout reached while waiting for queue {queue_name} to empty.")
            self._xlog.debug(f"Forced break after timeout. I've waited {waited}s.")
    
    def reset_busy_flag_from_related_queue(self, queue: str):
        if queue not in self._shared_flags_per_queue:
            self._xlog.error(f"Queue {queue} does not have a related shared flag. Cannot reset busy flag.")
            return
        flag_name = self._shared_flags_per_queue[queue]
        self._xlog.debug(f"Resetting busy flag {flag_name} related to queue {queue}")
        self._shared_memory.write_shared_memory_flag(flag_name, False)
    
    def get_busy_flag_from_related_queue(self, queue: str) -> int:
        if queue not in self._shared_flags_per_queue:
            self._xlog.error(f"Queue {queue} does not have a related shared flag. Cannot get busy flag.")
            return -1
        return self._shared_flags_per_queue[queue]
    
    def finish_processes_and_queues(self, except_queue_names: list[str] = None):
        # We can't join() child processes unless all queues get totally consumed.

        # 1. Send a "finish" to the children. Needs the queue.
        self._xlog.debug("Send 'finish' to children")
        self.broadcast(XprocAction.FINISH, except_queue_names=except_queue_names)
        # ...so they can close dependencies.
        self._xlog.debug("Waiting for all queues to empty before finishing")
        self.wait_for_all_queues_to_empty(except_queue_names=except_queue_names, wait_forever=False)
        self.get_memory_manager().wait_for_all_busy_process_to_idle(wait_forever=False)

        # 2. Clean and close the queues, apparently better from the one that put().
        self._xlog.debug("Empty and close queues")
        self.force_all_queues_to_empty()
        # At this point the queues should be closed.

        # 3. Joining the queues to the main thread.
        self._xlog.debug("Joining queues")
        self.join_all_queues()

        # 4. Terminate any leftover processes
        self._xlog.debug("Terminating leftover processes")
        self.terminate_all_processes()
        
        # Close the Shared Memory Manager
        # COMMENTED: The Shared memory needs to be closed independently from Main, nearly the last thing to do.
        #   We have other Sub Process to close, that also rely on Shared Memory, but do not depend in the XProcessPool.
        # self._xlog.debug("Closing Shared Memory Manager")
        # self._shared_memory.close()
    
    def terminate_all_processes(self):
        for name, process in self._process.items():
            cleaned_process_name = name.replace("_queue", "")
            self._xlog.debug("Subprocess [" + cleaned_process_name + "] still alive? " + ("Yes" if process.is_alive() else "No"))
            if process.is_alive():
                self._xlog.debug("Terminating and Joining Process [" + cleaned_process_name + "]")
                process.terminate()
                process.join(timeout=2)
                # The processes ignore SIGTERM (Main is the one that closes everything), so terminate() may not be enough.
                if process.is_alive():
                    self._xlog.debug("Process [" + cleaned_process_name + "] ignored the termination. Killing it.")
                    process.kill()
                    process.join(timeout=2)
            try:
                process.close()
            except ValueError:  # still running, nothing else that we can do
                self._xlog.warning("Process [" + cleaned_process_name + "] could not be closed, it is still running.")
    
    def join_all_queues(self):
        # Input queues
        for name, queue in self._queue.items():
            if queue is not None:
                try:
                    self._xlog.debug("Joining input queue [" + name + "]")
                    queue.join()
                except ValueError:  # in case of closed
                    pass
                except BrokenPipeError:  # in case of closed
                    pass
        # Output queues
        for name, process in self._process.items():
            if hasattr(process, "_output_queue") and process._output_queue is not None:
                try:
                    cleaned_process_name = name.replace("_queue", "")
                    self._xlog.debug("Joining output queue of process [" + cleaned_process_name + "]")
                    process._output_queue.join()
                except ValueError:  # in case of closed
                    pass
                except BrokenPipeError:  # in case of closed
                    pass
    
    def force_all_queues_to_empty(self):
        # Input queues
        for name, queue in self._queue.items():
            if queue is not None:
                self._xlog.debug(f"Forcing input queue [{name}] to empty")
                self.force_queue_to_empty(queue)
        # Output queues
        for name, process in self._process.items():
            if hasattr(process, "_output_queue") and process._output_queue is not None:
                cleaned_process_name = name.replace("_queue", "")
                self._xlog.debug(f"Forcing output queue of process [{cleaned_process_name}] to empty")
                self.force_queue_to_empty(process._output_queue)
    
    def force_queue_to_empty(self, queue: JoinableQueue):
        '''
        Queue cleanup, preferably in the process that is adding to the queue
        https://stackoverflow.com/a/69781217/1973860
        ---
        This method will attempt to empty the queue by removing all items and marking them as done.
        '''

        try:
            while True:
                queue.get_nowait()
        except Empty:
            pass    
        except ValueError:  # in case of closed
            pass
        except BrokenPipeError:  # in case of closed
            pass
        # queue.close()
        # theoretically a new item could be placed by the
        # other process by the time the interpreter is on this line,
        # therefore the part above should be run in the process that 
        # fills (put) the queue when it is in its failure state
        # (when the main process fails it should communicate to
        # raise an exception in the child process to run the cleanup
        # so main process' join will work)
        try: # could be one of the processes
            while True:
                queue.task_done()
        except ValueError:  # too many times called, do not care
        #  since all remaining will not be processed due to failure state
            pass
        except BrokenPipeError:  # in case of closed
            pass

