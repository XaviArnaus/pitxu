"""An answer that is only a `[content: ...]` tag is a mistake of the chatbot: it is the same as no answer (no hardware, no model)."""
import logging
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403
from pitxu.lib.utils.text import Text


class Obj:
    def __init__(self, **kw): self.__dict__.update(kw)


def parse_error(text):
    Holder = methods_of("pitxu/lib/objects/chatbot_response.py", ["parse_error"],
                        {"GenerateContentResponse": object, "FinishReason": object, "FunctionCallHistory": object,
                         "Text": Text, "logging": logging})
    return Holder.parse_error(Obj(text=text, candidates=[Obj(finish_reason="STOP")]))


class IsWrappedAnswerTests(unittest.TestCase):

    def test_the_whole_answer_in_a_content_tag_is_wrapped(self):
        self.assertTrue(Text.is_wrapped_answer("[content: L'Xavi ha comentat que el reconeixement és millor.]"))

    def test_other_keys_and_languages_are_wrapped_too(self):
        for key in ("answer", "resposta", "respuesta", "text", "summary"):
            self.assertTrue(Text.is_wrapped_answer(f"[{key}: hola]"), key)

    def test_a_valid_emotion_tag_in_front_is_ignored(self):
        self.assertTrue(Text.is_wrapped_answer("[emotion: none]\n[content: hola]"))

    def test_a_multiline_wrapper_is_wrapped(self):
        self.assertTrue(Text.is_wrapped_answer("[content: una línia\nuna altra]"))

    def test_a_normal_answer_is_not(self):
        self.assertFalse(Text.is_wrapped_answer("Hola, com estàs?"))
        self.assertFalse(Text.is_wrapped_answer("[emotion: happy]\nHola, com estàs?"))
        self.assertFalse(Text.is_wrapped_answer("[emotion: happy]"))

    def test_brackets_that_are_only_part_of_the_answer_are_not(self):
        self.assertFalse(Text.is_wrapped_answer("[content: hola] i adéu"))
        self.assertFalse(Text.is_wrapped_answer("[nota: a] i [nota: b]"))
        self.assertFalse(Text.is_wrapped_answer("Aquí tens [content: hola]"))
        self.assertFalse(Text.is_wrapped_answer("[un enllaç](https://exemple.cat)"))

    def test_not_a_string_is_not(self):
        self.assertFalse(Text.is_wrapped_answer(None))
        self.assertFalse(Text.is_wrapped_answer(""))


class StripStrayTagsTests(unittest.TestCase):

    def test_the_tag_in_front_is_taken_out_and_the_answer_stays(self):
        self.assertEqual(Text.strip_stray_tags("[content: The user set the microphone volume of the main device to 0%.] Done."), "Done.")

    def test_several_tags_in_front_are_all_taken_out(self):
        self.assertEqual(Text.strip_stray_tags("[context: a] [content: b]\nHola!"), "Hola!")

    def test_a_valid_emotion_tag_is_not_a_stray_one(self):
        self.assertEqual(Text.strip_stray_tags("[emotion: happy]\nHola!"), "[emotion: happy]\nHola!")

    def test_brackets_inside_the_answer_stay(self):
        for text in ("Hola [content: a] adéu", "Aquí tens [un enllaç](https://exemple.cat) i res més", "Res a treure."):
            self.assertEqual(Text.strip_stray_tags(text), text)

    def test_nested_brackets_inside_the_tag_do_not_end_it_early(self):
        self.assertEqual(Text.strip_stray_tags("[content: a [b] c] Fet."), "Fet.")

    def test_a_tag_that_never_closes_is_left_alone(self):
        self.assertEqual(Text.strip_stray_tags("[content: no closing bracket"), "[content: no closing bracket")

    def test_when_the_tag_is_all_there_is_the_text_comes_back_as_it_was(self):
        self.assertEqual(Text.strip_stray_tags("[content: només això]"), "[content: només això]")

    def test_not_a_string_comes_back_as_it_was(self):
        self.assertIsNone(Text.strip_stray_tags(None))

    def test_the_response_uses_it_after_the_emotion_tag(self):
        source = read_file(os.path.join(REPO, "pitxu/lib/objects/chatbot_response.py"))
        self.assertLess(source.index("Text.extract_emotion_tag(self.text)"), source.index("Text.strip_stray_tags(self.text)"))


class DeviceContextTests(unittest.TestCase):

    def test_the_context_line_has_no_square_brackets_to_be_copied(self):
        source = read_file(os.path.join(REPO, "pitxu/main.py"))
        body = source[source.index("def _device_context("):source.index("def _device_label(")]
        code = body.split('"""')[2]  # what is after the docstring, that tells about the old brackets
        self.assertEqual(code.count("(System note"), 2)
        self.assertNotIn("[Context", code)
        self.assertNotIn("]\\n", code)


class ParseErrorTests(unittest.TestCase):

    def test_a_wrapped_answer_is_an_error_like_no_answer(self):
        self.assertEqual(parse_error("[content: L'Xavi ha comentat alguna cosa.]"), "STOP")

    def test_a_normal_answer_is_not_an_error(self):
        self.assertIsNone(parse_error("[emotion: none]\nHola!"))

    def test_the_retry_and_the_fallback_are_the_ones_of_an_empty_answer(self):
        source = read_file(os.path.join(REPO, "pitxu/lib/chatbot/gemini_chatbot.py"))
        self.assertIn('if outcome.error == "STOP":', source)
        self.assertIn('language.empty_answer.', source)


if __name__ == "__main__":
    unittest.main()
