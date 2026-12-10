"""
Refuses to start with the wrong version of a library that the application depends on for its behaviour.

Why: `git pull` brings the new code, but the libraries only change with `poetry install`. Forgetting it is silent: the
application starts, and misbehaves in ways that are hard to trace (pyxavi before 1.4.0 shared ONE dict between all the
`Dictionary()` without content, so the components of the display process read each other's params: the idle screen did
not show what it had to).

The minimums are the ones of `pyproject.toml` (a test keeps them together). Not for the whole lock file: only the libraries
whose old versions change what the application does without failing.
"""
from __future__ import annotations

import importlib.metadata
import os
import re
import sys

# Library name -> the minimum version that the application needs.
MINIMUM_VERSIONS: dict[str, str] = {
    "pyxavi": "1.4.0",
}

# To start anyway, knowing it (for a development machine).
SKIP_ENVIRONMENT_VARIABLE = "PITXU_SKIP_REQUIREMENTS_CHECK"


def parse_version(version: str) -> tuple[int, ...]:
    """ `1.4.0` -> (1, 4, 0). What comes after the numbers (rc1, .dev0, +local) is ignored. """
    numbers = []
    for part in version.strip().split("."):
        match = re.match(r"\d+", part)
        if match is None:
            break
        numbers.append(int(match.group()))
    return tuple(numbers)


def is_older(installed: str, minimum: str) -> bool:
    """ Without the zeros that do not count: (1, 4) is the same as (1, 4, 0). """
    a, b = list(parse_version(installed)), list(parse_version(minimum))
    length = max(len(a), len(b))
    a += [0] * (length - len(a))
    b += [0] * (length - len(b))
    return a < b


def find_problems(minimums: dict[str, str] = None, version_of: callable = None) -> list[str]:
    """
    What is wrong with the installed libraries, one text for each. Empty if everything is right.

    Args:
        minimums: library -> minimum version. The application's by default.
        version_of: Gives the installed version of a library (raises `PackageNotFoundError` if it is not).
    """
    minimums = MINIMUM_VERSIONS if minimums is None else minimums
    version_of = version_of or importlib.metadata.version
    problems = []
    for library, minimum in minimums.items():
        try:
            installed = version_of(library)
        except importlib.metadata.PackageNotFoundError:
            problems.append(f"{library} is not installed (it needs {minimum} or newer).")
            continue
        if is_older(installed, minimum):
            problems.append(f"{library} {installed} is installed and it needs {minimum} or newer.")
    return problems


def ensure_requirements(minimums: dict[str, str] = None, version_of: callable = None, environment: dict = None,
                        write: callable = None, exit_function: callable = None) -> bool:
    """
    Stops the application with a clear message if a library is older than what it needs. Returns True if all is right
    (or the check was skipped on purpose).
    """
    environment = os.environ if environment is None else environment
    if environment.get(SKIP_ENVIRONMENT_VARIABLE) == "1":
        return True

    problems = find_problems(minimums, version_of)
    if not problems:
        return True

    write = write or (lambda text: print(text, file=sys.stderr))
    exit_function = exit_function or sys.exit
    write("\n🛑 The libraries are not the ones that this version of Pitxu needs:")
    for problem in problems:
        write(f"   - {problem}")
    write("   Run `poetry install` in the repository and start again "
          f"(to start anyway, knowing the risk: {SKIP_ENVIRONMENT_VARIABLE}=1).\n")
    exit_function(2)
    return False
