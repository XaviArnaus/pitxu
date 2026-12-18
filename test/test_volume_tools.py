"""Volume and microphone tools: unknown values are reported as such (the Zero's ALSA may not match its config)."""
import logging
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

SOURCE = "pitxu/lib/command/system/volume.py"
NAMES = ["_is_unknown", "_show_unknown",
         "get_local_system_speaker_volume_level", "get_local_system_speaker_mute_status",
         "set_local_system_speaker_volume_level", "set_local_system_speaker_mute_status",
         "get_local_system_microphone_volume_level", "get_local_system_microphone_mute_status",
         "set_local_system_microphone_volume_level", "set_local_system_microphone_mute_status",
         "callback_speaker_volume_level", "callback_speaker_muting",
         "callback_microphone_volume_level", "callback_microphone_muting"]


class Log:
    def __init__(self): self.lines = []
    def info(self, m): self.lines.append(m)
    debug = warning = error = info


def make(**monitor):
    holder = methods_of(SOURCE, NAMES, {"logging": logging, "Interaction": object})()
    holder.MUTED, holder.UNMUTED, holder.UNKNOWN = "muted", "unmuted", -1
    holder._xlog = Log()
    holder._monitor = types.SimpleNamespace(**monitor)
    shown = []
    holder.interaction = types.SimpleNamespace(
        show_arbitrary_text_on_foreground_while_speaking=lambda icon, font_size, text=None: shown.append((icon, text)),
        get_canvas_from_foreground_display=lambda: types.SimpleNamespace(FONT_SIZE_HUGE=60))
    holder.log, holder.shown = Log(), shown
    return holder


class MicrophoneMuteTests(unittest.TestCase):

    def test_get_reports_the_real_state(self):
        self.assertIs(make(get_mic_muted=lambda: True).get_local_system_microphone_mute_status(), True)
        self.assertIs(make(get_mic_muted=lambda: False).get_local_system_microphone_mute_status(), False)

    def test_get_reports_unknown_instead_of_unmuted(self):
        self.assertEqual(make(get_mic_muted=lambda: None).get_local_system_microphone_mute_status(), -1)

    def test_set_reports_what_the_soundcard_says(self):
        self.assertEqual(make(set_mic_muted=lambda m: True).set_local_system_microphone_mute_status(True), "muted")
        self.assertEqual(make(set_mic_muted=lambda m: False).set_local_system_microphone_mute_status(False), "unmuted")

    def test_set_that_failed_is_not_reported_as_unmuted(self):
        holder = make(set_mic_muted=lambda m: None)
        self.assertEqual(holder.set_local_system_microphone_mute_status(True), -1)
        self.assertTrue(holder._xlog.lines)


class UnknownValuesTests(unittest.TestCase):

    def test_volumes_and_speaker_mute_are_unknown_when_missing(self):
        holder = make(get_speaker_volume=lambda: None, get_speaker_muted=lambda: None,
                      get_mic_volume=lambda: None, set_speaker_volume=lambda v: None,
                      set_mic_volume=lambda v: None)
        self.assertEqual(holder.get_local_system_speaker_volume_level(), -1)
        self.assertEqual(holder.get_local_system_speaker_mute_status(), -1)
        self.assertEqual(holder.get_local_system_microphone_volume_level(), -1)
        self.assertEqual(holder.set_local_system_speaker_volume_level(50), -1)
        self.assertEqual(holder.set_local_system_microphone_volume_level(50), -1)


class CallbackTests(unittest.TestCase):

    def test_unknown_values_show_a_question_mark_in_the_four_callbacks(self):
        for name in ("callback_speaker_volume_level", "callback_speaker_muting",
                     "callback_microphone_volume_level", "callback_microphone_muting"):
            for value in (-1, None, "unknown"):
                holder = make()
                getattr(holder, name)(holder.log, holder.interaction, value)
                self.assertEqual(holder.shown, [("❓", "Unknown")], f"{name} {value!r}")

    def test_known_values_are_shown_as_before(self):
        holder = make()
        holder.callback_speaker_volume_level(holder.log, holder.interaction, 40)
        holder.callback_microphone_volume_level(holder.log, holder.interaction, 0)
        holder.callback_speaker_muting(holder.log, holder.interaction, "muted")
        holder.callback_speaker_muting(holder.log, holder.interaction, False)
        holder.callback_microphone_muting(holder.log, holder.interaction, True)
        holder.callback_microphone_muting(holder.log, holder.interaction, "unmuted")
        self.assertEqual(holder.shown, [("🔊", "40 %"), ("🎤", "0 %"), ("🔇", None), ("🔈", None),
                                        ("❌", "Muted"), ("🎤", "Unmuted")])


if __name__ == "__main__":
    unittest.main()
