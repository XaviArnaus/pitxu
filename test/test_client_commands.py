"""The commands of bin/pitxu for the clients: generate_token, clients, revoke_token."""
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

from pitxu.lib.core.client_registry import ClientRegistry, ClientRegistryError

METHODS = ["util_generate_token", "util_clients", "util_revoke_token"]


class Colors:
    RED_BRIGHT, END = "", ""


def util(path):
    holder = methods_of("pitxu/util.py", METHODS, {"TerminalColor": Colors})()
    holder._client_registry = lambda: ClientRegistry(path)
    return holder


def output(function, *args, **kwargs) -> str:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        function(*args, **kwargs)
    return buffer.getvalue()


class CommandTests(unittest.TestCase):

    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "clients.yaml")
        self.util = util(self.path)

    def test_generating_shows_the_two_lines_for_the_env_and_the_token_works(self):
        text = output(self.util.util_generate_token, args=["pitxu-zero-1"])
        lines = [line for line in text.splitlines() if line.startswith("PITXU_")]
        self.assertEqual(lines[0], "PITXU_CLIENT_ID=pitxu-zero-1")
        token = lines[1].removeprefix("PITXU_SERVER_TOKEN=")
        self.assertEqual(ClientRegistry(self.path).verify(token), "pitxu-zero-1")
        self.assertIn("Client registered", text)
        self.assertIn("not shown again", text)

    def test_generating_again_says_that_the_previous_token_is_gone(self):
        first = output(self.util.util_generate_token, args=["pitxu-zero-1"])
        second = output(self.util.util_generate_token, args=["pitxu-zero-1"])
        self.assertIn("Token replaced", second)
        old = [l for l in first.splitlines() if l.startswith("PITXU_SERVER_TOKEN=")][0].split("=", 1)[1]
        self.assertIsNone(ClientRegistry(self.path).verify(old))

    def test_a_bad_id_or_no_id_tells_how_to_use_it_and_creates_nothing(self):
        self.assertIn("Usage", output(self.util.util_generate_token))
        self.assertIn("Usage", output(self.util.util_generate_token, args=["a", "b"]))
        self.assertIn("not a valid client id", output(self.util.util_generate_token, args=["Bad Name"]))
        self.assertFalse(os.path.exists(self.path))

    def test_the_list_has_no_secrets_and_tells_never_used(self):
        self.assertIn("No clients registered", output(self.util.util_clients))
        text = output(self.util.util_generate_token, args=["pitxu-zero-1"])
        token = [l for l in text.splitlines() if l.startswith("PITXU_SERVER_TOKEN=")][0].split("=", 1)[1]
        listing = output(self.util.util_clients)
        self.assertIn("pitxu-zero-1", listing)
        self.assertIn("never", listing)
        self.assertNotIn(token, listing)

    def test_revoking(self):
        output(self.util.util_generate_token, args=["pitxu-zero-1"])
        self.assertIn("Client revoked", output(self.util.util_revoke_token, args=["pitxu-zero-1"]))
        self.assertIn("There is no client", output(self.util.util_revoke_token, args=["pitxu-zero-1"]))
        self.assertIn("Usage", output(self.util.util_revoke_token))

    def test_a_broken_file_is_told_not_hidden(self):
        with open(self.path, "w") as handle:
            handle.write("clients: [broken")
        self.assertIn("cannot be read", output(self.util.util_clients))
        self.assertIn("cannot be read", output(self.util.util_generate_token, args=["pitxu-zero-1"]))


class ScriptTests(unittest.TestCase):

    def test_the_bin_script_is_valid_shell_and_knows_the_commands(self):
        script = os.path.join(REPO, "bin", "pitxu")
        self.assertEqual(subprocess.run(["bash", "-n", script]).returncode, 0)
        source = read_file(script)
        for command in ('"generate_token")', '"clients")', '"revoke_token")'):
            self.assertIn(command, source)
        self.assertIn('util -u generate_token -a "${@:2}"', source)

    def test_the_runner_passes_the_arguments_to_the_util_only_when_they_exist(self):
        source = read_file(os.path.join(REPO, "runner.py"))
        self.assertIn("'--args'", source)
        self.assertIn('arguments["args"] = args.args', source)
        self.assertIn("if args.args:", source)


if __name__ == "__main__":
    unittest.main()
