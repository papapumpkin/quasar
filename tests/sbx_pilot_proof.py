"""Emit only fixed scenario labels after the pilot regressions pass."""
import io
import unittest

from test_sbx import Pilot


SCENARIOS = 36


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(Pilot)
    labels = [test._testMethodName.removeprefix("test_").replace("_", "-") for test in suite]
    result = unittest.TextTestRunner(stream=io.StringIO()).run(suite)
    if len(labels) != SCENARIOS or not result.wasSuccessful() or result.testsRun != len(labels):
        raise SystemExit("isolated regression scenarios failed")
    for label in labels:
        print(f"{label} pass")
