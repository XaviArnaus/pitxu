"""A language change through a Client: Main restarts after the Client heard the answer, and the Client follows Main's language."""
import logging
import os
import sys
import time
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

from test_remote_turns import Case, Host  # noqa: E402
from pitxu.lib.tooling.language_request import LanguageChangeRequest  # noqa: E402
from pitxu.lib.tooling.pending_requests import PendingRequests  # noqa: E402

MAIN = "pitxu/main.py"
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Log:
    def __init__(self): self.lines = []
    def info(self, m): self.lines.append(m)
    debug = warning = error = info


class Pair:
    def __init__(self, name, result, has_response=True):
        self.function_name = name
        self.function_response = types.SimpleNamespace(response={"result": result})
        self._has = has_response

    def has_response(self): return self._has


class History:
    def __init__(self, last): self.last = last
    def get_last(self): return self.last


# ---------------------------------------------------------------- the protocol

class LanguageHost(Host):
    def __init__(self, language="ca"):
        super().__init__()
        self.language = language

    def current_language(self): return self.language


class ProtocolTests(Case):

    def test_the_start_reply_tells_the_language_of_main(self):
        self.controller._host = LanguageHost("de")
        self.assertEqual(self.controller.start("zero-1")["language"], "de")

    def test_a_host_without_language_adds_nothing(self):
        self.assertNotIn("language", self.controller.start("zero-1"))

    def test_a_host_that_fails_does_not_break_the_turn(self):
        host = LanguageHost()
        def broken(): raise RuntimeError("no language")
        host.current_language = broken
        self.controller._host = host
        reply = self.controller.start("zero-1")
        self.assertEqual(reply["status"], "ok")
        self.assertNotIn("language", reply)


# ---------------------------------------------------------------- what the Client waits for

class RestartSignalsTests(unittest.TestCase):
    """ Source-level: the signals that the Client polls for while Main restarts. """

    def setUp(self):
        self.main = read_file(os.path.join(REPO, MAIN))
        self.server = read_file(os.path.join(REPO, "pitxu/lib/microservice/server.py"))

    def test_the_answer_says_restarting_with_the_start_of_this_process(self):
        self.assertIn('restart_info = {"restarting": True, "running_since": self._current_start_timestamp}', self.main)
        self.assertIn("**restart_info,", self.main)

    def test_status_tells_when_main_is_ready(self):
        self.assertIn('"ready": bool(params.get("ready", True)),', self.server)

    def test_main_is_not_ready_until_its_initialisation_is_done(self):
        self.assertIn('params.set("ready", False)', self.main)
        self.assertLess(self.main.index('show_init_phases(12, text="✅ Ready")'), self.main.index('self._server_params.set("ready", True)'))


# ---------------------------------------------------------------- Main restarts after the answer

class Clock:
    def __init__(self): self.now = 100.0
    def __call__(self): return self.now


def make_main(supported=("ca", "es", "en", "de"), language="en"):
    clock = Clock()
    started = []

    class FakeThread:
        def __init__(self, target, args=(), name=None, daemon=None): self.target, self.args = target, args
        def start(self): started.append(self.args[0])

    main = methods_of(MAIN, ["_language_change_requested", "_schedule_language_restart", "_check_language_restart",
                             "current_language", "_restart_for_language"], {
        "LanguageChangeRequest": LanguageChangeRequest, "PendingRequests": PendingRequests,
        "time": types.SimpleNamespace(monotonic=clock), "threading": types.SimpleNamespace(Thread=FakeThread)})()
    LanguageChangeRequest.clear()
    main.LANGUAGE_RESTART_MIN_SECONDS, main.LANGUAGE_RESTART_QUIET_SECONDS, main.LANGUAGE_RESTART_MAX_SECONDS = 3.0, 3.0, 30.0
    main._language_restart, main._language_restart_started = None, False
    main._supported_languages = list(supported)
    main._xlog = Log()
    main._xparams = types.SimpleNamespace(get=lambda key, default=None: language if key == "language" else default)
    main._is_pitxu_active = True
    main._remote_busy, main._speaker_busy, main._quiet = False, False, None
    main._remote_turn_active = lambda: main._remote_busy
    main._interaction = types.SimpleNamespace(is_speaker_busy=lambda: main._speaker_busy,
                                              seconds_since_last_speech_synthesis=lambda: main._quiet)
    main.clock, main.started = clock, started
    return main


class RequestTests(unittest.TestCase):
    """ The tool leaves the request: the history of calls only keeps the last one (often a memory entry comes after it). """

    def test_a_supported_new_language_is_a_request(self):
        main = make_main()
        LanguageChangeRequest.set("de")
        self.assertEqual(main._language_change_requested(), "de")

    def test_a_request_is_taken_once(self):
        main = make_main()
        LanguageChangeRequest.set("de")
        main._language_change_requested()
        self.assertIsNone(main._language_change_requested())

    def test_anything_else_is_not(self):
        main = make_main()
        for code in ("en",             # the one it already has
                     "xx",             # not supported
                     None, ""):
            LanguageChangeRequest.clear()
            if code is not None:
                LanguageChangeRequest.set(code)
            self.assertIsNone(main._language_change_requested(), repr(code))

    def test_a_request_of_an_earlier_question_is_dropped(self):
        LanguageChangeRequest.set("de")
        LanguageChangeRequest.clear()
        self.assertIsNone(make_main()._language_change_requested())

    def test_an_old_request_is_not_of_this_answer(self):
        main = make_main()
        LanguageChangeRequest.set("de")
        PendingRequests._requests[PendingRequests.LANGUAGE] = ("de", time.monotonic() - PendingRequests.MAX_AGE_SECONDS - 1)
        self.assertIsNone(main._language_change_requested())


class AnswerTextTests(unittest.TestCase):
    """ What the Client speaks for a language change is the fixed notice, in the voice that Main still has. """

    def test_source_replaces_the_text_only_for_a_language_change(self):
        source = read_file(os.path.join(REPO, MAIN))
        body = source[source.index("new_language = self._language_change_requested()"):]
        body = body[:body.index('"language": self._xparams.get("language")')]
        self.assertIn("language.power_notice.language.", body)
        self.assertIn("answer_text = notice", body)
        self.assertLess(body.index("_schedule_language_restart"), body.index("answer_text = notice"))
        self.assertIn('"text": answer_text', body)


class RestartTests(unittest.TestCase):

    def test_nothing_pending_does_nothing(self):
        main = make_main()
        main._check_language_restart()
        self.assertEqual(main.started, [])

    def test_it_waits_for_the_client_to_hear_the_answer(self):
        main = make_main()
        main._schedule_language_restart("de")
        main.clock.now += 1
        main._check_language_restart()
        self.assertEqual(main.started, [], "too soon: the client has not asked for the audio yet")
        main.clock.now += 3
        main._check_language_restart()
        self.assertEqual(main.started, ["de"])

    def test_it_waits_while_the_voice_is_in_use(self):
        main = make_main()
        main._schedule_language_restart("de")
        main.clock.now += 5
        for busy in ("_remote_busy", "_speaker_busy"):
            setattr(main, busy, True)
            main._check_language_restart()
            setattr(main, busy, False)
        main._quiet = 1.0                      # the audio of a sentence was just generated: another may follow
        main._check_language_restart()
        self.assertEqual(main.started, [])
        main._quiet = 4.0
        main._check_language_restart()
        self.assertEqual(main.started, ["de"])

    def test_it_never_waits_for_ever(self):
        main = make_main()
        main._schedule_language_restart("es")
        main._remote_busy = main._speaker_busy = True
        main._quiet = 0.1
        main.clock.now += 31
        main._check_language_restart()
        self.assertEqual(main.started, ["es"])

    def test_it_restarts_once(self):
        main = make_main()
        main._schedule_language_restart("de")
        main.clock.now += 10
        main._check_language_restart()
        main._check_language_restart()
        self.assertEqual(main.started, ["de"])

    def test_a_closed_application_does_not_restart_again(self):
        main = make_main()
        main._schedule_language_restart("de")
        main.clock.now += 10
        main._is_pitxu_active = False
        main._check_language_restart()
        self.assertEqual(main.started, [])

    def test_the_restart_saves_the_language_closes_and_restarts_the_service(self):
        events = []
        main = make_main()
        main._state = types.SimpleNamespace(set=lambda key, value: events.append(("state", key, value)))
        main.close_nicely = lambda avoid_final_exit: events.append(("close", avoid_final_exit))
        import subprocess
        original = subprocess.call
        subprocess.call = lambda command, shell=False: events.append(("call", command))
        try:
            main._restart_for_language("de")
        finally:
            subprocess.call = original
        self.assertEqual([e[0] for e in events], ["state", "close", "call"])
        self.assertEqual(events[0], ("state", "language", "de"))
        self.assertEqual(events[1], ("close", True))
        self.assertIn("systemctl restart pitxu", events[2][1])


# ---------------------------------------------------------------- the Client follows

def make_client(language="ca", supported=("ca", "es", "en", "de")):
    holder = methods_of("pitxu/main_client.py", ["turn_language"], {})()
    holder._xlog = Log()
    store = {"language": language}
    holder._xparams = types.SimpleNamespace(get=lambda key, default=None: store.get(key, default),
                                            set=lambda key, value: store.__setitem__(key, value))
    holder._supported_languages = list(supported)
    holder.told, holder.loaded = [], []
    for name in ("_interaction", "_reactions"):
        setattr(holder, name, types.SimpleNamespace(set_language=lambda value, name=name: holder.told.append((name, value))))
    holder._state = types.SimpleNamespace(set=lambda key, value: store.__setitem__("state_" + key, value))
    holder._load_language_statics = lambda: holder.loaded.append(store["language"])
    holder.store = store
    return holder


class ClientFollowsTests(unittest.TestCase):

    def test_it_adopts_a_new_language_everywhere_it_is_kept(self):
        holder = make_client("ca")
        holder.turn_language("de")
        self.assertEqual(holder.store["language"], "de")
        self.assertEqual(holder.store["state_language"], "de")
        self.assertEqual(sorted(holder.told), [("_interaction", "de"), ("_reactions", "de")])
        self.assertEqual(holder.loaded, ["de"])

    def test_the_same_language_does_nothing(self):
        holder = make_client("ca")
        holder.turn_language("ca")
        self.assertEqual((holder.told, holder.loaded), ([], []))

    def test_an_unsupported_language_is_ignored(self):
        holder = make_client("ca")
        holder.turn_language("xx")
        self.assertEqual(holder.store["language"], "ca")
        self.assertEqual((holder.told, holder.loaded), ([], []))


class ReportTests(unittest.TestCase):

    def make(self, ui):
        holder = methods_of("pitxu/lib/core/client_turn.py", ["_report_language", "_safely"], {})()
        holder._ui, holder.errors = ui, []
        holder._error = holder.errors.append
        return holder

    def test_the_language_of_a_reply_goes_to_the_application(self):
        got = []
        holder = self.make(types.SimpleNamespace(turn_language=got.append))
        holder._report_language({"status": "ok", "language": "de"})
        holder._report_language({"status": "ok"})
        holder._report_language({"status": "ok", "language": ""})
        holder._report_language({"status": "ok", "language": 5})
        self.assertEqual(got, ["de"])

    def test_an_application_without_the_hook_is_fine(self):
        self.make(types.SimpleNamespace())._report_language({"language": "de"})

    def test_a_hook_that_fails_never_breaks_the_turn(self):
        def broken(language): raise RuntimeError("boom")
        holder = self.make(types.SimpleNamespace(turn_language=broken))
        holder._report_language({"language": "de"})
        self.assertEqual(len(holder.errors), 1)


if __name__ == "__main__":
    unittest.main()
