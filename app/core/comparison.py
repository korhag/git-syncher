"""Read one committed Git blob and align it with the current file in a worker."""
from __future__ import annotations

import stat
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

from app.core.git_service import GitService
from app.models.project import FileChange

MAX_BYTES = 1024 * 1024
MAX_LINES = 10000
MAX_VISIBLE = 240
MAX_WIDTH = 2000


@dataclass
class Line:
    kind: str
    before_no: int | None
    after_no: int | None
    before: str
    after: str
    # Matching spans alternate with highlighted spans, starting with matching text.
    before_parts: list[str] = field(default_factory=list)
    after_parts: list[str] = field(default_factory=list)


@dataclass
class Comparison:
    branch: str
    commit: str
    committed: int | None
    modified: float | None
    cloud: bool
    checked: float | None
    note: str = ""
    lines: list[Line] = field(default_factory=list)
    truncated: bool = False

    @classmethod
    def fromDict(cls, data):
        try:
            return cls(**{**data, "lines": [Line(**line) for line in data["lines"]]})
        except (KeyError, TypeError) as exc:
            raise ValueError("Could not load this file comparison.") from exc

    def summary(self):
        kinds = [line.kind for line in self.lines]
        return " · ".join(
            f"{kinds.count(kind)} {kind.lower()}" for kind in ("Modified", "Added", "Removed")
        )


def _parts(a: str, b: str):
    left, right = [""], [""]
    for tag, i, j, k, l in SequenceMatcher(None, a, b).get_opcodes():
        if tag == "equal":
            left[-1] += a[i:j]
            right[-1] += b[k:l]
        else:
            left.extend([a[i:j], ""])
            right.extend([b[k:l], ""])
    return left, right


def align(before: str, after: str) -> list[Line]:
    # Preserve missing final newlines while ignoring platform line endings.
    a, b = (s.replace("\r\n", "\n").splitlines(keepends=True) for s in (before, after))
    if len(a) + len(b) > MAX_LINES * 2:
        raise ValueError("Too many lines for a comparison.")
    rows = []
    for tag, start, end, other, stop in SequenceMatcher(None, a, b).get_opcodes():
        for offset in range(max(end - start, stop - other)):
            i, j = start + offset, other + offset
            left = a[i] if i < end else ""
            right = b[j] if j < stop else ""
            kind = ("Unchanged" if tag == "equal" else "Added" if i >= end
                    else "Removed" if j >= stop else "Modified")
            row = Line(kind, i + 1 if i < end else None, j + 1 if j < stop else None,
                       left.rstrip("\n")[:MAX_WIDTH], right.rstrip("\n")[:MAX_WIDTH])
            if kind == "Modified":
                if left.endswith("\n") != right.endswith("\n"):
                    if not left.endswith("\n"):
                        row.before += "  [no final newline]"
                    else:
                        row.after += "  [no final newline]"
                row.before_parts, row.after_parts = _parts(row.before, row.after)
            rows.append(row)
    return rows


def visibleRows(lines: list[Line], expanded: set[int]):
    """Yield row indexes or half-open ranges of folded context."""
    keep = set()
    for i, line in enumerate(lines):
        if line.kind != "Unchanged":
            keep.update(range(i - 3, i + 4))
    i = 0
    while i < len(lines):
        if i in keep:
            yield i
            i += 1
            continue
        start = i
        while i < len(lines) and i not in keep:
            i += 1
        if start in expanded:
            yield from range(start, i)
        else:
            yield (start, i)


def _blob(git, root, commit, path):
    if not commit:
        return None
    entry = git._run(["--literal-pathspecs", "ls-tree", "-zl", commit, "--", path], cwd=root)
    if not entry.ok:
        raise ValueError("This commit is unavailable. Refresh the project and try again.")
    if not entry.stdout:
        return None
    mode, kind, oid, size = entry.stdout.split("\t", 1)[0].split()
    if kind != "blob" or mode == "120000":
        raise ValueError("This entry is a link or folder. No text comparison is available.")
    if int(size) > MAX_BYTES:
        raise ValueError("The committed file exceeds the 1 MB comparison limit.")
    result = git._run(["cat-file", "blob", oid], cwd=root)
    if not result.ok:
        raise ValueError("Could not read this file from the selected commit.")
    return result.stdout


def compareFile(git: GitService, path: str, change: FileChange, branch: str,
                head: str | None, cloud: bool = False, checked: float | None = None) -> Comparison:
    root = git.worktreeRoot(Path(path))
    if cloud and (not head or not checked):
        raise ValueError("No verified cloud version. Refresh the project first.")
    if not cloud:
        branch = git.detectBranch(root) or "Detached HEAD"
        current = git._run(["rev-parse", "--verify", "--quiet", "HEAD"], cwd=root)
        if head is None:
            head = current.stdout.strip()
        if current.returncode not in (0, 1) or current.stdout.strip() != head:
            raise ValueError("The local commit changed. Refresh the file list first.")
    sha, stamp = git._commitTip(root, head) if head else ("", None)
    if head and not sha:
        raise ValueError("Could not read that commit. Refresh the project first.")
    result = Comparison(branch, sha, stamp, None, cloud, checked)
    target = root / change.path
    if not target.parent.resolve().is_relative_to(root.resolve()):
        raise ValueError("The file is outside this project.")
    try:
        info = target.lstat()
    except FileNotFoundError:
        info = None
    after = None
    if info:
        result.modified = info.st_mtime
        if not stat.S_ISREG(info.st_mode):
            result.note = "This entry is a link or folder. No text comparison is available."
            return result
        with target.open("rb") as stream:
            data = stream.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            result.note = "The local file exceeds the 1 MB comparison limit."
            return result
        # GitService reads committed text with universal newlines.
        after = data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    before = _blob(git, root, head, change.path)
    if change.old_path and before is None:
        before = _blob(git, root, head, change.old_path)
        if before is not None:
            result.note = f"Renamed from {change.old_path}. "
    if before is None and after is None:
        result.note = "This file is absent from both versions."
        return result
    if before is None:
        result.note = "New file on this computer. It is absent from the selected commit."
    elif after is None:
        result.note += "This file exists in the selected commit and is missing on this computer."
    if any("\0" in text or "�" in text for text in (before or "", after or "")):
        result.note += " Binary or unsupported text encoding. No line preview available."
        return result
    if before == after:
        result.note += "No text changes." if before else "Both files are empty."
        return result
    if not (before or after):
        result.note += " The file is empty."
        return result
    if after == "":
        result.note += "The current local file is empty."
    elif before == "":
        result.note += "The file in the selected commit was empty."
    sources = [before or "", after or ""]
    if any(len(text.splitlines()) > MAX_LINES for text in sources):
        result.note += " File exceeds the 10,000-line comparison limit."
        return result
    result.lines = align(*sources)
    result.truncated = any(len(line) > MAX_WIDTH for text in sources for line in text.splitlines())
    if not any(line.kind != "Unchanged" for line in result.lines):
        result.note += "Only the line endings differ."
    return result
