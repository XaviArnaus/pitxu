"""What Main announced and the Clients announce too: the store, and its two endpoints."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

from pitxu.lib.core.client_announcements import ClientAnnouncements
from pitxu.lib.core.client_registry import ClientRegistry
from pitxu.lib.microservice.turn_endpoints import TurnEndpoints

ANNOUNCEMENT = {"spoken": "Reminder: check the oven.", "screen": "check the oven", "title": "Reminder", "count": 1, "ids": [3], "texts": ["check the oven"]}


class Clock:
    def __init__(self): self.now = 1000.0
    def __call__(self): return self.now


class StoreTests(unittest.TestCase):

    def setUp(self):
        self.clock = Clock()
        self.store = ClientAnnouncements(max_age_seconds=100, clock=self.clock)

    def test_what_is_added_is_pending_with_what_the_client_needs_to_say_it(self):
        announcement_id = self.store.add(ANNOUNCEMENT)
        pending = self.store.pending()
        self.assertEqual(len(pending), 1)
        self.assertEqual((pending[0]["id"], pending[0]["spoken"], pending[0]["screen"], pending[0]["title"]),
                         (announcement_id, "Reminder: check the oven.", "check the oven", "Reminder"))

    def test_it_is_given_until_it_is_confirmed_and_then_never_again(self):
        announcement_id = self.store.add(ANNOUNCEMENT)
        self.assertEqual(len(self.store.pending()), 1)
        self.assertEqual(len(self.store.pending()), 1)   # asking does not consume it
        self.assertTrue(self.store.confirm(announcement_id))
        self.assertEqual(self.store.pending(), [])

    def test_confirming_twice_or_an_unknown_one_is_not_an_error(self):
        announcement_id = self.store.add(ANNOUNCEMENT)
        self.assertTrue(self.store.confirm(announcement_id))
        self.assertFalse(self.store.confirm(announcement_id))
        self.assertFalse(self.store.confirm("nope"))

    def test_the_oldest_comes_first(self):
        first = self.store.add(ANNOUNCEMENT)
        self.clock.now += 5
        second = self.store.add({**ANNOUNCEMENT, "spoken": "Another."})
        self.assertEqual([item["id"] for item in self.store.pending()], [first, second])

    def test_an_old_one_is_dropped_without_being_given(self):
        self.store.add(ANNOUNCEMENT)
        self.clock.now += 101
        self.assertEqual(self.store.pending(), [])
        # Not given later either.
        self.assertEqual(self.store.pending(), [])

    def test_the_ids_do_not_repeat_within_the_same_second(self):
        ids = {self.store.add(ANNOUNCEMENT) for _ in range(5)}
        self.assertEqual(len(ids), 5)

    def test_what_is_given_is_a_copy(self):
        self.store.add(ANNOUNCEMENT)
        self.store.pending()[0]["spoken"] = "changed"
        self.assertEqual(self.store.pending()[0]["spoken"], "Reminder: check the oven.")


class EndpointTests(unittest.TestCase):

    def setUp(self):
        self.registry = ClientRegistry(os.path.join(tempfile.mkdtemp(), "clients.yaml"))
        self.token = self.registry.generate_token("zero")
        self.store = ClientAnnouncements()
        self.endpoints = TurnEndpoints(controller=None, registry=self.registry, run_in_loop=None, announcements=self.store)
        self.headers = {"Authorization": f"Bearer {self.token}"}

    def test_a_client_gets_what_is_pending_and_confirms_it(self):
        announcement_id = self.store.add(ANNOUNCEMENT)
        status, body = self.endpoints.announcements(self.headers)
        self.assertEqual(status, 200)
        self.assertEqual([item["id"] for item in body["announcements"]], [announcement_id])
        self.assertEqual(self.endpoints.announcement_done(self.headers, announcement_id), (200, {"status": "ok", "confirmed": True}))
        self.assertEqual(self.endpoints.announcements(self.headers)[1]["announcements"], [])
        self.assertEqual(self.endpoints.announcement_done(self.headers, announcement_id), (200, {"status": "ok", "confirmed": False}))

    def test_without_a_valid_token_nothing_is_told_and_nothing_is_confirmed(self):
        announcement_id = self.store.add(ANNOUNCEMENT)
        for headers in ({}, {"Authorization": "Bearer pxt_wrong"}):
            self.assertEqual(self.endpoints.announcements(headers)[0], 401)
            self.assertEqual(self.endpoints.announcement_done(headers, announcement_id)[0], 401)
        self.assertEqual(len(self.store.pending()), 1)

    def test_without_a_store_there_is_nothing_to_announce(self):
        endpoints = TurnEndpoints(controller=None, registry=self.registry, run_in_loop=None)
        self.assertEqual(endpoints.announcements(self.headers), (200, {"status": "ok", "announcements": []}))
        self.assertEqual(endpoints.announcement_done(self.headers, "x"), (200, {"status": "ok", "confirmed": False}))


if __name__ == "__main__":
    unittest.main()
