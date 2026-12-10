"""The Client announces what Main announced (the reminders): when it looks, when it speaks, and what it tells Main."""
import os
import sys
import threading
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

from datetime import datetime, timedelta

FILES = ["pitxu/main_client.py", "pitxu/lib/core/base_main.py"]
NAMES = ["_on_main_status", "_free_for_an_announcement", "_check_announcements_from_main", "_announce_from_main",
         "_announcement_layout", "_hold_announcement_on_screen", "_announcement_interrupted", "_safe_step"]

ONE = {"id": "a-1", "spoken": "Reminder: check the oven.", "screen": "check the oven", "title": "Reminder", "count": 1}


class FakeClient:
    def __init__(self, announcements=(), status="ok", credentials=True):
        self.announcements_list, self.status, self.credentials, self.done, self.asked = list(announcements), status, credentials, [], 0

    def has_credentials(self): return self.credentials

    def announcements(self):
        self.asked += 1
        return {"status": self.status, "announcements": list(self.announcements_list)}

    def announcement_done(self, announcement_id):
        self.done.append(announcement_id)
        self.announcements_list = [a for a in self.announcements_list if a["id"] != announcement_id]
        return {"status": "ok", "confirmed": True}


def make(announcements=(), busy=False, announcing=False, turn=False, waiting=False, active=True, hold=0, say_fails=False, **client):
    calls = []
    def record(name):
        def run(*args, **kwargs): calls.append((name, *args))
        return run

    def say(text, **kwargs):
        calls.append(("say", text, kwargs))
        if say_fails:
            raise RuntimeError("no voice")

    holder = methods_of(FILES, NAMES, {"time": __import__("time"), "datetime": datetime, "timedelta": timedelta, "full_stack": lambda: "", "threading": threading})()
    holder.calls = calls
    holder._client = FakeClient(announcements, **client)
    holder._interaction = types.SimpleNamespace(
        is_interaction_busy=lambda: busy, get_busy_interaction_flags=lambda: ["chatbot"] if busy else [], is_announcement_busy=lambda: announcing,
        set_idle_mode_off=record("idle off"), set_idle_mode_on=record("idle on"),
        wait_for_foreground_display_queue_to_empty=record("wait fg"), wait_for_busy_foreground_display_to_idle=record("wait fg idle"),
        wait_for_animation_display_queue_to_empty=record("wait anim"),
        show_arbitrary_text_on_foreground_while_announcing=lambda **kw: calls.append(("show text", kw)),
        show_animation_while_announcing=record("show animation"),
        set_announcement_busy=record("flag up"), unset_announcement_busy=record("flag down"),
        get_canvas_from_foreground_display=lambda: types.SimpleNamespace(FONT_SIZE_BIG=40),
        say=say)
    holder._turn = types.SimpleNamespace(is_active=lambda: turn)
    holder._waiting_for_main = waiting
    holder._is_pitxu_active = active
    holder._holding = True
    holder._last_interaction_datetime = datetime.now()
    holder._announced_from_main = []
    holder.ANNOUNCED_REMEMBERED = 50
    holder._xconfig = types.SimpleNamespace(get=lambda key, default=None: {"reminders.screen_hold_seconds": hold}.get(key, default))
    holder._xlog = types.SimpleNamespace(info=lambda m: None, debug=lambda m: None, error=lambda m: calls.append(("error", m)), warning=lambda m: None)
    holder._log_debug = lambda m: None
    holder._end_listening_phase = lambda reason, mute=True, clear_bar=False: calls.append(("end listening", reason, mute, clear_bar))
    holder._remote_turn_active = lambda: holder._waiting_for_main or holder._turn.is_active()
    return holder


def names(holder): return [call[0] for call in holder.calls]


class WhenToLookTests(unittest.TestCase):

    def test_a_free_device_asks_main_and_announces_what_is_there(self):
        holder = make([ONE])
        holder._check_announcements_from_main()
        self.assertEqual(holder._client.asked, 1)
        self.assertIn(("say", "Reminder: check the oven.", {"networking_animation": False}), holder.calls)
        self.assertEqual(holder._client.done, ["a-1"])

    def test_nothing_pending_is_nothing_to_do(self):
        holder = make([])
        holder._check_announcements_from_main()
        self.assertEqual(holder.calls, [])

    def test_a_busy_device_does_not_even_ask(self):
        for kwargs in ({"busy": True}, {"announcing": True}, {"turn": True}, {"waiting": True}, {"active": False}):
            holder = make([ONE], **kwargs)
            holder._check_announcements_from_main()
            self.assertEqual(holder._client.asked, 0, kwargs)
            self.assertEqual(holder.calls, [], kwargs)

    def test_without_credentials_it_does_not_ask(self):
        holder = make([ONE], credentials=False)
        holder._check_announcements_from_main()
        self.assertEqual(holder._client.asked, 0)

    def test_an_error_of_main_means_nothing_and_nothing_is_said(self):
        holder = make([ONE], status="error")
        holder._check_announcements_from_main()
        self.assertEqual(holder.calls, [])
        self.assertEqual(holder._client.done, [])

    def test_if_the_device_got_busy_while_asking_it_stays_pending_for_the_next_look(self):
        holder = make([ONE])
        original = holder._client.announcements
        def asked_then_busy():
            reply = original()
            holder._turn = types.SimpleNamespace(is_active=lambda: True)
            return reply
        holder._client.announcements = asked_then_busy
        holder._check_announcements_from_main()
        self.assertEqual(holder.calls, [])
        self.assertEqual(holder._client.done, [])

    def test_several_pending_are_announced_one_after_the_other_oldest_first(self):
        second = {**ONE, "id": "a-2", "spoken": "Another."}
        holder = make([ONE, second])
        holder._check_announcements_from_main()
        self.assertEqual([c[1] for c in holder.calls if c[0] == "say"], ["Reminder: check the oven.", "Another."])
        self.assertEqual(holder._client.done, ["a-1", "a-2"])


class TheAnnouncementTests(unittest.TestCase):

    def test_the_script_is_the_one_of_main_without_remembering_it(self):
        holder = make([ONE])
        holder._announce_from_main(ONE)
        self.assertEqual(names(holder), ["idle off", "wait fg", "wait fg idle", "show text", "show animation", "wait fg", "wait anim",
                                         "flag up", "end listening", "say", "flag down", "idle on", "end listening"])
        self.assertEqual(holder.calls[8], ("end listening", "reminder announcement", True, True))
        self.assertEqual(holder.calls[-1], ("end listening", "announcement over", False, True))
        self.assertFalse(holder._holding)

    def test_one_reminder_is_big_and_centered_and_a_list_has_its_title(self):
        holder = make([ONE])
        holder._announce_from_main(ONE)
        self.assertEqual(dict(holder.calls[3][1]), {"icon": "📝", "text": "check the oven", "font_size": 40})
        many = {**ONE, "count": 3, "screen": "• a\n• b\n• c"}
        holder = make([many])
        holder._announce_from_main(many)
        shown = holder.calls[3][1]
        self.assertEqual((shown["header"], shown["text"], shown["align"]), ("Reminder", "• a\n• b\n• c", "left"))

    def test_a_failed_voice_is_still_confirmed_not_held_and_the_flag_goes_down(self):
        holder = make([ONE], say_fails=True)
        holder._announce_from_main(ONE)
        self.assertEqual(holder._client.done, ["a-1"])
        self.assertIn("flag down", names(holder))
        self.assertIn("error", names(holder))
        self.assertEqual(names(holder)[-2:], ["idle on", "end listening"])

    def test_a_failure_before_the_flag_goes_up_does_not_lower_it(self):
        holder = make([ONE])
        holder._interaction.wait_for_animation_display_queue_to_empty = lambda: (_ for _ in ()).throw(RuntimeError("display"))
        holder._announce_from_main(ONE)
        self.assertNotIn("flag down", names(holder))
        self.assertEqual(holder._client.done, ["a-1"])

    def test_someone_who_wakes_the_device_up_during_the_hold_keeps_it_awake(self):
        holder = make([ONE], hold=5)
        # The button was pressed while it is held on the screen: a turn starts, so the device is busy.
        holder._interaction.get_busy_interaction_flags = lambda: ["chatbot"] if any(call[0] == "say" for call in holder.calls) else []
        holder._announce_from_main(ONE)
        self.assertNotIn("idle on", names(holder))
        self.assertIn("flag down", names(holder))
        self.assertEqual(holder._client.done, ["a-1"])

    def test_if_main_could_not_be_told_it_is_not_said_twice(self):
        holder = make([ONE])
        holder._client.announcement_done = lambda announcement_id: holder._client.done.append(announcement_id) or {"status": "error", "error": "timeout"}
        holder._check_announcements_from_main()
        holder.calls.clear()
        holder._check_announcements_from_main()   # Main gave it again
        self.assertNotIn("say", names(holder))
        self.assertEqual(holder._client.done, ["a-1", "a-1"])   # told again

    def test_the_ids_remembered_are_limited(self):
        holder = make([])
        holder.ANNOUNCED_REMEMBERED = 3
        for n in range(5):
            holder._announce_from_main({**ONE, "id": f"a-{n}"})
        self.assertEqual(holder._announced_from_main, ["a-2", "a-3", "a-4"])


class StatusTests(unittest.TestCase):
    """ `/status` of Main says that announcements wait: that is the only reason the Client goes for them. """

    def holder(self, **kwargs):
        holder = make([ONE], **kwargs)
        holder._announcements_checking = threading.Lock()
        return holder

    def wait_for_the_thread(self):
        for thread in threading.enumerate():
            if thread.name == "AnnouncementsCheck":
                thread.join(timeout=2)

    def test_pending_announcements_in_the_status_make_the_client_get_and_announce_them(self):
        holder = self.holder()
        holder._on_main_status({"status": "ok", "announcements": {"pending": 1}})
        self.wait_for_the_thread()
        self.assertEqual(holder._client.asked, 1)
        self.assertEqual(holder._client.done, ["a-1"])
        self.assertTrue(holder._announcements_checking.acquire(blocking=False))   # the lock was released

    def test_without_pending_ones_or_without_the_field_nothing_is_asked(self):
        holder = self.holder()
        for status in ({"status": "ok", "announcements": {"pending": 0}}, {"status": "ok"}, {"status": "ok", "announcements": None}, None):
            holder._on_main_status(status)
        self.wait_for_the_thread()
        self.assertEqual(holder._client.asked, 0)

    def test_one_check_at_a_time(self):
        holder = self.holder()
        holder._announcements_checking.acquire()
        holder._on_main_status({"status": "ok", "announcements": {"pending": 1}})
        self.wait_for_the_thread()
        self.assertEqual(holder._client.asked, 0)

    def test_a_busy_client_leaves_them_for_the_next_status_and_releases_the_lock(self):
        holder = self.holder(busy=True)
        holder._on_main_status({"status": "ok", "announcements": {"pending": 2}})
        self.wait_for_the_thread()
        self.assertEqual(holder._client.done, [])
        self.assertTrue(holder._announcements_checking.acquire(blocking=False))

    def test_an_error_while_getting_them_is_logged_and_releases_the_lock(self):
        holder = self.holder()
        def boom(): raise RuntimeError("boom")
        holder._client.announcements = boom
        holder._on_main_status({"status": "ok", "announcements": {"pending": 1}})
        self.wait_for_the_thread()
        self.assertIn("error", names(holder))
        self.assertTrue(holder._announcements_checking.acquire(blocking=False))


class WiringTests(unittest.TestCase):

    def test_the_client_listens_to_the_status_that_the_maintenance_already_asks_once_ready(self):
        source = read_file(os.path.join(REPO, "pitxu/main_client.py"))
        run = source[source.index("async def run("):source.index("# Wait until a signal asks to close.")]
        self.assertIn("self._maintenance.set_status_listener(self._on_main_status)", run)
        self.assertLess(run.index("entering idle state"), run.index("set_status_listener"))

    def test_the_maintenance_tells_the_listener_what_the_status_said_and_survives_it_failing(self):
        Holder = methods_of("pitxu/lib/utils/maintenance.py", ["is_pitxu_server_alive", "set_status_listener"])
        holder = Holder()
        holder._status_listener = None
        errors = []
        holder._xlog = types.SimpleNamespace(error=errors.append)
        holder._client = types.SimpleNamespace(status=lambda: {"status": "ok", "announcements": {"pending": 1}})
        heard = []
        holder.set_status_listener(heard.append)
        self.assertTrue(holder.is_pitxu_server_alive())
        self.assertEqual(heard, [{"status": "ok", "announcements": {"pending": 1}}])
        holder.set_status_listener(lambda status: 1 / 0)
        self.assertTrue(holder.is_pitxu_server_alive())
        self.assertEqual(len(errors), 1)

    def test_the_status_of_main_tells_how_many_wait_and_not_what_they_say(self):
        source = read_file(os.path.join(REPO, "pitxu/lib/microservice/server.py"))
        status = source[source.index("def status():"):source.index("# Endpoint to receive an audio byte array")]
        self.assertIn('"announcements": {', status)
        self.assertIn(".pending())", status)
        self.assertNotIn('["spoken"]', status)


if __name__ == "__main__":
    unittest.main()
