"""Piper picks the speaker of a multi-speaker model from the config (no hardware, no model, no audio)."""
import os
import sys
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

FILE = "pitxu/lib/text_to_speech/piper.py"
SPEAKERS = {"M": 0, "F": 1}


def make():
    piper = methods_of(FILE, ["_resolve_speaker_id"], {})()
    piper._xlog = MagicMock()
    return piper


class TestResolveSpeakerId(unittest.TestCase):

    def test_a_known_speaker_gives_its_id(self):
        piper = make()
        self.assertEqual(piper._resolve_speaker_id("F", SPEAKERS), 1)
        self.assertEqual(piper._resolve_speaker_id("M", SPEAKERS), 0)
        piper._xlog.warning.assert_not_called()

    def test_nothing_configured_leaves_the_default_speaker_without_a_warning(self):
        piper = make()
        self.assertIsNone(piper._resolve_speaker_id(None, SPEAKERS))
        piper._xlog.warning.assert_not_called()

    def test_an_unknown_speaker_falls_back_to_the_default_with_a_warning(self):
        piper = make()
        self.assertIsNone(piper._resolve_speaker_id("X", SPEAKERS))
        piper._xlog.warning.assert_called_once()

    def test_a_single_speaker_model_has_no_map(self):
        piper = make()
        self.assertIsNone(piper._resolve_speaker_id("F", {}))
        self.assertIsNone(piper._resolve_speaker_id("F", None))


if __name__ == "__main__":
    unittest.main()
