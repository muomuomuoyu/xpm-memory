"""Private subprocess entry point for the policy-approved unittest command."""
import os
import sys

# A script launched by absolute path normally puts xpm/ ahead of the stdlib.
# Remove that entry before importing unittest, which depends on stdlib operator.
if __name__ == "__main__" and sys.path and sys.path[0] == os.path.dirname(__file__):
    sys.path.pop(0)

import json
from pathlib import Path
import unittest


class CountingResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.successes = 0

    def addSuccess(self, test):
        super().addSuccess(test)
        self.successes += 1


class CountingRunner(unittest.TextTestRunner):
    resultclass = CountingResult


def main():
    report_path = Path(sys.argv[1])
    # Match python -m unittest's project imports and test-visible argv. The
    # reporting destination is private to the wrapper, outside the test project.
    sys.path.insert(0, str(Path.cwd()))
    sys.argv = ["python -m unittest", *sys.argv[2:]]
    program = unittest.TestProgram(module=None, argv=sys.argv, testRunner=CountingRunner, exit=False)
    result = program.result
    report_path.write_text(json.dumps({
        "tests_run": result.testsRun,
        "successes": result.successes,
        "skipped": len(result.skipped),
        "expected_failures": len(result.expectedFailures),
        "successful_run": result.wasSuccessful(),
    }), encoding="utf-8")
    if result.testsRun == 0 and not result.skipped:
        return 5
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
