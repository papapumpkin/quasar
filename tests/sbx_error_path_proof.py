"""Show that the error-path tests catch the two cleanup mistakes they guard against.

Each variant is the current function with only the faulty step changed, patched in
memory. The script prints one line per run and no paths.
"""
import inspect
import io
import textwrap
import unittest
from unittest import mock

from test_sbx import Pilot, sbx_pilot, sbx_runtime


def variant(owner, function, old, new):
    """Return function recompiled with old replaced by new in its source."""
    source = textwrap.dedent(inspect.getsource(function))
    if source.count(old) != 1:
        raise SystemExit(f"{function.__qualname__} no longer contains the step this variant changes")
    namespace = {}
    exec(compile(source.replace(old, new), f"<{function.__qualname__} variant>", "exec"),
         vars(inspect.getmodule(function)), namespace)
    return mock.patch.object(owner, function.__name__, namespace[function.__name__])


VARIANTS = [
    ("status 124 or higher treated as transport failure", "test_every_guest_exit_status_is_an_outcome",
     lambda: variant(sbx_runtime.Runtime, sbx_runtime.Runtime.execute,
                     "and int(status) <= 255,", "and int(status) <= 255 and int(status) < 124,")),
    ("verifier removed by direct rm on its error path", "test_error_paths_report_the_injected_cause",
     lambda: variant(sbx_pilot, sbx_pilot.verify,
                     'runtime.discard(guest["name"], error)',
                     'code, _, _ = runtime.raw("rm", guest["name"], "--force")\n'
                     '        require(code == 0, "Docker Sandboxes management command failed")')),
    ("cleanup reads the error in flight from the interpreter", "test_error_paths_report_the_injected_cause",
     lambda: variant(sbx_runtime.Runtime, sbx_runtime.Runtime.discard,
                     "    try:\n        self.destroy(name)",
                     "    cause = cause or __import__('sys').exc_info()[1]\n"
                     "    try:\n        self.destroy(name)")),
]


def run(test):
    result = unittest.TextTestRunner(stream=io.StringIO()).run(Pilot(test))
    problems = result.failures + result.errors
    if not problems:
        return None
    lines = problems[0][1].strip().splitlines()
    return next((line for line in lines if line.startswith("AssertionError")), lines[-1])


if __name__ == "__main__":
    ok = True
    for label, test, patch in VARIANTS:
        with patch():
            caught = run(test)
        print(f"variant: {label}: {'caught' if caught else 'passed'}" + (f": {caught}" if caught else ""))
        current = run(test)
        print(f"current code: {test}: {'caught' if current else 'passed'}" + (f": {current}" if current else ""))
        ok = ok and caught is not None and current is None
    if not ok:
        raise SystemExit("the error-path tests did not catch both variants while passing the current code")
