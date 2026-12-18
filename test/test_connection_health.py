"""ConnectionHealth: the failures in a row, the shared value and the daily sums; and how MicroserviceBase feeds it."""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

import requests

from definitions import SHARED_CONNECTION_FAILURES, SHARED_MEMORY_VALUES
from pitxu.lib.microservice.client import Client
from pitxu.lib.microservice.connection_health import ConnectionHealth


class State:
    def __init__(self, data=None): self.data, self.writes = dict(data or {}), 0
    def get(self, key, default=None): return self.data.get(key, default)
    def set(self, key, value): self.data[key] = value; self.writes += 1


class Day:
    def __init__(self, value="2026-12-05"): self.value = value
    def __call__(self): return self.value


class HealthTests(unittest.TestCase):

    def make(self, **kwargs):
        self.published, self.state, self.day = [], State(), Day()
        return ConnectionHealth(write_failures=self.published.append, state=self.state, today=self.day, **kwargs)

    def test_the_failures_in_a_row_are_counted_and_published_until_a_success(self):
        health = self.make()
        health.record_failure(); health.record_failure(); health.record_failure()
        self.assertEqual((health.failures, self.published), (3, [1.0, 2.0, 3.0]))
        health.record_success()
        self.assertEqual((health.failures, self.published[-1]), (0, 0.0))

    def test_a_success_without_failures_writes_nothing(self):
        health = self.make()
        health.record_success(); health.record_success()
        self.assertEqual((self.published, self.state.writes), ([], 0))

    def test_the_streak_is_added_to_the_day_with_an_episode(self):
        health = self.make()
        for _ in range(4):
            health.record_failure()
        health.record_success()
        health.record_failure()
        health.record_success()
        self.assertEqual(self.state.data["connection_errors"], {"2026-12-05": {"failed_calls": 5, "episodes": 2}})

    def test_each_day_has_its_own_sum_and_only_the_last_days_are_kept(self):
        health = self.make(keep_days=3)
        for date in ("2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"):
            self.day.value = date
            health.record_failure(); health.record_success()
        self.assertEqual(sorted(self.state.data["connection_errors"]), ["2026-12-02", "2026-12-03", "2026-12-04"])

    def test_closing_adds_the_streak_in_course(self):
        health = self.make()
        health.record_failure(); health.record_failure()
        health.close()
        self.assertEqual(self.state.data["connection_errors"], {"2026-12-05": {"failed_calls": 2, "episodes": 1}})
        health.close()      # nothing more to add
        self.assertEqual(self.state.writes, 1)

    def test_without_the_shared_value_or_the_state_it_just_counts(self):
        health = ConnectionHealth()
        health.record_failure(); health.record_success(); health.record_failure(); health.close()
        self.assertEqual(health.failures, 0)

    def test_a_publisher_or_a_state_that_breaks_does_not_break_the_calls(self):
        def broken(value): raise RuntimeError("no memory")
        class BrokenState:
            def get(self, key, default=None): raise RuntimeError("no file")
            def set(self, key, value): raise RuntimeError("no file")
        health = ConnectionHealth(write_failures=broken, state=BrokenState())
        health.record_failure(); health.record_success()
        self.assertEqual(health.failures, 0)

    def test_the_shared_slot_exists_and_starts_healthy(self):
        source = read_file(os.path.join(REPO, "pitxu/lib/core/shared_memory_manager.py"))
        self.assertIn("SHARED_CONNECTION_FAILURES: \"connection_failures\"", source)
        self.assertIn("0.0,    # calls to Main that failed in a row", source)
        self.assertEqual(SHARED_CONNECTION_FAILURES, 12)
        self.assertTrue(SHARED_MEMORY_VALUES)


class Config:
    def get(self, key, default=None): return {"client.host": "main.local", "client.port": 5000}.get(key, default)


class Response:
    def __init__(self, body, status=200): self.content = json.dumps(body).encode() if not isinstance(body, bytes) else body; self.status_code = status


def make_client():
    client = Client.__new__(Client)
    client._xconfig = Config()
    client._client_id, client._token = "zero-a", "pxt_token"
    client.health = ConnectionHealth()
    client.set_connection_health(client.health)
    return client


class CallsFeedTheHealthTests(unittest.TestCase):

    def tearDown(self):
        Client.set_connection_health(None)     # it is one for the whole process: do not leak it into other tests

    def test_the_turn_calls_count_the_transport_failures_and_the_answers(self):
        client = make_client()
        with mock.patch("requests.Session.post", side_effect=requests.exceptions.ConnectTimeout("slow")):
            client.start_turn(); client.start_turn()
        self.assertEqual(client.health.failures, 2)
        with mock.patch("requests.Session.post", side_effect=requests.exceptions.ConnectionError("reset")):
            client.start_turn()
        self.assertEqual(client.health.failures, 3)
        with mock.patch("requests.Session.post", return_value=Response({"status": "busy"})):
            client.start_turn()
        self.assertEqual(client.health.failures, 0)

    def test_what_main_says_counts_as_an_answer_even_if_it_is_an_error_or_not_json(self):
        for body, code in (({"status": "error", "error": "wrong_phase"}, 409), (b"<html>502</html>", 502)):
            client = make_client()
            client.health.record_failure()
            with mock.patch("requests.Session.post", return_value=Response(body, code)):
                client.start_turn()
            self.assertEqual(client.health.failures, 0, body)

    def test_status_and_the_legacy_calls_count_too_and_still_raise(self):
        client = make_client()
        with mock.patch("requests.Session.get", side_effect=requests.exceptions.ReadTimeout("slow")):
            with self.assertRaises(requests.exceptions.ReadTimeout):
                client.status()
        with mock.patch("requests.Session.post", side_effect=requests.exceptions.ConnectionError("reset")):
            with self.assertRaises(requests.exceptions.ConnectionError):
                client._do_post_request("synthesize", {"text": "x"})
        self.assertEqual(client.health.failures, 2)
        with mock.patch("requests.Session.get", return_value=Response({"status": "ok"})):
            client.status()
        self.assertEqual(client.health.failures, 0)

    def test_every_client_of_the_process_shares_it(self):
        first, second = make_client(), Client.__new__(Client)
        second._xconfig, second._client_id, second._token = Config(), "zero-a", "pxt_token"
        with mock.patch("requests.Session.post", side_effect=requests.exceptions.ConnectionError("reset")):
            first.start_turn(); second.start_turn()
        self.assertEqual(first.health.failures, 2)

    def test_without_a_health_nothing_changes(self):
        client = make_client()
        client.set_connection_health(None)
        with mock.patch("requests.Session.post", side_effect=requests.exceptions.ConnectionError("reset")):
            self.assertEqual(client.start_turn()["error"], "unreachable")


if __name__ == "__main__":
    unittest.main()
