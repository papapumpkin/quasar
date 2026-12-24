"""Tests for the scripts/quasar_core package and the three entry scripts over it.

They look only through subprocesses of the entry scripts, the files on disk and the
package's documented start-up functions, so splitting a module keeps them valid.
Run: python3 tests/run.py -v test_package"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

from quasar_core import codex_agents  # noqa: E402
from quasar_core import judge_replay  # noqa: E402
from quasar_core import ledger  # noqa: E402
from quasar_core import sbx_session  # noqa: E402

ENTRY_SCRIPTS = ("scripts/quasar.py", "scripts/guard.py", "scripts/skilleval.py")
# The modules that lived directly in scripts/ before the package, and what the package holds now.
MOVED = {"audit", "check_lint", "codex_agents", "dream_signals", "experiment", "guard", "judge",
         "judge_replay", "judge_setup", "ledger", "lessons", "quasar", "sbx_git", "sbx_pilot",
         "sbx_runtime", "sbx_session", "scheduler", "skilleval", "view"}
MOVED |= {p.stem for p in (SCRIPTS / "quasar_core").glob("*.py") if p.stem != "__init__"}
# Loaded only on first use: neither --help nor a core command may import them.
LAZY = ("audit", "check_lint", "codex_agents", "dream_signals", "experiment", "judge", "judge_replay",
        "judge_setup", "ledger", "lessons", "sbx_git", "sbx_pilot", "sbx_runtime", "sbx_session",
        "scheduler", "skilleval", "studio", "view")
DOC_PATH = re.compile(r"scripts/[A-Za-z0-9_./-]+\.(?:py|html|json)")

# Runs an entry script as `python3 <path> <args>` would, then writes its exit status
# and every module it loaded to the first argument.
LOADED_PROBE = r"""
import json, runpy, sys
out, path, *args = sys.argv[1:]
sys.argv = [path, *args]
code = 0
try:
    runpy.run_path(path, run_name="__main__")
except SystemExit as e:
    code = e.code
with open(out, "w") as f:
    json.dump({"code": code, "modules": sorted(sys.modules)}, f)
"""

# Planted where a program runs: importing either leaves a marker and fails loudly.
PLANTED = 'open({marker!r}, "a").write({name!r} + "\\n")\nraise RuntimeError("planted {name} imported")\n'


def imported_modules(tree: ast.AST) -> set[str]:
    """The quasar_core modules a module imports, in any form and anywhere in it:
    `from quasar_core import m`, `import quasar_core.m` and `from quasar_core.m import x`."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and not node.level and node.module == "quasar_core":
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and not node.level and (node.module or "").startswith("quasar_core."):
            found.add(node.module.split(".")[1])
        elif isinstance(node, ast.Import):
            found |= {alias.name.split(".")[1] for alias in node.names if alias.name.startswith("quasar_core.")}
    return found


def layering_problems(sources: dict[str, str]) -> list[str]:
    """Base modules (no top-level cmd_* function, other than cli) that import a command module
    or cli. `sources` maps a module name to its source. skilleval is a separate CLI with its own
    cmd_* functions, so it is ignored both as importer and as imported."""
    trees = {name: ast.parse(text) for name, text in sources.items() if name != "skilleval"}
    commands = {name for name, tree in trees.items()
                if any(isinstance(n, ast.FunctionDef) and n.name.startswith("cmd_") for n in tree.body)}
    upper = commands | {"cli"}
    return [f"{name} imports {other}" for name, tree in sorted(trees.items()) if name not in upper
            for other in sorted(imported_modules(tree) & upper)]


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.repo = self.base / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True, capture_output=True,
                       stdin=subprocess.DEVNULL, timeout=60)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("QUASAR_", "CODEX_"))}
        self.env.update(HOME=str(self.base / "home"), QUASAR_HOME=str(self.base / "state"),
                        GIT_CEILING_DIRECTORIES=str(self.base))

    def run_entry(self, script: str, *args, cwd=None, env=None, code=0) -> subprocess.CompletedProcess:
        proc = subprocess.run([sys.executable, str(ROOT / script), *args], cwd=cwd or self.repo,
                              env=env or self.env, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        return proc

    def planted_folder(self) -> tuple[Path, Path]:
        """A working directory holding a json.py and a quasar_core package that must not be imported."""
        folder = self.base / "workspace"
        marker = self.base / "imported.txt"
        (folder / "quasar_core").mkdir(parents=True)
        (folder / "json.py").write_text(PLANTED.format(marker=str(marker), name="json"))
        (folder / "quasar_core" / "__init__.py").write_text(PLANTED.format(marker=str(marker), name="quasar_core"))
        probe = subprocess.run([sys.executable, "-c", "import json"], cwd=folder, capture_output=True,
                               text=True, stdin=subprocess.DEVNULL, timeout=60)
        self.assertIn("planted json imported", probe.stderr)
        self.assertEqual(marker.read_text(), "json\n", "the planted json.py is imported from this folder")
        marker.unlink()
        return folder, marker

    def test_plugin_roots_are_the_repository_root(self):
        self.assertTrue((ROOT / ".claude-plugin").is_dir())
        self.assertEqual(ledger.PLUGIN_ROOT, ROOT)
        self.assertEqual(codex_agents.PLUGIN_ROOT, ROOT)

    def test_help_and_core_commands_leave_lazy_modules_unloaded(self):
        for args in (["--help"], ["list"]):
            with self.subTest(args=args):
                out = self.base / "loaded.json"
                proc = subprocess.run([sys.executable, "-c", LOADED_PROBE, str(out),
                                       str(SCRIPTS / "quasar.py"), *args], cwd=self.repo, env=self.env,
                                      capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                loaded = json.loads(out.read_text())
                self.assertEqual(loaded["code"], 0, proc.stdout + proc.stderr)
                modules = loaded["modules"]
                self.assertTrue(any(m.startswith("quasar_core.") for m in modules), modules)
                for lazy in LAZY:
                    name = f"quasar_core.{lazy}"
                    self.assertEqual([m for m in modules if m == name or m.startswith(name + ".")], [],
                                     f"{' '.join(args)} imported {name}")

    def test_judge_replay_worker_imports_nothing_from_its_working_directory(self):
        folder, marker = self.planted_folder()
        proc = subprocess.run(judge_replay.worker_command(), cwd=folder, env=self.env, input="not json",
                              capture_output=True, text=True, timeout=60)
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotIn("ImportError", proc.stderr)
        self.assertNotIn("ModuleNotFoundError", proc.stderr)
        self.assertNotIn("planted", proc.stderr)
        self.assertIn("judge_replay.py", proc.stderr)
        self.assertIn("JSONDecodeError", proc.stderr)
        self.assertFalse(marker.exists(), marker.read_text() if marker.exists() else "")

    def test_broker_command_runs_the_broker_and_imports_nothing_from_its_working_directory(self):
        folder, marker = self.planted_folder()
        flags = sbx_session.broker_config("missing", "build", str(folder))
        self.assertEqual(flags[0::2], ["-c", "-c"])
        settings = dict(flag.split("=", 1) for flag in flags[1::2])
        self.assertEqual(sorted(settings), ["mcp_servers.broker.args", "mcp_servers.broker.command"])
        command = json.loads(settings["mcp_servers.broker.command"])
        args = json.loads(settings["mcp_servers.broker.args"])
        self.assertEqual(command, sys.executable)
        # The folder is no repository, so there is no nebula `missing` for the broker to serve.
        proc = subprocess.run([command, *args], cwd=folder, env=self.env, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertTrue(proc.stderr.startswith("isolated session blocked: "), proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertFalse(marker.exists(), marker.read_text() if marker.exists() else "")

    def test_codex_preflight_names_the_entry_script(self):
        env = {**self.env, "CODEX_HOME": str(self.base / "codex-home")}
        proc = self.run_entry("scripts/quasar.py", "codex-preflight", env=env, code=1)
        named = re.findall(r'^Run python3 "(.+)" codex-agents and restart Codex\.$', proc.stdout, re.M)
        self.assertEqual(named, [str((SCRIPTS / "quasar.py").resolve())], proc.stdout)
        self.assertTrue(named[0].endswith("scripts/quasar.py"))

    def test_view_detaches_a_server_through_the_entry_script(self):
        directory = Path(self.run_entry("scripts/quasar.py", "dir", "demo").stdout.strip())
        (directory / "nebula.md").write_text("---\ntitle: Demo\n---\n## Goal\nA demo.\n")
        url = self.run_entry("scripts/quasar.py", "view", "demo", "--no-open", "--port", "0").stdout.strip()
        self.addCleanup(lambda: self.run_entry("scripts/quasar.py", "view", "demo", "--stop"))
        with urllib.request.urlopen(url + "api/ping", timeout=10) as reply:
            self.assertEqual(reply.status, 200)
        pid = json.loads((directory / "view.json").read_text())["pid"]
        server = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True,
                                stdin=subprocess.DEVNULL, timeout=10).stdout.strip()
        self.assertIn(f"{(SCRIPTS / 'quasar.py').resolve()} view demo --foreground", server)


    def test_base_modules_import_no_command_module_or_cli(self):
        sources = {p.stem: p.read_text() for p in sorted((SCRIPTS / "quasar_core").glob("*.py"))}
        self.assertIn("cli", sources)
        self.assertEqual(layering_problems(sources), [])

    def test_layering_rule_catches_every_import_form(self):
        sources = {"cli": "def main(): pass\n", "commands": "def cmd_go(args): pass\n",
                   "skilleval": "from quasar_core import commands\ndef cmd_probe(args): pass\n",
                   "user": "from quasar_core import skilleval\nfrom quasar_core.skilleval import modelcall\n"}
        self.assertEqual(layering_problems(sources), [])
        for form in ("from quasar_core import commands", "import quasar_core.commands",
                     "from quasar_core.commands import cmd_go", "def later():\n    from quasar_core import cli"):
            with self.subTest(form=form):
                broken = {**sources, "base": form + "\n"}
                target = "cli" if form.endswith("cli") else "commands"
                self.assertEqual(layering_problems(broken), [f"base imports {target}"])

    def test_documented_script_paths_exist(self):
        docs = [ROOT / "README.md", ROOT / "hooks" / "hooks.json", *sorted((ROOT / "skills").rglob("*.md")),
                *sorted((ROOT / "agents").glob("*.md")), *sorted((ROOT / "hosts").glob("*.md"))]
        found = {}
        for doc in docs:
            for path in DOC_PATH.findall(doc.read_text()):
                found.setdefault(path, doc.relative_to(ROOT))
        for script in ENTRY_SCRIPTS:
            self.assertIn(script, found)
        missing = {path: str(doc) for path, doc in found.items() if not (ROOT / path).exists()}
        self.assertEqual(missing, {})

    def test_tests_import_moved_modules_only_from_the_package(self):
        problems = []
        for path in sorted((ROOT / "tests").rglob("*.py")):
            rel = path.relative_to(ROOT)
            for node in ast.walk(ast.parse(path.read_text(), filename=str(rel))):
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and not node.level:
                    names = [node.module]
                else:
                    continue
                problems += [f"{rel}:{node.lineno}: {name}" for name in names if name.split(".")[0] in MOVED]
        bare = re.compile(rf"^\s*(?:import|from)\s+(?:{'|'.join(sorted(MOVED))})\b", re.M)
        fixtures = [p for p in sorted((ROOT / "tests" / "fixtures").rglob("*")) if p.is_file()]
        self.assertTrue(any(p.suffix == ".sh" for p in fixtures))
        for path in fixtures:
            text = path.read_text(errors="replace")
            problems += [f"{path.relative_to(ROOT)}: {m.group().strip()}" for m in bare.finditer(text)]
        self.assertEqual(problems, [])


if __name__ == "__main__":
    unittest.main()
