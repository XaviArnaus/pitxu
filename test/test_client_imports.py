import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class ClientImportsTest(unittest.TestCase):
    """
    The Client runs on a Pi Zero 2 W with ~400 MB usable: it must not load the libraries that only Main uses.
    It is checked in a fresh interpreter, as the modules of this very test process are not the ones of the Client.
    """

    HEAVY_MODULES = ["google.genai", "piper", "onnxruntime", "faster_whisper"]

    def _loaded_after_importing_client(self) -> list[str]:
        code = (
            "import sys, pitxu.main_client; "
            f"print(','.join(m for m in {self.HEAVY_MODULES!r} if m in sys.modules))"
        )
        result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=120)
        if result.returncode != 0:
            if "ModuleNotFoundError" in result.stderr or "ImportError" in result.stderr:
                self.skipTest("The Client can not be imported here (dependencies missing): " + result.stderr.strip().splitlines()[-1])
            self.fail(result.stderr)
        # The last line is the report, empty when nothing heavy was loaded (the libraries may print warnings before it).
        lines = result.stdout.splitlines()
        return [m for m in (lines[-1] if lines else "").split(",") if m]

    def test_client_does_not_load_the_main_only_libraries(self):
        self.assertEqual([], self._loaded_after_importing_client())

    def test_main_can_still_import_the_gemini_chatbot(self):
        code = "from pitxu.lib.chatbot.gemini_chatbot import GeminiChatbot; print(GeminiChatbot.__name__)"
        result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=120)
        if result.returncode != 0 and ("ModuleNotFoundError" in result.stderr or "ImportError" in result.stderr):
            self.skipTest("Dependencies missing here")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("GeminiChatbot", result.stdout.strip())


if __name__ == "__main__":
    unittest.main()
