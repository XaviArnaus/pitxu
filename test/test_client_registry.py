"""The clients that may use Main from outside and their tokens (docs/client_turns.md, "Security")."""
import os
import stat
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

import yaml

from pitxu.lib.core.client_registry import ClientRegistry, ClientRegistryError


class Clock:
    def __init__(self): self.now = 1000.0
    def __call__(self): return self.now
    def advance(self, seconds): self.now += seconds


class Now:
    def __init__(self): self.value = datetime(2026, 11, 30, 10, 0, 0)
    def __call__(self): return self.value
    def advance(self, **kwargs): self.value += timedelta(**kwargs)


class RegistryCase(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.path = os.path.join(self.folder, "storage", "clients.yaml")
        self.clock, self.now = Clock(), Now()
        self.registry = ClientRegistry(self.path, clock=self.clock, now=self.now)

    def file(self) -> dict:
        with open(self.path) as handle:
            return yaml.safe_load(handle)


class GenerateTests(RegistryCase):

    def test_a_token_is_long_random_and_marked(self):
        token = self.registry.generate_token("pitxu-zero-1")
        self.assertTrue(token.startswith("pxt_"))
        self.assertGreaterEqual(len(token), 40)
        self.assertNotEqual(token, self.registry.generate_token("pitxu-zero-2"))

    def test_the_token_is_not_in_the_file_only_its_hash(self):
        token = self.registry.generate_token("pitxu-zero-1")
        with open(self.path) as handle:
            text = handle.read()
        self.assertNotIn(token, text)
        self.assertIn(ClientRegistry.hash_token(token), text)

    def test_the_file_is_private_and_made_with_its_folder(self):
        self.registry.generate_token("pitxu-zero-1")
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

    def test_what_is_registered_is_the_client_and_when(self):
        self.registry.generate_token("pitxu-zero-1")
        self.assertEqual(self.file()["clients"]["pitxu-zero-1"]["created_at"], "2026-11-30T10:00:00")
        self.assertIsNone(self.file()["clients"]["pitxu-zero-1"]["last_used_at"])

    def test_only_sensible_ids_are_accepted(self):
        for bad in ("", "a", "Pitxu", "pitxu zero", "../x", "pitxu-", "-pitxu", "x" * 70, None, 5):
            with self.assertRaises(ClientRegistryError, msg=str(bad)):
                self.registry.generate_token(bad)
        for good in ("zero", "pitxu-zero-1", "kitchen_2"):
            self.registry.generate_token(good)

    def test_generating_for_an_existing_client_rotates_its_token(self):
        old = self.registry.generate_token("pitxu-zero-1")
        self.now.advance(days=1)
        new = self.registry.generate_token("pitxu-zero-1")
        self.assertIsNone(self.registry.verify(old))
        self.assertEqual(self.registry.verify(new), "pitxu-zero-1")
        self.assertEqual(len(self.registry.list_clients()), 1)
        self.assertEqual(self.file()["clients"]["pitxu-zero-1"]["rotated_from_created_at"], "2026-11-30T10:00:00")


class VerifyTests(RegistryCase):

    def test_the_token_gives_its_client(self):
        one = self.registry.generate_token("zero-one")
        two = self.registry.generate_token("zero-two")
        self.assertEqual(self.registry.verify(one), "zero-one")
        self.assertEqual(self.registry.verify(two), "zero-two")

    def test_wrong_empty_or_missing_tokens_get_nobody(self):
        self.registry.generate_token("zero-one")
        for token in ("pxt_nope", "", None, "zero-one"):
            self.assertIsNone(self.registry.verify(token), str(token))

    def test_without_clients_nobody_gets_in(self):
        self.assertTrue(self.registry.is_empty())
        self.assertIsNone(self.registry.verify("pxt_anything"))

    def test_a_revoked_client_stops_working(self):
        token = self.registry.generate_token("zero-one")
        self.assertTrue(self.registry.revoke("zero-one"))
        self.assertIsNone(self.registry.verify(token))
        self.assertFalse(self.registry.revoke("zero-one"))

    def test_the_header_is_read_as_bearer(self):
        read = ClientRegistry.token_from_header
        self.assertEqual(read("Bearer pxt_abc"), "pxt_abc")
        self.assertEqual(read("bearer   pxt_abc "), "pxt_abc")
        for bad in (None, "", "pxt_abc", "Basic pxt_abc", "Bearer", "Bearer  "):
            self.assertIsNone(read(bad), str(bad))


class SharedFileTests(RegistryCase):

    def test_another_process_adding_a_client_is_seen_without_restart(self):
        server = ClientRegistry(self.path)
        self.assertIsNone(server.verify("pxt_x"))
        token = ClientRegistry(self.path).generate_token("zero-one")   # the command line tool
        self.assertEqual(server.verify(token), "zero-one")

    def test_another_process_revoking_a_client_is_seen_without_restart(self):
        token = ClientRegistry(self.path).generate_token("zero-one")
        server = ClientRegistry(self.path)
        self.assertEqual(server.verify(token), "zero-one")
        ClientRegistry(self.path).revoke("zero-one")
        self.assertIsNone(server.verify(token))

    def test_a_file_that_cannot_be_read_lets_nobody_in_and_says_why(self):
        token = self.registry.generate_token("zero-one")
        with open(self.path, "w") as handle:
            handle.write("clients: [this is: not valid")
        self.assertIsNone(self.registry.verify(token))
        self.assertIn("cannot be read", self.registry.last_error)
        # And the command line tool does not hide it.
        with self.assertRaises(ClientRegistryError):
            self.registry.list_clients()

    def test_a_deleted_file_is_no_clients(self):
        token = self.registry.generate_token("zero-one")
        os.remove(self.path)
        self.assertIsNone(self.registry.verify(token))
        self.assertEqual(self.registry.list_clients(), [])

    def test_the_file_is_never_half_written(self):
        self.registry.generate_token("zero-one")
        leftovers = [name for name in os.listdir(os.path.dirname(self.path)) if name.startswith(".clients_")]
        self.assertEqual(leftovers, [])


class LastUseTests(RegistryCase):

    def test_the_list_tells_the_last_use_and_nothing_secret(self):
        token = self.registry.generate_token("zero-one")
        self.now.advance(minutes=5)
        self.registry.verify(token)
        listed = self.registry.list_clients()
        self.assertEqual(listed, [{"client_id": "zero-one", "created_at": "2026-11-30T10:00:00",
                                   "last_used_at": "2026-11-30T10:05:00"}])

    def test_it_is_written_at_most_once_a_minute_not_in_every_request(self):
        token = self.registry.generate_token("zero-one")
        self.clock.advance(61)
        self.now.advance(seconds=10)
        self.registry.verify(token)
        self.assertEqual(self.file()["clients"]["zero-one"]["last_used_at"], "2026-11-30T10:00:10")
        written = os.stat(self.path).st_ino
        for _ in range(5):
            self.clock.advance(5)
            self.now.advance(seconds=5)
            self.registry.verify(token)
        self.assertEqual(os.stat(self.path).st_ino, written)
        # Not written yet, but the list tells the last one.
        self.assertEqual(self.file()["clients"]["zero-one"]["last_used_at"], "2026-11-30T10:00:10")
        self.assertEqual(self.registry.list_clients()[0]["last_used_at"], "2026-11-30T10:00:35")
        self.clock.advance(60)
        self.registry.verify(token)
        self.assertEqual(self.file()["clients"]["zero-one"]["last_used_at"], "2026-11-30T10:00:35")

    def test_a_check_that_does_not_record_leaves_no_trace(self):
        token = self.registry.generate_token("zero-one")
        self.registry.verify(token, record_use=False)
        self.assertIsNone(self.registry.list_clients()[0]["last_used_at"])


if __name__ == "__main__":
    unittest.main()
