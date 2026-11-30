"""
What the text of the user means for the system: the trigger words (with the name that the transcription mishears), and
the continuation of an ongoing interaction. They describe how Main decides, so the code can move to the parent class
that Main and the Client share without changing.
"""
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

from pitxu.lib.utils.string_similarity import StringSimilarity
from pitxu.lib.utils.text import Text

METHODS = ["_text_continues_ongoing_interaction", "_text_initial_words_intend_to_trigger_interaction",
           "_normalize_name_mishearings", "_text_is_only_trigger_words", "get_seconds_since_last_interaction"]
HOLD = 15


def app(seconds_since=None, stt_time=0, name="Pitxu", variations=("Pichu", "Pitchu"), trigger_words=("hey %s", "ok %s")):
    holder = methods_of(MAIN_FILES, METHODS, {"Text": Text, "StringSimilarity": StringSimilarity, "datetime": datetime})()
    holder._xconfig = cfg(tempfile.mkdtemp(), **{"chatbot.name": name, "chatbot.name_variations": list(variations)})
    holder._trigger_words = [word % name for word in trigger_words]
    holder._seconds_to_hold_interaction_answer = HOLD
    holder._last_interaction_paused_seconds = 0
    holder._last_stt_processing_time = stt_time
    holder._last_interaction_datetime = None if seconds_since is None else datetime.now() - timedelta(seconds=seconds_since)
    return holder


class ContinuationTests(unittest.TestCase):

    def test_there_is_no_continuation_without_an_interaction(self):
        self.assertFalse(app()._text_continues_ongoing_interaction("anything"))

    def test_inside_the_hold_time_it_continues(self):
        self.assertTrue(app(seconds_since=5)._text_continues_ongoing_interaction("anything"))

    def test_after_the_hold_time_it_does_not(self):
        self.assertFalse(app(seconds_since=HOLD + 10)._text_continues_ongoing_interaction("anything"))

    def test_the_time_of_the_transcription_is_not_the_time_of_the_user(self):
        # 20 s since the last interaction, 10 of them transcribing: the user answered in time.
        self.assertTrue(app(seconds_since=20, stt_time=10)._text_continues_ongoing_interaction("anything"))
        self.assertFalse(app(seconds_since=20, stt_time=2)._text_continues_ongoing_interaction("anything"))


class MishearingTests(unittest.TestCase):

    def test_it_cleans_the_text(self):
        self.assertEqual(app()._normalize_name_mishearings("Héy, Pitxu!"), "hey pitxu")

    def test_a_word_that_sounds_like_the_name_in_the_first_three_is_replaced(self):
        self.assertEqual(app()._normalize_name_mishearings("hey pitsu what time is it"), "hey pitxu what time is it")

    def test_only_the_first_three_words_are_replaced(self):
        self.assertEqual(app()._normalize_name_mishearings("a b c d pitsu"), "a b c d pitsu")

    def test_the_known_names_and_variations_stay_as_they_are(self):
        self.assertEqual(app()._normalize_name_mishearings("pichu"), "pichu")

    def test_short_words_are_not_replaced(self):
        self.assertEqual(app()._normalize_name_mishearings("pit"), "pit")

    def test_the_threshold_decides(self):
        self.assertEqual(app()._normalize_name_mishearings("hey pitsu", threshold=0.99), "hey pitsu")


class TriggerTests(unittest.TestCase):

    def test_a_trigger_word_in_the_first_five_words_triggers(self):
        self.assertTrue(app()._text_initial_words_intend_to_trigger_interaction("Hey Pitxu, what time is it"))
        self.assertTrue(app()._text_initial_words_intend_to_trigger_interaction("ok pitxu"))

    def test_the_mishearing_of_the_name_triggers_too(self):
        self.assertTrue(app()._text_initial_words_intend_to_trigger_interaction("hey pitsu turn the light on"))

    def test_a_trigger_word_after_the_first_five_words_does_not(self):
        self.assertFalse(app()._text_initial_words_intend_to_trigger_interaction("one two three four five six hey pitxu"))

    def test_text_without_trigger_words_does_not(self):
        self.assertFalse(app()._text_initial_words_intend_to_trigger_interaction("what time is it"))

    def test_only_trigger_words(self):
        self.assertTrue(app()._text_is_only_trigger_words("Hey Pitxu"))
        self.assertTrue(app()._text_is_only_trigger_words("hey pitxu, ok pitxu"))
        self.assertTrue(app()._text_is_only_trigger_words("hey pitsu"))

    def test_trigger_words_plus_something_else_is_not_only_trigger_words(self):
        self.assertFalse(app()._text_is_only_trigger_words("hey pitxu what time is it"))

    def test_empty_text_is_not_trigger_words(self):
        self.assertFalse(app()._text_is_only_trigger_words(""))
        self.assertFalse(app()._text_is_only_trigger_words("   "))


if __name__ == "__main__":
    unittest.main()
