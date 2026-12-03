"""Tests for the defaults the judge-tuning experiment chose: the judge's variant and
gate constants, the README's account of the experiment, and the plugin version.
Run: python3 -m unittest discover -s tests -k adopt_winner"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from fake_judge_server import judge_env  # noqa: E402

import judge  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
# The experiment had no winner, so the variant defaults stay; the default judge had a
# test miss, so gate_accept stays 0.9; temperature, gate and gate_sample never change.
ADOPTED = {
    "DEFAULT_QUESTIONS_PER_CALL": 0,
    "DEFAULT_STATE_MODE": "shared",
    "DEFAULT_TEMPERATURE": 1.0,
    "DEFAULT_GATE": False,
    "DEFAULT_GATE_ACCEPT": 0.9,
    "DEFAULT_GATE_SAMPLE": 0.2,
}


def found_section() -> str:
    text = (ROOT / "README.md").read_text()
    start = text.index("\n### What the experiment found\n")
    return text[start:text.index("\n## ", start)]


class AdoptWinnerDefaultsTests(unittest.TestCase):
    def test_adopt_winner_pins_every_default(self):
        self.assertEqual({name: getattr(judge, name) for name in ADOPTED}, ADOPTED)

    def test_adopt_winner_config_without_keys_takes_the_adopted_defaults(self):
        with tempfile.TemporaryDirectory() as home:
            (Path(home) / judge.CONFIG_FILE).write_text('{"url": "http://127.0.0.1:9"}')
            config = judge.load_config(Path(home), judge_env())
        self.assertEqual((config.questions_per_call, config.state_mode, config.temperature,
                          config.gate, config.gate_accept, config.gate_sample),
                         tuple(ADOPTED.values()))

    def test_adopt_winner_readme_table_shows_the_defaults(self):
        text = (ROOT / "README.md").read_text()
        for key, default in (("questions_per_call", "`0`"), ("state_mode", "`shared`"),
                             ("temperature", "`1`"), ("gate", "`false`"),
                             ("gate_accept", "`0.9`"), ("gate_sample", "`0.2`")):
            with self.subTest(key=key):
                row = next(line for line in text.splitlines() if line.startswith(f"| `{key}` |"))
                self.assertEqual(row.split(" | ")[2], default)


class AdoptWinnerReadmeTests(unittest.TestCase):
    def test_adopt_winner_readme_reports_the_experiment(self):
        section = found_section()
        for needle in ("2026-12-03", "130 cases", "25 real", "95 scripted", "10 hand-written",
                       "judge-default", "judge-qpc2", "judge-per-question", "claude-haiku",
                       "0/12", "3/12", "No winner", "nothing", "`gate_accept` stays 0.9",
                       "no coder report", "The gate is off", '"gate": true',
                       "quasar.py experiment run FILE", "quasar.py experiment report"):
            with self.subTest(needle=needle):
                self.assertIn(needle, section)


class AdoptWinnerVersionTests(unittest.TestCase):
    def test_adopt_winner_plugin_version(self):
        version = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())["version"]
        self.assertEqual(version, "2.11.0")


if __name__ == "__main__":
    unittest.main()
