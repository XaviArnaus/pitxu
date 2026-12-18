"""The guard that refuses to start with a library older than what the application needs."""
import importlib.metadata
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import *  # noqa: F401,F403

from pitxu.lib.utils import requirements_guard as guard


def versions(**installed):
    def version_of(library):
        if library not in installed:
            raise importlib.metadata.PackageNotFoundError(library)
        return installed[library]
    return version_of


class VersionTests(unittest.TestCase):

    def test_the_numbers_are_compared_as_numbers_and_not_as_text(self):
        self.assertTrue(guard.is_older("1.3.1", "1.4.0"))
        self.assertTrue(guard.is_older("0.9.9", "1.0.0"))
        self.assertTrue(guard.is_older("1.9.0", "1.10.0"))
        self.assertFalse(guard.is_older("1.4.0", "1.4.0"))
        self.assertFalse(guard.is_older("1.4.1", "1.4.0"))
        self.assertFalse(guard.is_older("2.0.0", "1.4.0"))
        self.assertFalse(guard.is_older("1.10.0", "1.9.0"))

    def test_the_zeros_that_do_not_count(self):
        self.assertFalse(guard.is_older("1.4", "1.4.0"))
        self.assertFalse(guard.is_older("1.4.0.0", "1.4"))
        self.assertTrue(guard.is_older("1.3", "1.4.0"))

    def test_what_follows_the_numbers_is_ignored(self):
        self.assertEqual(guard.parse_version("1.4.0rc1"), (1, 4, 0))
        self.assertEqual(guard.parse_version("1.4.0.dev3"), (1, 4, 0))
        self.assertEqual(guard.parse_version("1.4.0+local"), (1, 4, 0))
        self.assertFalse(guard.is_older("1.4.0rc1", "1.4.0"))


class ProblemsTests(unittest.TestCase):

    def test_nothing_is_wrong_with_the_right_versions(self):
        self.assertEqual(guard.find_problems({"pyxavi": "1.4.0"}, versions(pyxavi="1.4.0")), [])
        self.assertEqual(guard.find_problems({"pyxavi": "1.4.0"}, versions(pyxavi="1.5.2")), [])

    def test_an_old_version_is_told_with_both_versions(self):
        problems = guard.find_problems({"pyxavi": "1.4.0"}, versions(pyxavi="1.3.1"))
        self.assertEqual(len(problems), 1)
        self.assertIn("pyxavi 1.3.1", problems[0])
        self.assertIn("1.4.0", problems[0])

    def test_a_missing_library_is_told(self):
        problems = guard.find_problems({"pyxavi": "1.4.0"}, versions())
        self.assertEqual(len(problems), 1)
        self.assertIn("not installed", problems[0])

    def test_every_problem_is_told(self):
        problems = guard.find_problems({"a": "2.0", "b": "1.0", "c": "1.0"}, versions(a="1.0", b="1.0"))
        self.assertEqual(len(problems), 2)


class EnsureTests(unittest.TestCase):

    def run_guard(self, installed, environment=None):
        written, exits = [], []
        result = guard.ensure_requirements({"pyxavi": "1.4.0"}, versions(**installed), environment=environment or {},
                                           write=written.append, exit_function=exits.append)
        return result, "\n".join(written), exits

    def test_it_lets_the_application_start_when_all_is_right(self):
        result, text, exits = self.run_guard({"pyxavi": "1.4.0"})
        self.assertTrue(result)
        self.assertEqual((text, exits), ("", []))

    def test_it_stops_the_application_and_tells_what_to_do(self):
        result, text, exits = self.run_guard({"pyxavi": "1.3.1"})
        self.assertFalse(result)
        self.assertEqual(exits, [2])
        self.assertIn("pyxavi 1.3.1", text)
        self.assertIn("poetry install", text)
        self.assertIn(guard.SKIP_ENVIRONMENT_VARIABLE, text)

    def test_it_can_be_skipped_on_purpose(self):
        result, text, exits = self.run_guard({"pyxavi": "1.0.0"}, {guard.SKIP_ENVIRONMENT_VARIABLE: "1"})
        self.assertTrue(result)
        self.assertEqual((text, exits), ("", []))

    def test_only_a_one_skips_it(self):
        for value in ("0", "", "true"):
            _, _, exits = self.run_guard({"pyxavi": "1.0.0"}, {guard.SKIP_ENVIRONMENT_VARIABLE: value})
            self.assertEqual(exits, [2], value)


class ProjectTests(unittest.TestCase):

    def test_the_minimums_are_the_ones_of_pyproject(self):
        pyproject = read_file(os.path.join(REPO, "pyproject.toml"))
        for library, minimum in guard.MINIMUM_VERSIONS.items():
            match = re.search(rf'^{library}\s*=\s*"\^?([\d.]+)"', pyproject, re.MULTILINE)
            self.assertIsNotNone(match, f"{library} is not in pyproject.toml")
            self.assertEqual(match.group(1), minimum, f"{library}: the guard and pyproject.toml disagree")

    def test_the_runner_checks_before_anything_else(self):
        source = read_file(os.path.join(REPO, "runner.py"))
        part = source[source.index("def initialize()"):]
        self.assertLess(part.index("ensure_requirements()"), part.index("load_environment()"))
        self.assertLess(part.index("ensure_requirements()"), part.index("ConfigLoader.load_config_files()"))


if __name__ == "__main__":
    unittest.main()
