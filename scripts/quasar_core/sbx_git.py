"""Data-only Git transfer for isolated phases."""
from __future__ import annotations

import os
from pathlib import Path
import re
import tempfile
import unicodedata

from quasar_core.sbx_runtime import SHA, bounded, require


GIT = "/usr/bin/git"
TREE_LIMIT = 8 * 1024 * 1024
WORKSPACE = "/home/agent/workspace"
COMPONENT = re.compile(r"[^/\\:\x00-\x1f\x7f]+")


def validate_path(path):
    try:
        components = path.decode("utf-8").split("/")
    except UnicodeDecodeError:
        components = []
    require(bool(components) and all(
        COMPONENT.fullmatch(c) and c not in (".", "..")
        and not c.endswith((" ", "."))
        and unicodedata.normalize("NFKC", c).casefold() != ".git"
        and not re.match(r"(?i)^git~[0-9]", c)
        for c in components), "candidate contains an unsafe path")
    return "/".join(components)


class Git:
    def __init__(self, repo):
        self.repo = Path(repo)

    def call(self, *commands, directory=None, index=None, data=None, limit=TREE_LIMIT, publication=False):
        env = {k: v for k, v in os.environ.items() if k in ("HOME", "PATH", "TMPDIR", "USER")}
        env.update(GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1",
                   GIT_AUTHOR_NAME="Quasar broker", GIT_AUTHOR_EMAIL="quasar@localhost",
                   GIT_COMMITTER_NAME="Quasar broker", GIT_COMMITTER_EMAIL="quasar@localhost")
        if publication:
            host_config = ("XDG_CONFIG_HOME", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM",
                           "GH_CONFIG_DIR")
            env.update((key, os.environ[key]) for key in host_config if key in os.environ)
        else:
            env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")
        if index:
            env["GIT_INDEX_FILE"] = str(index)
        code, output, _ = bounded(
            [GIT, "--literal-pathspecs", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
             "-c", "core.attributesFile=/dev/null", "-c", "core.protectNTFS=true",
             "-c", "core.protectHFS=true", "-c", "protocol.ext.allow=never",
             "-c", "protocol.file.allow=never", "-c", "http.followRedirects=false", *commands],
            cwd=directory or self.repo, env=env, data=data, limit=limit, timeout=25)
        require(code == 0, "isolated Git operation failed")
        return output

    def sha(self, ref):
        output = self.call("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()
        require(SHA.fullmatch(output), "isolated Git ref did not resolve to a commit")
        return output

    def tree(self, ref, path=None):
        args = [] if path is None else ["--", path]
        data = self.call("ls-tree", "-r", "-l", "-z", "--full-tree", ref, *args)
        entries = []
        folded = {}
        total_size = 0
        for record in data.split(b"\0")[:-1]:
            info, path = record.split(b"\t", 1)
            mode, kind, blob, size = info.decode().split()
            require(kind == "blob" and mode in ("100644", "100755") and SHA.fullmatch(blob) and size.isdecimal(),
                    "isolated candidate contains a symlink or unsupported Git entry")
            total_size += int(size)
            require(total_size <= TREE_LIMIT, "candidate tree exceeds the expanded size limit")
            name = validate_path(path)
            components = name.split("/")
            for length in range(1, len(components) + 1):
                prefix = "/".join(components[:length])
                key = unicodedata.normalize("NFKC", prefix).casefold()
                require(folded.setdefault(key, prefix) == prefix, "candidate paths collide")
            entries.append((name, mode, blob))
        return entries

    def objects(self, sha):
        """The commit and every tree and blob of its validated tree."""
        files = self.tree(sha)
        trees = self.call("ls-tree", "-r", "-t", "-d", "-z", sha)
        objects = [sha, self.call("rev-parse", sha + "^{tree}").decode().strip()]
        objects += [record.split(b"\t", 1)[0].decode().split()[2]
                    for record in trees.split(b"\0") if record]
        return objects + [blob for _, _, blob in files]

    def snapshot(self, sha, output):
        require(SHA.fullmatch(sha), "expected a pinned source commit")
        objects = self.objects(sha)
        pack = self.call("pack-objects", "--stdout", data=("\n".join(objects) + "\n").encode())
        output.write_bytes(pack)

    def history(self, start, sha, output):
        """Pack `start` and every commit in `start..sha`, each with its validated tree.

        Returns the packed commits that have a parent outside the pack: the
        receiver lists them in .git/shallow so history ends at them."""
        require(SHA.fullmatch(start) and SHA.fullmatch(sha), "expected pinned source commits")
        require(self.call("merge-base", start, sha).decode().strip() == start,
                "phase start is not an ancestor of the candidate")
        listing = self.call("rev-list", "--parents", "--no-walk", start).decode().splitlines()
        listing += self.call("rev-list", "--parents", sha, "^" + start).decode().splitlines()
        parents = {line.split()[0]: line.split()[1:] for line in listing}
        objects = dict.fromkeys(item for commit in parents for item in self.objects(commit))
        with tempfile.TemporaryDirectory(prefix="quasar-history-") as staging:
            name = self.call("pack-objects", "-q", str(Path(staging) / "history"),
                             data=("\n".join(objects) + "\n").encode()).decode().strip()
            pack = Path(staging) / f"history-{name}.pack"
            size = pack.stat().st_size
            require(size <= TREE_LIMIT, f"phase history pack is {size} bytes, over the {TREE_LIMIT}-byte limit")
            output.write_bytes(pack.read_bytes())
        return [commit for commit, above in parents.items() if any(p not in parents for p in above)]

    def import_patch(self, base, patch):
        require(type(patch) is bytes and len(patch) <= TREE_LIMIT, "candidate patch exceeds its size limit")
        if not patch:
            return base
        with tempfile.TemporaryDirectory(prefix="quasar-index-") as staging:
            index = Path(staging) / "index"
            self.call("read-tree", base, index=index)
            self.call("apply", "--cached", "--binary", "--whitespace=nowarn", "-", index=index, data=patch)
            tree = self.call("write-tree", index=index).decode().strip()
            self.tree(tree)
            return self.call("commit-tree", tree, "-p", base, "-m", "Update isolated phase").decode().strip()

    def update(self, ref, sha, old):
        self.call("update-ref", ref, sha, old)

    def update_many(self, refs):
        payload = "".join(f"update {ref} {sha} {old}\n" for ref, sha, old in refs)
        self.call("update-ref", "--stdin", data=payload.encode())

    def diff(self, base, sha):
        return self.call("diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                         "--no-color", base, sha, "--", limit=256 * 1024).decode("utf-8", "replace")

    def source(self, sha, path):
        require(validate_path(path.encode("utf-8")) == path, "invalid isolated source path")
        files = self.tree(sha, path)
        require(len(files) == 1 and files[0][0] == path, "source path is absent from the pinned commit")
        return self.call("cat-file", "blob", files[0][2], limit=128 * 1024).decode("utf-8", "replace")

    def changes(self, base, sha):
        return self.call("diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                         "--name-status", "-z", base, sha, "--", limit=32768).decode("utf-8", "replace")


    def publish(self, sha, remote, ref):
        entries = self.call("config", "--null", "--list", "--name-only", "--show-scope", publication=True)
        fields = entries.decode("utf-8", "replace").split("\0")[:-1]
        keys = [key.lower() for scope, key in zip(fields[::2], fields[1::2]) if scope != "command"]
        remote_section = f"remote.{remote.lower()}."
        require(not any(key.startswith("url.") and key.endswith((".insteadof", ".pushinsteadof"))
                        for key in keys), "Git URL rewriting is outside the isolated publication profile")
        require(not any(key.startswith(("http.", remote_section)) or key == "push.pushoption" for key in keys),
                "Git configuration could redirect or broaden isolated publication")
        resolved = self.call("ls-remote", "--get-url", "--", remote, publication=True).decode().strip()
        require(resolved == remote, "Git rewrites the approved publication remote")
        self.call("push", "--porcelain", "--no-follow-tags", "--recurse-submodules=no",
                  "--", remote, f"{sha}:{ref}", publication=True)
