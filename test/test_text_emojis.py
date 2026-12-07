import sys
import types
import unittest

try:
    import pyxavi  # noqa: F401
except ImportError:
    # Without the library (its dependencies) the parent class is not needed: only remove_emojis is under test.
    stub = types.ModuleType("pyxavi")
    stub.Text = type("Text", (), {})
    sys.modules["pyxavi"] = stub

from pitxu.lib.utils.text import Text  # noqa: E402


class RemoveEmojisTests(unittest.TestCase):

    def test_plain_text_is_untouched(self):
        for text in ["", "Hello, world.", "Café à la crème – 100% (ok) → next ¿qué? ñ ü ß", "A * B # 1 2 3 4 5", "Ça va? 12:30 <tag> €5 £3"]:
            self.assertEqual(Text.remove_emojis(text), text)

    def test_simple_emojis_are_removed(self):
        self.assertEqual(Text.remove_emojis("Hi 😀 there 🚀!"), "Hi  there !")
        self.assertEqual(Text.remove_emojis("☀️ sun ⭐ star ❤️ heart ✅ done"), " sun  star  heart  done")

    def test_sequences_leave_nothing_behind(self):
        for sequence in ["👨‍👩‍👧‍👦", "👍🏽", "🇪🇸", "🏴󠁧󠁢󠁥󠁮󠁧󠁿", "1️⃣", "#️⃣", "🏳️‍🌈", "👩🏽‍💻", "❤️‍🔥"]:
            self.assertEqual(Text.remove_emojis("a" + sequence + "b"), "ab", sequence)

    def test_a_digit_without_keycap_stays(self):
        self.assertEqual(Text.remove_emojis("1 and #2 and *3"), "1 and #2 and *3")

    def test_the_symbols_of_the_chatbot_are_removed(self):
        self.assertEqual(Text.remove_emojis("📆 07.12 🚨 error ⚠️ warn 🎭"), " 07.12  error  warn ")

    def test_every_emoji_of_the_emoji_library_is_removed_when_it_is_installed(self):
        try:
            import emoji
        except ImportError:
            self.skipTest("the emoji library is not installed")
        leftovers = [e for e in emoji.EMOJI_DATA if Text.remove_emojis(e) != ""]
        self.assertEqual(leftovers[:10], [], f"{len(leftovers)} emojis are not covered")


if __name__ == "__main__":
    unittest.main()
