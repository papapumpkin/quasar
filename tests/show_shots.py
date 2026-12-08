#!/usr/bin/env python3
"""Screenshots of the show page (`/quasar:show`) in named states, for whoever changes
the page: see docs/show-page.md, whose editor's checklist walks these states.

    python3 tests/show_shots.py --list
    python3 tests/show_shots.py --out DIR [--states s1,s2] [--tabs t1,t2] [--widths 1440,390] [--schemes light,dark]
                                [--favicons]

Each state is a made-up nebula built in a temporary QUASAR_HOME and git repository,
never the real ~/.quasar. The page is served from this checkout's scripts/ and
captured in headless Chrome. Per state, tab, scheme and width it writes
DIR/<state>-<tab>-<scheme>-<width>.png (the first screen) and ...-full.png (the whole
page), and prints `<state> <tab> <scheme> <width> overflow=<px> <first-screen path>`,
where overflow is how far the page runs past the window's right edge. With --favicons
it also saves the browser tab's icon as DIR/<state>-<tab>-<scheme>-<width>-favicon.svg
and prints the tab's title on the next line, as `title=<document.title>`.

A new state is one entry in STATES: a function that writes a nebula into the
`quasar.Nebula` it is given and returns a `State`.
"""

import argparse
import base64
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import quasar  # noqa: E402
import view  # noqa: E402
from browser import CHROME, Chrome  # noqa: E402

HEIGHTS = {390: 844, 1440: 900}   # the first screen at the two widths the checklist names
PHONE = 600                       # narrower than this is emulated as a phone
SCHEMES = ("light", "dark")
SHA = "4f1c2e9a7b" * 4


@dataclass
class State:
    """What a state builder returns: the tabs to capture by default (`overview`, `all`
    or `phase-<id>`), and edits to make once the page has been seen, so they show as
    changes."""
    tabs: list[str]
    after_seen: Callable[[], None] | None = None


STATES: dict[str, Callable[[quasar.Nebula], State]] = {}


def state(name):
    """Registers a state builder under `name`."""
    def register(build):
        STATES[name] = build
        return build
    return register


class ShotError(Exception):
    pass


# --------------------------------------------------------------------------
# Writing made-up nebulas
# --------------------------------------------------------------------------

def nebula_md(title, goal, request=(), constraints=(), decisions=(), out_of_scope=()) -> str:
    def items(lines):
        return "\n".join(f"- {line}" for line in lines)
    parts = [f"---\ntitle: {title}\nchecks:\n  - python3 -m unittest discover tests\n---"]
    if request:
        parts.append("## Request\n" + "\n\n".join(f"> {quote}" for quote in request))
    parts.append(f"## Goal\n{goal}")
    for heading, lines in (("Constraints", constraints), ("Out of scope", out_of_scope),
                           ("Decisions", decisions)):
        if lines:
            parts.append(f"## {heading}\n{items(lines)}")
    return "\n\n".join(parts) + "\n"


def phase_md(pid, title, goal, done, deps=(), lands=None, deliverables=(), context="Read nebula.md first.") -> str:
    front = [f"id: {pid}", f"title: {title}", "depends_on: [" + ", ".join(deps) + "]"]
    if lands is not None:
        front.append(f"lands: {str(lands).lower()}")
    front += ["checks:", f"  - python3 -m unittest -v tests.test_{pid.replace('-', '_')}",
              "proof:", f"  - python3 -m unittest -v tests.test_{pid.replace('-', '_')} 2>&1 | tail -n 20"]
    body = [f"## Goal\n{goal}", f"## Context\n{context}"]
    if deliverables:
        body.append("## Deliverables\n" + "\n".join(f"- {d}" for d in deliverables))
    body.append("## Done when\n" + "\n".join(f"- {d}" for d in done))
    body.append("## Out of scope\n- Anything another phase owns.")
    return "---\n" + "\n".join(front) + "\n---\n\n" + "\n\n".join(body) + "\n"


def write_spec(neb, nebula, phases):
    """Writes nebula.md and the phase files, in order."""
    neb.phases_dir.mkdir(parents=True, exist_ok=True)
    (neb.dir / "nebula.md").write_text(nebula)
    for i, text in enumerate(phases, 1):
        pid = text.split("id: ", 1)[1].split("\n", 1)[0]
        (neb.phases_dir / f"{i:02d}-{pid}.md").write_text(text)


def set_phases(neb, **updates):
    """Updates phases' run state: set_phases(neb, a={"status": "passed"}, ...)."""
    state_ = neb.synced_state(neb.load_spec()[1])
    for pid, fields in updates.items():
        state_["phases"][pid.replace("_", "-")].update(fields)
    neb.save_state(state_)


def passed(note, checks=2, failed_reviews=0):
    return {"status": "passed", "commit": SHA, "note": note,
            "counts": {"checks": checks, "failed_reviews": failed_reviews, "rebases": 0, "spec_defects": 0}}


def approve(neb):
    quasar.approve_nebula(neb, neb.fingerprint())


def review_and_proof(neb, pid, title):
    """A passing review and a proof for a phase, in the files' real formats."""
    neb.reviews_dir.mkdir(exist_ok=True)
    (neb.reviews_dir / f"{pid}.md").write_text(f"Verdict: pass at {SHA}\n\n" + textwrap.dedent("""\
        VERDICT: PASS
        Criteria:
        - [PASS] Records round-trip: the proof saves and reloads 200 recipes unchanged.
        - [PASS] Old rows migrate: the migration test opens a version 3 database.
        Proof: PASS: the test run lists every round-trip case and ends OK.
        Blocking issues:
        - none
        Suggestions:
        - Name the migration after the version it reaches.
        """))
    neb.proofs_dir.mkdir(exist_ok=True)
    (neb.proofs_dir / f"{pid}.md").write_text(textwrap.dedent(f"""\
        # Proof: {title}

        Commit: `{SHA}`

        ## `python3 -m unittest -v tests.test_{pid} 2>&1 | tail -n 20`

        exit 0

        ````text
        test_round_trip_keeps_every_field ... ok
        test_version_3_database_migrates ... ok
        test_unknown_fields_are_kept ... ok

        ----------------------------------------------------------------------
        Ran 3 tests in 0.214s

        OK
        ````
        """))


def comment(neb, body, quote, section_id, path, reply=None, resolved=False):
    made = view.add_comment(neb, body, quote, path, section_id=section_id)
    if reply:
        view.add_reply(neb, made["id"], reply, author="agent")
    if resolved:
        view.set_resolved(neb, made["id"], True)


# --------------------------------------------------------------------------
# The states. The text is made up: a recipe app that learns to work offline.
# --------------------------------------------------------------------------

LONG_QUOTE = (
    "(2026-03-02, the user) Here is the whole story, since it matters for how the sync should feel. "
    "Our cooks use the app in kitchens with bad signal: basements, walk-in fridges, a food truck that "
    "parks under a bridge. Today, when the connection drops, the edit spinner turns forever and they lose "
    "whatever they typed into the method field. Two of them now write recipes in a notes app first and "
    "paste them in later, which defeats the point. I want edits to just stick, show quietly that they are "
    "waiting to sync, and go up on their own when the signal comes back. When two cooks change the same "
    "recipe offline, nobody should silently lose their work, but I also don't want a merge screen that "
    "looks like a code review. Keep it calm.")

REQUEST = [
    "(2026-03-02, the user) make the recipe app work offline, edits should never be lost",
    LONG_QUOTE,
    "(2026-03-03, the user) a short banner is fine, no modal dialogs",
]

CONSTRAINTS = [
    "The app keeps working on the oldest supported phone, with no new dependency.",
    "Nothing a cook typed is ever dropped, even when the app is killed mid-sync.",
]


def recipe_phases(sync_status=None):
    return [
        phase_md("schema", "Define the offline record schema",
                 "Give every recipe edit a stable id and a version, so edits made offline can be put in order.",
                 ["Recipes saved and reloaded through the new schema come back unchanged.",
                  "A version 3 database opens and migrates without losing a row."],
                 deliverables=["New: A versioned record for every recipe edit",
                               "Changed: The local database gains an edits table"]),
        phase_md("storage", "Keep edits on the phone until they are sent",
                 "Save each edit locally first, so typing never waits for the network.",
                 ["An edit made in airplane mode is still there after the app restarts."],
                 deps=["schema"], deliverables=["New: A local queue of edits waiting to sync"]),
        phase_md("api", "Accept batches of edits on the server",
                 "Let the server take a batch of queued edits in one request and say which it applied.",
                 ["A batch of 50 edits applies in one request and reports each edit's result.",
                  "A batch sent twice applies once."],
                 deps=["schema"], deliverables=["New: A batch endpoint for queued edits"]),
        phase_md("conflict-spike", "Try three ways to merge two cooks' edits",
                 "Find out which merge rule keeps both cooks' work with the least surprise.",
                 ["A written comparison of the three rules on ten real-looking conflicts."],
                 deps=["schema"], lands=False),
        phase_md("sync-engine", "Reconcile local edits with the server when the connection comes back",
                 "Send queued edits when the signal returns and merge what changed on both sides.",
                 ["Queued edits go up within five seconds of the connection coming back.",
                  "Two offline edits to the same recipe both survive the merge."],
                 deps=["storage", "api", "conflict-spike"],
                 deliverables=["New: Background sync when the connection returns",
                               "You'll notice: Recipes edited offline update on other phones a moment later"]),
        phase_md("offline-banner", "Show quietly that edits are waiting",
                 "Tell the cook, without a dialog, that their edits are saved and waiting to sync.",
                 ["The banner appears within a second of going offline and leaves once everything synced."],
                 deps=["sync-engine"], deliverables=["New: A one-line banner while edits wait to sync"]),
        phase_md("release-notes", "Tell cooks what changed",
                 "Write the release note and the in-app tip for offline editing.",
                 ["The note says what happens to edits made offline, in two sentences."],
                 deps=["sync-engine"], deliverables=["Changed: The release notes and the first-run tips"]),
    ]


@state("fresh")
def fresh(neb):
    """Just planned: not approved, nothing run, no comments."""
    write_spec(neb, nebula_md("Let cooks edit recipes offline", "Edits made without a signal are kept and "
                              "synced later, so a cook never loses what they typed.", REQUEST[:1] + REQUEST[2:],
                              CONSTRAINTS, ["2026-03-03: Sync runs in the background; no manual sync button."]),
               recipe_phases()[:4])
    return State(["overview", "phase-schema"])


@state("running")
def running(neb):
    """Approved and under way: a fan-out and a fan-in, mixed statuses, two open comments."""
    write_spec(neb, nebula_md(
        "Let cooks edit recipes offline", "Edits made without a signal are kept and synced later, so a cook "
        "never loses what they typed, and two cooks editing the same recipe both keep their work.",
        REQUEST, CONSTRAINTS,
        ["2026-03-03: Sync runs in the background; no manual sync button.",
         "2026-03-03: `conflict-spike` does not land; its comparison decides the rule `sync-engine` builds."],
        ["Real-time collaborative editing.", "Syncing photos."]), recipe_phases())
    approve(neb)
    set_phases(neb, schema=passed("Edits table and record versions are in app/db/schema.py."),
               storage=passed("The local queue is app/sync/queue.py; it survives restarts.", failed_reviews=1),
               api={"status": "running"})
    review_and_proof(neb, "schema", "Define the offline record schema")
    comment(neb, "Should a batch be capped? A cook offline for a week could have hundreds of edits.",
            "Let the server take a batch of queued edits in one request",
            "phase-api-goal", "Phase 3: Accept batches of edits on the server › Goal")
    comment(neb, "Does this cover recipes created on an older app version?",
            "A version 3 database opens and migrates without losing a row.",
            "phase-schema-done-when", "Phase 1: Define the offline record schema › Done when",
            reply="Yes: version 3 is the oldest still in use, and the migration test opens a copy of one.")
    return State(["overview", "phase-api", "phase-schema"])


@state("defect")
def defect(neb):
    """A phase came back as a spec defect, with a multi-paragraph report."""
    write_spec(neb, nebula_md("Import recipes from a spreadsheet", "A cook can bring their existing recipes "
                              "in from a spreadsheet instead of typing them again.",
                              ["(2026-04-11, the user) let people import their recipes from a spreadsheet"],
                              ["Imports never overwrite a recipe without asking."]),
               [phase_md("columns", "Recognise the usual spreadsheet columns",
                         "Map common column names to recipe fields.",
                         ["Title, servings, ingredients and method columns are recognised in five sample files."]),
                phase_md("importer", "Import every row as a recipe",
                         "Turn each row into a recipe, skipping rows that are empty.",
                         ["Every non-empty row becomes a recipe.", "Rows that fail are listed with the reason."],
                         deps=["columns"]),
                phase_md("import-screen", "Add the import screen", "Let a cook pick a file and see what will "
                         "be imported before it happens.", ["The screen previews the first ten recipes."],
                         deps=["importer"])])
    approve(neb)
    report = textwrap.dedent("""\
        Criterion: Every non-empty row becomes a recipe.

        Why: two of the five sample files put each ingredient on its own row under the recipe's title
        row, so one recipe spans several rows. Turning every non-empty row into a recipe makes one
        recipe per ingredient there, which the constraint on not surprising the cook rules out.

        The columns phase's mapping can tell the two layouts apart (an empty title cell means "same
        recipe as above"), but this phase's criteria only describe the one-row layout.

        Suggested fix: say that a row with an empty title continues the recipe above it, and add a
        criterion for the multi-row layout.
        """)
    folder = neb.defects_dir / "importer"
    quasar.keep_round(folder, report)
    set_phases(neb, columns=passed("Column names are mapped in app/importer/columns.py."),
               importer={"status": "spec-defect", "note": "Some sample files spread a recipe over many rows.",
                         "defect_report": "defects/importer/001.md",
                         "counts": {"checks": 1, "failed_reviews": 0, "rebases": 0, "spec_defects": 1}})
    return State(["overview", "phase-importer"])


@state("done")
def done(neb):
    """Every phase passed, approved, one resolved comment."""
    write_spec(neb, nebula_md("Scale recipes by servings", "A cook can change a recipe's servings and see "
                              "every quantity scaled.", ["(2026-05-20, the user) add a servings stepper"]),
               [phase_md("units", "Parse quantities and units", "Read quantities like 1 1/2 cups and 200 g.",
                         ["Fractions, decimals and ranges parse in the 40 sample lines."]),
                phase_md("scale", "Scale quantities", "Multiply quantities and round them the way a cook would.",
                         ["Scaling by 3 turns 1/3 cup into 1 cup, not 0.99."], deps=["units"]),
                phase_md("stepper", "Add the servings stepper", "Put a stepper on the recipe screen.",
                         ["Changing servings updates every quantity on screen at once."], deps=["scale"])])
    approve(neb)
    set_phases(neb, units=passed("Quantities parse in app/units.py."), scale=passed("Scaling is app/scale.py."),
               stepper=passed("The stepper is on the recipe screen.", checks=3, failed_reviews=1))
    comment(neb, "Pinches and dashes too?", "Multiply quantities and round them the way a cook would.",
            "phase-scale-goal", "Phase 2: Scale quantities › Goal",
            reply="Yes, they stay as written and are not scaled.", resolved=True)
    return State(["overview", "phase-stepper"])


@state("changed")
def changed(neb):
    """The spec was edited after the person last looked, so changes are marked."""
    write_spec(neb, nebula_md("Share a shopping list", "A cook can turn a week of recipes into one shopping "
                              "list and share it.", ["(2026-06-08, the user) a shopping list from the week's recipes"],
                              ["The list works offline."]),
               [phase_md("merge-items", "Merge the same ingredient across recipes",
                         "Add up the same ingredient from several recipes into one line.",
                         ["Two recipes needing 200 g and 300 g of flour give one line of 500 g flour."]),
                phase_md("share", "Share the list", "Send the list as plain text to any app.",
                         ["The shared text lists one item per line."], deps=["merge-items"])])

    def edit():
        path = neb.phases_dir / "01-merge-items.md"
        path.write_text(path.read_text().replace(
            "Add up the same ingredient from several recipes into one line.",
            "Add up the same ingredient from several recipes into one line, converting units when they differ.")
            .replace("give one line of 500 g flour.",
                     "give one line of 500 g flour, and 1 cup plus 100 g of sugar gives 300 g.")
            .replace("## Out of scope", "## Rollout notes\nShip behind the shopping-list flag first.\n\n"
                     "## Out of scope"))
        md = neb.dir / "nebula.md"
        md.write_text(md.read_text().replace("The list works offline.",
                                             "The list works offline and keeps the cook's own order."))
    return State(["overview", "phase-merge-items"], after_seen=edit)


def past_nebula(neb, name, runs):
    """A finished nebula beside `neb` in its repository's folder, so the page can estimate
    from it: one landed phase per (Done-when items, minutes, review rounds) in `runs`."""
    folder = neb.dir.parent / name
    (folder / "phases").mkdir(parents=True)
    events, clock = [], 1_767_000_000
    for i, (items, minutes, reviews) in enumerate(runs, 1):
        pid = f"part-{i}"
        (folder / "phases" / f"{i:02d}-{pid}.md").write_text(
            phase_md(pid, f"Part {i}", "Do it.", [f"Check {n}." for n in range(1, items + 1)]))
        stamps = [clock + k * minutes * 60 // (reviews + 1) for k in range(reviews + 2)]
        events.append({"event": "start", "phase": pid, "ts": stamps[0]})
        events += [{"event": "review", "phase": pid, "verdict": "pass", "ts": at} for at in stamps[1:-1]]
        events.append({"event": "land", "phase": pid, "outcome": "landed", "ts": stamps[-1]})
        clock = stamps[-1] + 600
    with open(folder / "ledger.jsonl", "w") as f:
        for event in events:
            stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(event["ts"]))
            f.write(json.dumps({**event, "ts": stamp}) + "\n")


@state("planned")
def planned(neb):
    """Planned and waiting for approval, as the person reads it before approving: what each
    phase delivers, what was decided for them, a question from the planner, and estimates
    from past runs in the same repository."""
    write_spec(neb, nebula_md(
        "Let cooks edit recipes offline", "Edits made without a signal are kept and synced later, so a cook "
        "never loses what they typed.", REQUEST[:1] + REQUEST[2:], CONSTRAINTS,
        ["2026-03-02: Conflicts open a merge screen.",
         "2026-03-03: Sync runs in the background; no manual sync button.",
         "2026-03-03: `conflict-spike` does not land; its comparison decides the rule `sync-engine` builds.",
         "2026-03-03: Edits are queued per recipe, not per field, so `storage` stays small\n"
         "  and a conflict is always about one whole recipe.",
         "2026-03-03: Applied lesson L2: the version goes up once, in the last phase.",
         "2026-03-04: \"Conflicts open a merge screen\" is superseded: after the user's note, `sync-engine` "
         "keeps both cooks' edits as versions of the recipe and shows the newer one."],
        ["Real-time collaborative editing.", "Syncing photos."]),
        recipe_phases()[:5] + [phase_md(
            "offline-banner", "Show quietly that edits are waiting",
            "Tell the cook, without a dialog, that their edits are saved and waiting to sync.",
            ["The banner appears within a second of going offline and leaves once everything synced."],
            deps=["sync-engine"], deliverables=[
                "New: A one-line banner while edits wait to sync",
                "You'll notice: A thin line under the title bar whenever the phone is offline"])])
    past_nebula(neb, "earlier-work", [(2, 35, 1), (3, 48, 2), (1, 52, 1), (2, 41, 1), (3, 63, 3), (2, 39, 2)])
    view.ask(neb, lambda open_comments: quasar.nebula_page(neb, open_comments), "phase-api-goal",
             "Let the server take a batch of queued edits in one request",
             "Should a batch have a size limit? A cook offline for a week could queue hundreds of edits.\n"
             "I would cap it at 500 and send the rest in the next request.")
    return State(["overview", "phase-sync-engine"])


# --------------------------------------------------------------------------
# Building and capturing
# --------------------------------------------------------------------------

def list_states() -> list[str]:
    return list(STATES)


@contextlib.contextmanager
def fixture_home():
    """A temporary QUASAR_HOME and git repository; yields the repository."""
    saved = os.environ.get("QUASAR_HOME")
    with tempfile.TemporaryDirectory(prefix="quasar-show-shots-") as tmp:
        repo = Path(tmp) / "recipes"
        repo.mkdir()
        os.environ["QUASAR_HOME"] = str(Path(tmp) / "home")
        try:
            for args in (["init", "-q", "-b", "main"], ["config", "user.email", "shots@example.com"],
                         ["config", "user.name", "Shots"], ["commit", "-q", "--allow-empty", "-m", "init"]):
                subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, stdin=subprocess.DEVNULL)
            yield repo
        finally:
            if saved is None:
                os.environ.pop("QUASAR_HOME", None)
            else:
                os.environ["QUASAR_HOME"] = saved


def build(name, repo) -> tuple[quasar.Nebula, State]:
    """Builds the state `name` as a nebula of that name in `repo`."""
    neb = quasar.Nebula(name, cwd=repo)
    made = STATES[name](neb)
    errors = neb.load_spec()[2]
    if errors:
        raise ShotError(f"state {name} builds an invalid nebula: " + "; ".join(errors))
    return neb, made


def page_tabs(neb) -> list[str]:
    return ["overview"] + [f"phase-{pid}" for pid in neb.load_spec()[1]] + ["all"]


@contextlib.contextmanager
def serving(neb):
    server = view.make_server(neb, *quasar.viewer_hooks(neb, view))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def load(live, url, label):
    """Opens `url` afresh and waits until the page has drawn and settled."""
    live.send("Page.navigate", {"url": "about:blank"})
    live.send("Page.navigate", {"url": url})
    try:
        live.wait_for("document.readyState === 'complete' && !!document.querySelector('#doc section[id]')")
    except AssertionError:
        raise ShotError(f"{label}: the page did not render") from None
    live.eval("document.fonts.ready.then(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))))")


def capture(live, path, full):
    params = {"format": "png"}
    if full:
        size = live.send("Page.getLayoutMetrics")["cssContentSize"]
        params.update(captureBeyondViewport=True,
                      clip={"x": 0, "y": 0, "width": size["width"], "height": size["height"], "scale": 1})
    path.write_bytes(base64.b64decode(live.send("Page.captureScreenshot", params)["data"]))


@contextlib.contextmanager
def opened(name, repo):
    """Builds the state `name`, serves it and opens it in headless Chrome, with its
    after-seen edits made; yields (live page, base url, neb, State)."""
    neb, made = build(name, repo)
    with serving(neb) as base, Chrome() as chrome:
        live = chrome.page(base)
        load(live, base, name)
        if made.after_seen:
            deadline = time.monotonic() + 20
            while view.load_seen(neb) is None:
                if time.monotonic() > deadline:
                    raise ShotError(f"{name}: the page never recorded what was seen")
                time.sleep(0.1)
            made.after_seen()
        yield live, base, neb, made


def resize(live, width):
    live.send("Emulation.setDeviceMetricsOverride", {
        "width": width, "height": HEIGHTS.get(width, 900), "deviceScaleFactor": 1, "mobile": width < PHONE})


def open_tab(live, base, tab, label):
    """Loads the page afresh on `tab`."""
    load(live, base if tab == "overview" else f"{base}#tab={tab}", label)
    if live.eval("location.hash") != ("" if tab == "overview" else f"#tab={tab}"):
        raise ShotError(f"{label}: the page has no tab {tab}")


def tab_icon(live) -> tuple[str, str]:
    """The browser tab's title, and its icon as SVG text."""
    title, href = live.eval("[document.title, document.querySelector('link[rel=icon]').href]")
    prefix = "data:image/svg+xml,"
    if not href.startswith(prefix):
        raise ShotError(f"the tab icon is not an SVG data URL: {href[:60]}")
    return title, urllib.parse.unquote(href[len(prefix):])


def shoot(name, repo, out, tabs, widths, schemes, favicons=False):
    """Captures one state; yields its output lines."""
    with opened(name, repo) as (live, base, neb, made):
        wanted = [t for t in page_tabs(neb) if t in tabs] if tabs else made.tabs
        for scheme in schemes:
            live.send("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-color-scheme", "value": scheme}]})
            for width in widths:
                resize(live, width)
                for tab in wanted:
                    label = f"{name} {tab} {scheme} {width}"
                    open_tab(live, base, tab, label)
                    overflow = live.eval("document.documentElement.scrollWidth - document.documentElement.clientWidth")
                    stem = f"{name}-{tab}-{scheme}-{width}"
                    capture(live, out / f"{stem}.png", full=False)
                    capture(live, out / f"{stem}-full.png", full=True)
                    yield f"{label} overflow={overflow} {out / stem}.png"
                    if favicons:
                        title, icon = tab_icon(live)
                        (out / f"{stem}-favicon.svg").write_text(icon)
                        yield f"title={title}"


def csv(kind, allowed=None):
    def parse(text):
        values = [v.strip() for v in text.split(",") if v.strip()]
        if not values:
            raise argparse.ArgumentTypeError(f"give at least one {kind}")
        if allowed is not None:
            unknown = [v for v in values if v not in allowed()]
            if unknown:
                raise argparse.ArgumentTypeError(f"unknown {kind} {', '.join(unknown)}; "
                                                 f"choose from {', '.join(allowed())}")
        if kind == "width":
            try:
                return [int(v) for v in values]
            except ValueError:
                raise argparse.ArgumentTypeError("widths are whole numbers of CSS pixels") from None
        return values
    return parse


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Screenshots of the show page in named states.")
    parser.add_argument("--list", action="store_true", help="print the state names and exit")
    parser.add_argument("--out", type=Path, help="folder for the PNG files")
    parser.add_argument("--states", type=csv("state", list_states), help="states to capture (default: all)")
    parser.add_argument("--tabs", type=csv("tab"),
                        help="tabs to capture, as overview, all or phase-<id> (default: each state's own)")
    parser.add_argument("--widths", type=csv("width"), default=[1440, 390], help="default: 1440,390")
    parser.add_argument("--schemes", type=csv("scheme", lambda: list(SCHEMES)), default=list(SCHEMES),
                        help="default: light,dark")
    parser.add_argument("--favicons", action="store_true",
                        help="also save each shot's tab icon as <shot>-favicon.svg and print its tab title")
    args = parser.parse_args(argv)
    if args.list:
        print("\n".join(list_states()))
        return 0
    if args.out is None:
        parser.error("--out is required to take screenshots")
    if not CHROME:
        print("show_shots: no Chrome or Chromium found; install one or set QUASAR_CHROME to its path",
              file=sys.stderr)
        return 1
    args.out.mkdir(parents=True, exist_ok=True)
    count = 0
    try:
        with fixture_home() as repo:
            for name in args.states or list_states():
                for line in shoot(name, repo, args.out, args.tabs, args.widths, args.schemes, args.favicons):
                    print(line, flush=True)
                    count += not line.startswith("title=")
    except (ShotError, AssertionError, quasar.QuasarError) as e:
        print(f"show_shots: {e}", file=sys.stderr)
        return 1
    print(f"{count} shots")
    return 0


if __name__ == "__main__":
    sys.exit(main())
