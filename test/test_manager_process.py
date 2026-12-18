import multiprocessing
import os
import signal
import subprocess
import sys
import unittest
from multiprocessing import forkserver
from multiprocessing.managers import SyncManager

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _answer(queue, out):
    """ Runs in a child of the forkserver: uses the queues that live in the Manager. """
    out.put(queue.get(timeout=5) + 1)


class ManagerProcessTest(unittest.TestCase):
    """
    The Manager that hosts the queues is started through the forkserver, not as a fork of Main: a fork of Main is a copy of all
    its memory, that ends up fully dirtied (reference counts) on a ~400 MB device. See XprocessPool.
    """

    def test_the_initializer_module_imports_nothing_heavy(self):
        # The Manager process imports the initializer by its module path: it can not drag anything else with it.
        code = ("import sys; before = set(sys.modules); import pitxu.lib.core.process_signals; "
                "print(sorted(m for m in set(sys.modules) - before if not m.startswith('pitxu')))")
        result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60)
        if result.returncode != 0 and "ModuleNotFoundError" in result.stderr:
            self.skipTest("pitxu can not be imported here")
        self.assertEqual(0, result.returncode, result.stderr)
        loaded = eval(result.stdout.strip().splitlines()[-1])
        # `signal` itself (and the `enum` it imports) is all there is.
        self.assertEqual([], [m for m in loaded if m not in ("signal", "enum")])

    def test_a_manager_through_the_forkserver_hosts_queues_for_its_children(self):
        from pitxu.lib.core.process_signals import ignore_sigterm
        multiprocessing.set_start_method("forkserver", force=True)
        forkserver.ensure_running()
        manager = SyncManager(ctx=multiprocessing.get_context("forkserver"))
        manager.start(initializer=ignore_sigterm)
        self.addCleanup(manager.shutdown)

        # It is not a child of this process (a fork of it): its parent is the forkserver.
        self.assertNotEqual(os.getpid(), self._parent_of(manager._process.pid))

        queue, out = manager.JoinableQueue(), manager.JoinableQueue()
        queue.put(41)
        child = multiprocessing.get_context("forkserver").Process(target=_answer, args=(queue, out))
        child.start()
        child.join(10)
        self.assertEqual(42, out.get(timeout=5))

        # And it survives the SIGTERM that systemd sends to every process of the service.
        os.kill(manager._process.pid, signal.SIGTERM)
        queue.put(1)
        self.assertEqual(1, queue.get(timeout=5))

    @staticmethod
    def _parent_of(pid: int) -> int:
        # `ps` exists in Linux and in macOS (there is no /proc there).
        return int(subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True).stdout.strip())


if __name__ == "__main__":
    unittest.main()
