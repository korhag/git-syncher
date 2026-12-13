"""Local, read-only inspection of the files a commit-all operation would include."""
from __future__ import annotations

import hashlib
import os
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path

from app.core.changelog import ChangelogParser
from app.core.git_service import GitService
from app.models.project import FileChange, FileChangeKind as Kind


@dataclass
class CommitPreview:
    branch: str
    head: str
    changes: list[FileChange]
    signature: str
    suggestion: str = ""
    problem: str = ""

    @classmethod
    def fromDict(cls, data: dict) -> CommitPreview:
        return cls(**{**data, "changes": [FileChange.fromDict(c) for c in data["changes"]]})


def _recreatedDiff(git: GitService, root: Path, head: str, paths: list[str]):
    """A staged deletion hides a recreated file from git diff. Use a private HEAD
    index for just these paths. Never modify the repository's staging area.
    """
    with tempfile.TemporaryDirectory(prefix="syncher_compare_") as folder:
        env = {"GIT_INDEX_FILE": str(Path(folder) / "index")}
        read = git._run(["-c", "core.splitIndex=false", "-c", f"core.hooksPath={folder}",
                         "read-tree", head], cwd=root, env=env)
        if not read.ok:
            raise ValueError("Could not inspect recreated files.")
        args = ["--literal-pathspecs", "diff", "--no-ext-diff", "--no-textconv"]
        args.extend(["--name-only", "-z"])
        result = git._run([*args, head, "--", *paths], cwd=root, env=env)
        if not result.ok:
            raise ValueError("Could not compare recreated files.")
        return result.stdout


def _netChanges(git: GitService, root: Path, head: str, changes: list[FileChange]):
    """An index version can differ from both HEAD and the final file on disk."""
    if not head:
        return [c for c in changes if c.kind != Kind.DELETED]
    if not any(c.staged for c in changes):
        return changes
    result = git._run([
        "diff", "--no-ext-diff", "--no-textconv", "--name-status", "-z",
        "--find-renames", head, "--",
    ], cwd=root)
    if not result.ok:
        raise ValueError("Could not compare local changes with the previous commit.")
    paths = {c.path: c for c in changes}
    net = {c.path: c for c in changes if c.kind in (Kind.UNTRACKED, Kind.CONFLICT)}
    recreated = []
    records = iter(result.stdout.rstrip("\0").split("\0"))
    for code in records:
        if not code:
            continue
        old = next(records) if code.startswith("R") else ""
        path = next(records)
        if path in net and net[path].kind == Kind.UNTRACKED and code == "D":
            # A staged deletion followed by recreating the same file.
            recreated.append(path)
            del net[path]
            continue
        change = paths.get(path, FileChange(path))
        if change.kind != Kind.CONFLICT:
            change.kind = git._classifyPorcelain(code[0] + " ")
            change.old_path = old
            if change.kind == Kind.DELETED:
                change.modified_ns = None
        net[path] = change
    if recreated:
        for path in _recreatedDiff(git, root, head, recreated).split("\0"):
            if path:
                change = paths[path]
                change.kind = Kind.MODIFIED
                change.recreated = True
                net[path] = change
    return list(net.values())


def readPreview(git: GitService, path: str, new_branch: str = "", suggest: bool = False) -> CommitPreview:
    root = git.worktreeRoot(Path(path))
    status = git._workingStatus(root)
    if not status.ok:
        raise ValueError("Could not read local changes. Check the project folder and retry.")
    branch = git.detectBranch(root)
    revision = git._run(["rev-parse", "--verify", "--quiet", "HEAD"], cwd=root)
    if not revision.ok and (revision.returncode != 1 or not branch):
        raise ValueError("Could not read the current commit.")
    head = revision.stdout.strip()
    changes = _netChanges(git, root, head, git._parseChanges(status, root))
    changes.sort(key=lambda c: (c.modified_ns is None, -(c.modified_ns or 0), c.path))
    # Check contents as well as timestamps (copies can preserve the original time).
    digest = hashlib.sha256(status.stdout.encode())
    for change in changes:
        if change.kind == Kind.DELETED:
            continue
        target = root / change.path
        try:
            info = target.lstat()
            if stat.S_ISREG(info.st_mode):
                with target.open("rb") as stream:
                    digest.update(hashlib.file_digest(stream, "sha256").digest())
            elif stat.S_ISLNK(info.st_mode):
                digest.update(os.fsencode(os.readlink(target)))
            elif stat.S_ISDIR(info.st_mode):
                tip = git._run(["rev-parse", "--verify", "HEAD"], cwd=target)
                digest.update(tip.stdout.encode())
        except FileNotFoundError:
            if change.kind != Kind.CONFLICT:
                raise ValueError("Files changed during the scan. Refresh the list.")
    digest.update(repr((branch, head, changes)).encode())
    preview = CommitPreview(branch, head, changes, digest.hexdigest())
    if suggest:
        preview.suggestion = ChangelogParser.suggestCommitMessage(root, git.latestTag(root)) or ""
    if new_branch:
        preview.problem = git.validateNewBranchName(root, new_branch)
    return preview
