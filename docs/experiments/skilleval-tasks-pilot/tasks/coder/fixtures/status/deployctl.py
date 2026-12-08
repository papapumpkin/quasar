"""deployctl: push the built newsletter site to the host named in deploy.ini."""
import argparse
import configparser
from pathlib import Path

SETTINGS = Path(__file__).resolve().parent / "deploy.ini"


def load_settings(path=SETTINGS):
    """deploy.ini as {section: {key: value}}, in the file's order."""
    parser = configparser.ConfigParser()
    parser.read(path)
    return {section: dict(parser[section]) for section in parser.sections()}


def plan(settings):
    """The steps a deploy would take, one per line."""
    target = settings["target"]
    return [
        f"build {settings['site']['source']}",
        f"upload to {target['host']}:{target['path']} ({target['region']})",
        f"sign in as {settings['auth']['user']}",
    ]


def main(argv=None):
    parser = argparse.ArgumentParser(prog="deployctl")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("plan", help="print the steps a deploy would take")
    args = parser.parse_args(argv)
    if args.command == "plan":
        print("\n".join(plan(load_settings())))


if __name__ == "__main__":
    main()
