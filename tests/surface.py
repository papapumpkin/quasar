#!/usr/bin/env python3
"""Snapshot what callers can observe of the two CLIs and the test suite, and compare two trees.

    python3 tests/surface.py snapshot <root>
    python3 tests/surface.py compare <before-root> <after-root>
    python3 tests/surface.py split <old.py> <new.py>...

snapshot prints, for the checkout at <root>, the `--help` output and exit status
of every command path of scripts/quasar.py and scripts/skilleval.py (found by
reading each usage line's subcommand group, `{a,b,...} ...`, recursively), then
`## tests` and the sorted ids of every test and test class the suite would run
from <root>/tests, then `## assertions <N>`: the number of `assert` statements
and calls of functions named assert* in <root>/tests/**/*.py. Every child runs
with sys.executable from <root>, a terminal so wide that nothing wraps, no
PYTHON* or QUASAR_* variables and a temporary QUASAR_HOME, and the paths of
<root> and of that QUASAR_HOME are replaced with `<root>` and `<quasar home>`,
so two folders holding the same code give the same snapshot. When any
part fails (a `--help` that exits nonzero or times out, a test module that
doesn't import, no commands or no tests found), it exits 1 and prints no
`## assertions` line.

compare snapshots both trees and passes, printing `surface pass` last, when the
help commands and their output are identical, every test id of before is in
after, and after has at least as many assertions. Otherwise it prints the
differences and exits 1.

split checks that every top-level name the old file defines is defined at top
level in exactly one of the new files, and reports which definitions are
identical after normalization (attribute accesses on a plain name reduced to
the attribute, so `self.cache.get` becomes `cache.get`; docstrings dropped).
Only statements directly in the module body count: a definition inside a
top-level `if` or `try` is not checked. Only missing or duplicated names fail
it.
"""
import argparse
import ast
import concurrent.futures
import copy
import difflib
import json
import os
import re
import subprocess
import sys
import tempfile

SCRIPTS = ("quasar.py", "skilleval.py")
# Wide enough that argparse never wraps a line, so a path in a help text stays
# whole and is replaced with <root> however long the folder's name is.
COLUMNS = "10000"
HELP_TIMEOUT = 120
DISCOVER_TIMEOUT = 600
MAX_DEPTH = 5
DIFF_LINES = 140
SPLIT_LISTED = 40
UNSET = {"NO_COLOR", "FORCE_COLOR", "CLICOLOR", "CLICOLOR_FORCE", "LINES"}
# A subparsers group prints as `{a,b} ...` in a usage line; choices of options
# and positionals print as `{a,b}`, or `[{a,b} ...]` when repeated.
SUBCOMMANDS = re.compile(r"(?<!\[)\{([^{}\s]+)\} \.\.\.(?=\s|$)")

DISCOVER = r"""
import json, sys, unittest
tests_dir, out = sys.argv[1], sys.argv[2]

def flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item

tests, classes, failed = set(), set(), []
for test in flatten(unittest.TestLoader().discover(tests_dir, top_level_dir=tests_dir)):
    if type(test).__name__ == "_FailedTest":
        # The exception's text is the whole traceback; its last line names the error.
        lines = str(getattr(test, "_exception", "")).strip().splitlines() or ["no error text"]
        failed.append(f"{test._testMethodName}: {lines[-1]}")
    elif isinstance(test, unittest.TestCase):
        test_id = unittest.TestCase.id(test)
        tests.add(test_id)
        classes.add(test_id.rsplit(".", 1)[0])
    else:
        tests.add(test.id())
with open(out, "w") as f:
    json.dump({"tests": sorted(tests), "classes": sorted(classes), "failed": failed}, f)
"""


def child_env(home):
    """The environment every child runs with: nothing that changes formatting
    or points at the user's state."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "QUASAR_")) and k not in UNSET}
    env.update(COLUMNS=COLUMNS, TERM="dumb", QUASAR_HOME=home)
    return env


class Snapshot:
    """The observable surface of one tree, and what went wrong taking it."""

    def __init__(self, root):
        self.root = os.path.abspath(root)
        self.home = None
        self.help = {}          # header -> block (output and exit status)
        self.tests, self.classes = [], []
        self.assertions = None
        self.errors = []

    @property
    def ok(self):
        return not self.errors

    @property
    def ids(self):
        return sorted(set(self.tests) | set(self.classes))

    def scrub(self, text):
        names = {}
        for path, name in ((self.root, "<root>"), (self.home, "<quasar home>")):
            if path:
                names.update({path: name, os.path.realpath(path): name})
        for path in sorted(names, key=len, reverse=True):
            text = text.replace(path, names[path])
        return text

    def text(self):
        lines = []
        for header, block in self.help.items():
            lines += [header, block]
        if self.tests:
            lines += ["## tests", *self.ids]
        if self.ok:
            lines.append(f"## assertions {self.assertions}")
        return "\n".join(lines) + "\n"


def take(root):
    """Snapshot the tree at root."""
    snap = Snapshot(root)
    if not os.path.isdir(snap.root):
        snap.errors.append(f"{root}: not a folder")
        return snap
    with tempfile.TemporaryDirectory(prefix="quasar-surface-") as home:
        snap.home = home
        env = child_env(home)
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            tests = pool.submit(discover, snap, env, home)
            take_help(snap, env, pool)
            tests.result()
    count_assertions(snap)
    if not snap.help:
        snap.errors.append("no help commands found")
    if not snap.tests:
        snap.errors.append("no tests found")
    return snap


def take_help(snap, env, pool):
    """Run --help for every command path of both scripts, level by level, and
    keep the blocks in order: each script, then its subcommands depth first."""
    outputs, children = {}, {}
    level = [(script, ()) for script in SCRIPTS]
    while level:
        results = pool.map(lambda key: (key, run_help(snap, env, *key)), level)
        level = []
        for key, (block, usage) in results:
            outputs[key] = block
            children[key] = []
            if usage is not None and len(key[1]) < MAX_DEPTH:
                children[key] = [(key[0], key[1] + (name,)) for name in subcommands(usage)]
                level += children[key]

    def walk(key):
        script, path = key
        snap.help[" ".join(["## help", f"scripts/{script}", *path])] = outputs[key]
        for child in children[key]:
            walk(child)

    for script in SCRIPTS:
        walk((script, ()))


def run_help(snap, env, script, path):
    """The block for one command, and its output when the command succeeded."""
    argv = [sys.executable, os.path.join(snap.root, "scripts", script), *path, "--help"]
    name = " ".join([f"scripts/{script}", *path])
    try:
        proc = subprocess.run(argv, cwd=snap.root, env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=HELP_TIMEOUT)
    except subprocess.TimeoutExpired:
        snap.errors.append(f"{name} --help: timed out after {HELP_TIMEOUT}s")
        return f"timed out after {HELP_TIMEOUT}s", None
    out = snap.scrub(proc.stdout.decode("utf-8", "backslashreplace"))
    err = snap.scrub(proc.stderr.decode("utf-8", "backslashreplace"))
    block = as_lines(out) + (f"stderr:\n{as_lines(err)}" if err else "") + f"exit status {proc.returncode}"
    if proc.returncode != 0:
        tail = err.splitlines()[-1:] or ["no output on stderr"]
        snap.errors.append(f"{name} --help: exit status {proc.returncode}: {tail[0]}")
        return block, None
    return block, out


def as_lines(text):
    """text as whole lines, with a missing final newline marked, so the block
    tells every output apart."""
    if not text or text.endswith("\n"):
        return text
    return text + "\n(no newline at end of output)\n"


def subcommands(help_text):
    """The subcommand names in a help text's usage line, in the order printed."""
    usage = help_text.split("\n\n", 1)[0]
    if not usage.startswith("usage:"):
        return []
    names = []
    for group in SUBCOMMANDS.findall(" ".join(usage.split())):
        names += [name for name in group.split(",") if name not in names]
    return names


def discover(snap, env, scratch):
    """Fill in the tree's test and class ids, discovered by a child run from the
    tree so its own modules are the ones imported."""
    tests_dir = os.path.join(snap.root, "tests")
    out = os.path.join(scratch, "tests.json")
    log = os.path.join(scratch, "discover.log")
    try:
        with open(log, "wb") as f:
            proc = subprocess.run([sys.executable, "-c", DISCOVER, tests_dir, out], cwd=snap.root,
                                  env=env, stdin=subprocess.DEVNULL, stdout=f, stderr=f,
                                  timeout=DISCOVER_TIMEOUT)
    except subprocess.TimeoutExpired:
        snap.errors.append(f"test discovery: timed out after {DISCOVER_TIMEOUT}s")
        return
    if proc.returncode != 0 or not os.path.exists(out):
        with open(log, encoding="utf-8", errors="backslashreplace") as f:
            tail = snap.scrub(f.read()).strip().splitlines()[-3:]
        snap.errors.append(f"test discovery: exit status {proc.returncode}: " + " | ".join(tail))
        return
    with open(out) as f:
        found = json.load(f)
    for failure in found["failed"]:
        snap.errors.append(f"test discovery: a test module failed to import: {snap.scrub(failure)}")
    snap.tests, snap.classes = found["tests"], found["classes"]


def count_assertions(snap):
    """Count assert statements and calls of assert* functions under tests/."""
    total = 0
    tests_dir = os.path.join(snap.root, "tests")
    for folder, dirs, files in os.walk(tests_dir):
        dirs.sort()
        for name in sorted(files):
            if not name.endswith(".py"):
                continue
            path = os.path.join(folder, name)
            try:
                with open(path, "rb") as f:
                    tree = ast.parse(f.read(), filename=path)
            except (SyntaxError, ValueError) as e:
                snap.errors.append(f"{snap.scrub(path)}: can't parse: {e}")
                continue
            total += sum(1 for node in ast.walk(tree) if is_assertion(node))
    snap.assertions = total


def is_assertion(node):
    if isinstance(node, ast.Assert):
        return True
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
    return name.startswith("assert")


def cmd_snapshot(args):
    snap = take(args.root)
    sys.stdout.write(snap.text())
    for error in sorted(snap.errors):
        print(f"surface: {error}", file=sys.stderr)
    return 0 if snap.ok else 1


def cmd_compare(args):
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        before, after = pool.map(take, [args.before, args.after])
    lines = []
    for label, snap in (("before", before), ("after", after)):
        lines += [f"{label} snapshot failed: {error}" for error in sorted(snap.errors)]
    if not before.help:
        lines.append("before has no help commands: nothing to compare")
    if not before.ids:
        lines.append("before has no test ids: nothing to compare")

    common = [h for h in before.help if h in after.help]
    lines += [f"help command removed: {h[len('## help '):]}" for h in before.help if h not in after.help]
    lines += [f"help command added: {h[len('## help '):]}" for h in after.help if h not in before.help]
    for header in common:
        if before.help[header] != after.help[header]:
            name = header[len("## help "):]
            lines += difflib.unified_diff(before.help[header].splitlines(), after.help[header].splitlines(),
                                          f"before: {name}", f"after: {name}", n=2, lineterm="")
    after_ids = set(after.ids)
    missing = [i for i in before.ids if i not in after_ids]
    lines += [f"test missing: {i}" for i in missing]
    if before.assertions is not None and after.assertions is not None and after.assertions < before.assertions:
        lines.append(f"assertions dropped: before {before.assertions}, after {after.assertions}")

    passed = not lines
    lines = [line for entry in lines for line in entry.splitlines()]
    if len(lines) > DIFF_LINES:
        lines = lines[:DIFF_LINES - 1] + [f"... {len(lines) - DIFF_LINES + 1} more lines"]
    lines += [
        f"help commands compared: {len(common)} (before {len(before.help)}, after {len(after.help)})",
        f"tests: before {len(before.tests)} in {len(before.classes)} classes,"
        f" after {len(after.tests)} in {len(after.classes)} classes, missing ids {len(missing)}",
        f"assertions: before {before.assertions}, after {after.assertions}",
    ]
    if passed:
        lines.append("surface pass")
    print("\n".join(lines))
    return 0 if passed else 1


def top_level_definitions(tree):
    """name -> the module-level statements that define it."""
    defs = {}
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names = [stmt.name]
        elif isinstance(stmt, ast.Assign):
            names = [n for target in stmt.targets for n in target_names(target)]
        elif isinstance(stmt, ast.AnnAssign):
            names = target_names(stmt.target)
        else:
            continue
        for name in names:
            defs.setdefault(name, []).append(stmt)
    return defs


def target_names(target):
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        return [n for element in target.elts for n in target_names(element)]
    if isinstance(target, ast.Starred):
        return target_names(target.value)
    return []


class Normalize(ast.NodeTransformer):
    """Reduce `module.name` and `self.name` to `name`, and drop docstrings, so a
    definition moved unchanged apart from how it reaches its neighbours dumps the
    same."""

    def visit_Attribute(self, node):
        if isinstance(node.value, ast.Name):
            return ast.Name(id=node.attr, ctx=node.ctx)
        self.generic_visit(node)
        return node

    def drop_docstring(self, node):
        body = node.body
        if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                and isinstance(body[0].value.value, str):
            node.body = body[1:]
        self.generic_visit(node)
        return node

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = drop_docstring


def normalized(stmts):
    return [ast.dump(Normalize().visit(copy.deepcopy(stmt))) for stmt in stmts]


def parse_file(path):
    with open(path, "rb") as f:
        return ast.parse(f.read(), filename=path)


def cmd_split(args):
    try:
        old = top_level_definitions(parse_file(args.old))
        new = {path: top_level_definitions(parse_file(path)) for path in args.new}
    except (OSError, SyntaxError, ValueError) as e:
        print(f"split: {e}")
        return 1
    problems, same, differ = [], 0, []
    for name in sorted(old):
        homes = [path for path in args.new if name in new[path]]
        if not homes:
            problems.append(f"missing: {name} is defined in none of the new files")
        elif len(homes) > 1:
            problems.append(f"duplicated: {name} is defined in {', '.join(homes)}")
        elif normalized(old[name]) == normalized(new[homes[0]][name]):
            same += 1
        else:
            differ.append(name)
    for line in problems:
        print(line)
    if differ:
        listed = ", ".join(differ[:SPLIT_LISTED])
        more = f" and {len(differ) - SPLIT_LISTED} more" if len(differ) > SPLIT_LISTED else ""
        print(f"differ from the old definition: {listed}{more}")
    print(f"{len(old)} names checked: {same} identical, {len(differ)} differ, {len(problems)} missing or duplicated")
    if problems:
        return 1
    print("split pass")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("snapshot", help="print the surface of the tree at root")
    p.add_argument("root")
    p.set_defaults(func=cmd_snapshot)
    p = sub.add_parser("compare", help="fail when after lost any of before's surface")
    p.add_argument("before")
    p.add_argument("after")
    p.set_defaults(func=cmd_compare)
    p = sub.add_parser("split", help="check that new files define every name an old file defined")
    p.add_argument("old")
    p.add_argument("new", nargs="+")
    p.set_defaults(func=cmd_split)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
