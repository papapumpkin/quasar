"""Quasar scheduler: the mechanical half of the nebula/quasar workflow.

The argument parser and entry point behind `quasar.py`. Everything that needs
judgment (planning, coding, reviewing) is done by agents. Everything that must
give the same answer every time lives in the modules it dispatches to: where a
nebula is stored, whether its dependency graph is valid, which phases are
ready, running a phase's checks, and moving the nebula branch forward.

Only the Python standard library is used. Run `quasar.py --help` for commands.
"""

from __future__ import annotations

import argparse
import functools
import signal
import sys

from quasar_core import core
from quasar_core import nebula_commands
from quasar_core import phase_commands
from quasar_core import sandbox_commands
from quasar_core import subsystem_commands


def _judge_profile(value: str) -> str:
    from quasar_core import judge
    profiles = judge.PROFILES
    if value not in profiles:
        raise argparse.ArgumentTypeError(f"unknown judge profile {value!r}. Choose from {', '.join(profiles)}")
    return value


def _port(value: str) -> int:
    if not value.isascii() or not value.isdigit() or int(value) > 65535:
        raise argparse.ArgumentTypeError(f"{value!r} is not a port from 0 to 65535")
    return int(value)


# Built once per process: no default reads the environment or the clock, and
# parsing leaves the parser unchanged, so a process that runs main() often (the
# tests) pays for it once. It binds the cmd_* functions when first built, so
# patching a command module's cmd_x afterwards does not reach main().
@functools.cache
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="quasar.py", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="command", required=True)

    def add(name, func, help_, phase=False):
        sp = sub.add_parser(name, help=help_)
        sp.add_argument("nebula")
        if phase:
            sp.add_argument("phase")
        sp.set_defaults(func=func)
        return sp

    sp = add("coder", sandbox_commands.cmd_coder, "launch or resume an isolated coder", phase=True)
    sp.add_argument("--guidance", default="")
    sp = add("candidate", sandbox_commands.cmd_candidate, "print bounded isolated review data", phase=True)
    sp.add_argument("--source", help="print one bounded file from the verified commit")
    sp = add("publish", sandbox_commands.cmd_publish, "push the exact approved isolated commit to its configured ref")
    sp.add_argument("sha")
    sp.add_argument("remote")
    sp.add_argument("ref")
    sp = sub.add_parser("list", help="list nebulas for the current repository")
    sp.set_defaults(func=nebula_commands.cmd_list)
    sp = sub.add_parser("findings", help="list failed review findings and the first-review pass rate")
    sp.description = ("List failed review findings (failed criteria, a failed Proof line and "
                      "blocking issues of every failed review round) and the first-review pass rate: "
                      "how many phases passed their first review. Covers the named nebulas, or every nebula "
                      "of the current repository. Reads reviews/<phase>/<NNN>.md; changes nothing.")
    sp.add_argument("nebulas", nargs="*", metavar="nebula", help="nebulas to cover (default: all)")
    sp.add_argument("--json", action="store_true", help="every round, pass rounds included, as JSON")
    sp.set_defaults(func=nebula_commands.cmd_findings)
    sp = sub.add_parser("signals", help="gather what the repository's past nebulas can teach")
    sp.description = ("Print what the named nebulas, or every nebula of the current repository, can "
                      "teach: human comments and decisions, review findings with their Catch: tags, "
                      "failed checks, rebases and spec defects from the ledger and state, outcomes "
                      "after merge (merged, reverted, follow-up commits), clean phases, the "
                      "first-review pass rate, and each phase's wall time and its agents' tokens "
                      "(from their transcripts, once per request), with where the raw records "
                      "behind them are: review round files, reviewer and coder transcripts, "
                      "spec-defect reports and the phase's diff range; then review health per prompt "
                      "version (rounds passed, first reviews passed, a skew flag) and how nebulas "
                      "that applied each lesson went against those that didn't. Reads files and "
                      "git only; changes nothing.")
    sp.add_argument("nebulas", nargs="*", metavar="nebula", help="nebulas to cover (default: all)")
    sp.add_argument("--json", action="store_true", help="everything as one JSON object")
    sp.set_defaults(func=subsystem_commands.cmd_signals)
    sp = sub.add_parser("lessons", help="print the repository's lessons for an agent, or check the file")
    sp.description = ("Print the ## Lessons entries of the repository's lessons file (with --all, the "
                      "## Watching and ## Ideas entries too), without their why lines unless --why is given. "
                      "--check [FILE] checks the file's format, why lines, evidence rule "
                      "and caps; --path prints where the file lives. Exit 1 when the file is invalid, "
                      "or missing under --check. Changes nothing.")
    mode = sp.add_mutually_exclusive_group()
    mode.add_argument("--check", nargs="?", const=True, metavar="FILE",
                      help="check FILE (default: the repository's lessons file) and print every error")
    mode.add_argument("--path", action="store_true", help="print the lessons file's path")
    mode.add_argument("--all", action="store_true", help="also print the ## Watching and ## Ideas entries")
    sp.add_argument("--why", action="store_true",
                    help="also print each entry's why line (not with --check or --path)")
    sp.set_defaults(func=subsystem_commands.cmd_lessons, parser=sp)
    sp = sub.add_parser("codex-agents", help="write quasar's agents as Codex custom agents")
    sp.description = ("Write each of the plugin's agents/<file>.md as DIR/quasar-<role>.toml, a Codex "
                      "custom agent, and remove files it wrote for roles that are gone. Run it after "
                      "installing or updating the plugin in Codex. Exit 1, writing nothing, if a "
                      "target file was not written by this command.")
    sp.add_argument("--out", metavar="DIR",
                    help="where to write (default: $CODEX_HOME/agents, else ~/.codex/agents)")
    sp.add_argument("--check", action="store_true",
                    help="write nothing; exit 1 and list each file that is missing, different, "
                         "unmarked or left over")
    sp.set_defaults(func=subsystem_commands.cmd_codex_agents)
    sp = sub.add_parser("dependency-preflight", help="check host tools for the selected coder runtime")
    sp.set_defaults(func=subsystem_commands.cmd_dependency_preflight)
    sp = sub.add_parser("codex-preflight", help="check host tools, Codex agents and repository state access")
    sp.set_defaults(func=subsystem_commands.cmd_codex_preflight)
    sp = sub.add_parser("judge-probe", help="check that the fast judge's decision model answers correctly")
    sp.description = ("Ask the configured decision model ($QUASAR_HOME/judge.json, QUASAR_JUDGE_* variables) "
                      "the fake-email probe. Exit 0: not configured, or answered correctly; "
                      "1: wrong answer, server unavailable, or invalid config.")
    sp.set_defaults(func=subsystem_commands.cmd_judge_probe)
    sp = sub.add_parser("judge-setup", help="install, upgrade, start and configure Ollama and Nimble for the fast judge")
    sp.description = ("Ready the fast judge's local server, one step at a time: config, binary, version, "
                      "server, model, probe. Prints 'setup: <step>: <ok|done|skipped|failed>: <detail>' "
                      "per step and stops at the first failure. Only a local URL with the default model "
                      "gets the Ollama steps. The judge is opt-in: with no judge.json and no "
                      "QUASAR_JUDGE_URL it does nothing unless --enable is given. Exit 0 when the "
                      "final probe passes or the judge is off, 1 otherwise.")
    sp.add_argument("--dry-run", action="store_true",
                    help="print what each step would do, and run nothing that changes anything")
    sp.add_argument("--enable", action="store_true",
                    help="turn the fast judge on: write judge.json if there is none, then set up")
    sp.add_argument("--home", metavar="DIR",
                    help="keep judge.json, judge-server.json, the stop marker and ollama.log in DIR "
                         "instead of the quasar home, so a scratch setup never turns on your own judge")
    sp.set_defaults(func=subsystem_commands.cmd_judge_setup)
    sp = sub.add_parser("judge-stop", help="unload the fast judge's model, and stop its server if judge-setup started it")
    sp.description = ("With a local Ollama Nimble config: touch the stop marker (a running judge-setup "
                      "then stops), unload the model, and stop the server if judge-setup started it. "
                      "Otherwise do nothing. Always exit 0.")
    sp.add_argument("--home", metavar="DIR",
                    help="stop the judge set up with judge-setup --home DIR, using only the files in DIR")
    sp.set_defaults(func=subsystem_commands.cmd_judge_stop)
    sp = sub.add_parser("audit", help="keep an audit's records, checkouts and report")
    sp.description = ("Keep what the quasar:audit skill produces under <quasar home>/<repo key>/audits/<id>/: "
                      "its scope, reviewers' findings, merged issues and verifications (each checked "
                      "and stripped of local paths before it is stored), throwaway checkouts for "
                      "verifiers, and report.md. Exit 1 on a refused record or name.")
    sp.set_defaults(func=subsystem_commands.cmd_audit)
    actions = sp.add_subparsers(dest="action", required=True)
    ap = actions.add_parser("start", help="create an audit of HEAD (or B of --range A..B) and print it as JSON")
    ap.add_argument("--range", metavar="A..B", help="audit the changes from A to B, at B")
    ap.add_argument("paths", nargs="*", metavar="PATH", help="paths to audit (default: the whole repository)")
    ap = actions.add_parser("checkout", help="make a detached worktree of the audited commit and print its path")
    ap.add_argument("id")
    ap.add_argument("name")
    ap = actions.add_parser("record", help="check and store findings, issues or verifications from FILE")
    ap.add_argument("id")
    ap.add_argument("kind", choices=["findings", "issues", "verifications"])
    ap.add_argument("file", metavar="FILE")
    ap = actions.add_parser("report", help="write report.md and print its path and the counts")
    ap.add_argument("id")
    ap = actions.add_parser("clean", help="remove the audit's checkouts, keeping records and report")
    ap.add_argument("id")
    sp = sub.add_parser("experiment", help="build labelled cases, run arms over them and report")
    sp.description = ("Keep experiments under <quasar home>/<repo key>/experiments/: labelled cases "
                      "(cases/<id>.json) and runs (runs/<name>/ with experiment.json, results.jsonl "
                      "and report.md). Every stored record is checked and stripped of local paths. "
                      "Exit 1 on a refused case, experiment or name.")
    sp.set_defaults(func=subsystem_commands.cmd_experiment)
    actions = sp.add_subparsers(dest="action", required=True)
    ap = actions.add_parser("cases", help="build cases from past reviews, plus scripted defects, and print counts")
    ap.add_argument("--rebuild", action="store_true",
                    help="replace the built cases of the selected kinds; written and imported cases, "
                         "and cases an existing run uses, are kept")
    ap.add_argument("--kind", action="append", metavar="KIND",
                    help="build (and with --rebuild, replace) only this case kind (repeatable; default: all)")
    ap.add_argument("--summary", action="store_true", help="print the counts without building")
    ap.add_argument("--exclude", action="append", default=[], metavar="NEBULA",
                    help="leave out this nebula (repeatable)")
    ap = actions.add_parser("add-case", help="check and store a case from FILE")
    ap.add_argument("file", metavar="FILE")
    ap = actions.add_parser("run", help="run every arm of the experiment in FILE over its cases (resumes)")
    ap.add_argument("file", metavar="FILE")
    ap.add_argument("--limit", type=int, metavar="N", help="only the first N cases by id")
    ap = actions.add_parser("report", help="(re)write and print a run's report.md")
    which = ap.add_mutually_exclusive_group(required=True)
    which.add_argument("run_id", nargs="?", metavar="RUN-ID")
    which.add_argument("--latest", action="store_true", help="the most recently created run")
    add("dir", nebula_commands.cmd_dir, "print (and create) the nebula's directory")
    add("validate", nebula_commands.cmd_validate, "check the spec: required sections, ids, dependencies, cycles")
    add("ready", nebula_commands.cmd_ready, "print phases whose dependencies have all passed")
    sp = add("status", nebula_commands.cmd_status, "show every phase's status")
    output = sp.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true")
    output.add_argument("--handoff", metavar="PHASE",
                        help="recover a coder's start inputs without recording a start")
    sp = add("start", phase_commands.cmd_start, "create (or reuse) the phase's worktree and mark it running", phase=True)
    sp.add_argument("--base", help="base branch for the nebula branch (first start only)")
    sp = add("check", phase_commands.cmd_check,
             "run checks and capture proof in a clean checkout of the phase's commit", phase=True)
    sp.add_argument("--tail", type=int, default=60, help="lines of output to show per failing check")
    sp = add("review", phase_commands.cmd_review, "record a reviewer's verdict on a commit (exit 5: review cap reached)",
             phase=True)
    sp.add_argument("sha")
    sp.add_argument("verdict", choices=["pass", "fail"])
    sp.add_argument("--report", metavar="FILE",
                    help="the reviewer's full report; saved as reviews/<phase>.md, and kept as "
                         "round reviews/<phase>/<NNN>.md, once the verdict is recorded")
    sp.description = ("Record a reviewer's verdict. pass needs checks and proof passed at the sha "
                      f"and approves it. Exit 0; exit {core.EXIT_CAP} on a fail once the phase has "
                      f"failed {core.REVIEW_CAP} reviews under its current spec; exit 1 on errors.")
    sp = add("land", phase_commands.cmd_land, "pass the phase: fast-forward the nebula branch to its checked, "
             "approved head (exit 3: rebase; exit 4: needs review)", phase=True)
    sp.add_argument("sha", help="the phase branch's head")
    sp.add_argument("--note", help="handoff note for dependent phases")
    sp.add_argument("--friction", help="the coder's Friction line: what made the phase harder or "
                                       "slower than it needed to be, or \"none\"")
    sp.description = ("Pass the phase and fast-forward the nebula branch to it (or, for lands: "
                      f"false, record the pass). Exit 0: passed; {core.EXIT_BEHIND}: rebase onto the "
                      f"nebula branch, check, land again; {core.EXIT_REVIEW}: the sha needs a review; "
                      "1: not running, spec changed, not the branch head, or not checked.")
    sp = add("set", phase_commands.cmd_set, "set a phase's status (pending, running, spec-defect)", phase=True)
    sp.add_argument("status", choices=[s for s in core.STATUSES if s != "passed"])
    sp.add_argument("--note", help="a one-line summary, shown by status")
    sp.add_argument("--report", metavar="FILE",
                    help="spec-defect only: the coder's full SPEC-DEFECT report, kept unchanged as "
                         "defects/<phase>/<NNN>.md")
    sp = add("agent", phase_commands.cmd_agent, "record which agent works on a phase, and where its transcript is",
             phase=True)
    sp.add_argument("role", help=", ".join(phase_commands.AGENT_ROLES))
    sp.add_argument("agent_id", metavar="agent-id")
    sp.description = ("Append an agent event to the nebula's ledger.jsonl: the agent's role and "
                      "id, and its transcript under $CLAUDE_CONFIG_DIR (or ~/.claude) if it is "
                      "there yet. The phase is a phase id from the spec, or - for an agent that "
                      "serves the whole nebula. Exit 1 on an unknown phase or role.")
    sp = add("context", nebula_commands.cmd_context, "print how full the phase's coder's context is, from its transcript",
             phase=True)
    sp.add_argument("--json", action="store_true", help="the same facts as one JSON object")
    sp.description = ("Read the transcript of the phase's latest coder recorded with `agent` (the "
                      "recorded path, else a search under $CLAUDE_CONFIG_DIR or ~/.claude) and print "
                      "one line: the tokens its last request sent, and its tool results by count "
                      "and size, the repeated ones, and the largest with its tool. Reads only; exit "
                      "0, or 1 on an unknown nebula or phase.")
    sp = add("summary", nebula_commands.cmd_summary, "print a markdown pull request body for the nebula, or one phase")
    sp.add_argument("--phase", help="body for this phase's PR in a stack")
    sp = add("render", nebula_commands.cmd_render, "print the whole nebula as one markdown document for review")
    sp.add_argument("--out", help="write the document to this file and print its path")
    sp = add("view", subsystem_commands.cmd_view, "open the nebula in the browser as a page you can comment on")
    sp.add_argument("--no-open", action="store_true", help="print the address without opening a browser")
    sp.add_argument("--stop", action="store_true", help="stop the viewer")
    sp.add_argument("--wait", action="store_true",
                    help="wait until the page sends the agent comments or an approval, print them and exit")
    sp.add_argument("--foreground", action="store_true", help="serve from this process until stopped")
    sp.add_argument("--port", type=int, default=0, help="port to serve on (default: any free port)")
    sp = sub.add_parser("studio", help="read and steer the nebulas of several projects in the browser")
    sp.description = ("Quasar Studio: one page, served from this machine, for the nebulas of every project "
                      "you add. Its server listens on 127.0.0.1 only, and a browser signs in once with a "
                      "one-time link. Stopping or removing it changes no nebula. Exit 1 on a refusal.")
    sp.set_defaults(func=subsystem_commands.cmd_studio)
    actions = sp.add_subparsers(dest="action", required=True)
    ap = actions.add_parser("start", help="start the server unless it runs, and open a signed-in page")
    ap.add_argument("--port", type=_port, metavar="N",
                    help="serve on this port from now on (default: the saved one, at first 47800; "
                         "0: any free port, this time only)")
    ap.add_argument("--no-open", action="store_true", help="print the sign-in link instead of opening a browser")
    ap.add_argument("--foreground", action="store_true",
                    help="serve from this terminal until stopped, and print the sign-in link here")
    actions.add_parser("stop", help="stop the server")
    actions.add_parser("status", help="say whether the server runs, and where (exit 1: it doesn't)")
    actions.add_parser("projects", help="list the projects Studio shows: id, label and path")
    ap = actions.add_parser("add", help="show a repository's nebulas in Studio")
    ap.add_argument("path", nargs="?", metavar="PATH", help="the repository's root (default: the current repository's)")
    ap.add_argument("--label", metavar="TEXT", help="the project's name in Studio (default: its folder's name)")
    ap = actions.add_parser("remove", help="stop showing a project; its nebulas stay")
    ap.add_argument("project", metavar="PROJECT", help="the id `projects` lists")
    actions.add_parser("link", help="print a new sign-in link, good once and for 10 minutes; "
                                    "one more for the configured origin")
    ap = actions.add_parser("origin", help="print, set or clear the HTTPS address a proxy of yours serves Studio at")
    choice = ap.add_mutually_exclusive_group()
    choice.add_argument("url", nargs="?", metavar="URL", help="such as https://studio.example.net")
    choice.add_argument("--clear", action="store_true", help="answer on this machine's own address only")
    actions.add_parser("sign-out", help="sign every browser out, and void the links not used yet")
    ap = actions.add_parser("uninstall", help="list what Studio's folder holds (exit 1), or remove it with --yes")
    ap.add_argument("--yes", action="store_true", help="stop the server and delete the folder; nebulas stay")
    sp = add("comments", subsystem_commands.cmd_comments, "print the open review comments, or answer them")
    sp.add_argument("--all", action="store_true", help="include resolved comments")
    sp.add_argument("--json", action="store_true")
    sp.add_argument("--reply", nargs=2, metavar=("ID", "TEXT"), help="add a reply to a comment")
    sp.add_argument("--resolve", metavar="ID", help="mark a comment resolved")
    sp = add("judge", subsystem_commands.cmd_judge, "record the fast judge's shadow verdict on a phase commit", phase=True)
    sp.add_argument("sha")
    sp.add_argument("--notes", metavar="FILE", help="the coder's READY report, judged as a claim")
    sp.add_argument("--profile", type=_judge_profile, metavar="PROFILE",
                    help="shadow scoring profile: baseline (default), typed, or typed_compact")
    sp.description = ("Ask the configured decision model about a running phase's commit from its "
                      "receipts (spec, facts, proof, diff) and the coder's report, and append its "
                      "decision to judgements/<phase>.jsonl. Shadow mode: nothing acts on it. "
                      "Exit 0 whatever the judge says or whether it is reachable; exit 1 only "
                      "when the phase is not running, the sha is not on the phase branch, or "
                      "--notes can't be read or is a symlink.")
    sp = add("judge-report", subsystem_commands.cmd_judge_report,
             "compare the fast judge's shadow decisions with the reviewer's verdicts")
    sp.add_argument("--all", action="store_true", help="cover every nebula of the current repository")
    sp.add_argument("--json", action="store_true")
    sp.description = ("Pair each recorded review with the fast judge's last decision on the same "
                      "commit before it (judgements/<phase>.jsonl) and report counts, agreement, "
                      "calibration by p(accept), mean p(yes) per question, latency and every "
                      "disagreement. Reads only; exit 0.")
    sp = add("next", subsystem_commands.cmd_next, "print the scheduler's due actions, decided from the ledger")
    sp.add_argument("--json", action="store_true", help="every action, done and blocked included")
    sp.description = ("Read the phase files and ledger.jsonl and print the actions the scheduler "
                      "should take now, each with its command or what to say. A phase whose "
                      "state.json status disagrees with the ledger gets check-state. Reads only; "
                      "exit 0, or 1 when the spec has errors.")
    add("stack", nebula_commands.cmd_stack, "print the passed phases in stack order, each with its PR base")
    sp = add("clean", nebula_commands.cmd_clean, "remove the nebula's worktrees (phase branches are kept)")
    sp.add_argument("--all", action="store_true", help="also delete every phase branch, including unfinished work")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (core.QuasarError, OSError) as e:
        print(f"error: {core.error_text(e)}", file=sys.stderr)
        return core.EXIT_FAIL


def stop(signum: int, _frame) -> None:
    """Exit through the normal cleanup: stop running commands, remove the checkout."""
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, signal.SIG_IGN)   # don't interrupt the cleanup
    sys.exit(128 + signum)


def install_signal_handlers() -> None:
    for sig in (signal.SIGTERM, signal.SIGHUP):
        if signal.getsignal(sig) != signal.SIG_IGN:   # respect nohup
            signal.signal(sig, stop)
