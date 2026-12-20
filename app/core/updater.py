"""Discover committed releases in this checkout and prepare isolated builds."""
from __future__ import annotations

import io
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path

from app import __version__
from app.core.git_service import GitService
from launcher import Build, CODE, ROOT, activate, installed

_FILES = ("app", "assets", "launcher.py", "requirements.txt", "CHANGELOG.md")
_VERSION = re.compile(r'''(?m)^__version__\s*=\s*["'](\d+\.\d+\.\d+)["']\s*$''')


class UpdateError(Exception):
    """Safe to display in the update panel."""


@dataclass(frozen=True)
class Release:
    version: str
    commit: str
    notes: str


def _git(root: Path, *args: str) -> bytes:
    result = subprocess.run(
        [GitService.resolveGitExecutable(), "--no-optional-locks", "-c", "core.filemode=false",
         *args], cwd=root, stdin=subprocess.DEVNULL, capture_output=True, timeout=20,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1",
             "GIT_NO_REPLACE_OBJECTS": "1"}, **GitService._hideConsoleKwargs(),
    )
    if result.returncode:
        raise UpdateError("Cannot read a committed build from the local Git folder.")
    return result.stdout


def _version(text: str) -> str:
    match = _VERSION.search(text)
    if not match:
        raise UpdateError("Cannot read the local Git Syncher version.")
    return match[1]


def _number(version: str) -> tuple[int, ...]:
    return tuple(map(int, version.split(".")))


def checkLocal(root: Path = ROOT, running: str = __version__) -> Release | None:
    """Never import code from the candidate or fetch a remote while checking."""
    version = _version((root / "app/__init__.py").read_text(encoding="utf-8"))
    if _number(version) <= _number(running):
        return None
    if not (root / ".git").exists():
        raise UpdateError("The local application folder is not a Git checkout.")
    commit = _git(root, "rev-parse", "--verify", "HEAD").decode().strip()
    if _git(root, "status", "--porcelain", "--untracked-files=all", "--", *_FILES):
        raise UpdateError("Commit or set aside local application edits before updating.")
    if _version(_git(root, "show", f"{commit}:app/__init__.py").decode()) != version:
        raise UpdateError("The version on disk does not match the local commit.")
    log = _git(root, "show", f"{commit}:CHANGELOG.md").decode()
    heading = re.search(r"(?m)^## .+$", log)
    if not heading or not re.fullmatch(
        rf"## \[{re.escape(version)}\] - \d{{4}}-\d{{2}}-\d{{2}}", heading[0].strip()
    ):
        raise UpdateError("The local version and latest dated changelog entry must match.")
    notes = re.split(r"(?m)^## ", log[heading.end():], maxsplit=1)[0].strip()
    return Release(version, commit, notes)


def _export(root: Path, release: Release, folder: Path) -> None:
    archive = _git(root, "archive", "--format=zip", release.commit, "--", *_FILES)
    with zipfile.ZipFile(io.BytesIO(archive)) as files:
        for item in files.infolist():
            path = Path(item.filename)
            if (not path.parts or path.parts[0] not in _FILES or ".." in path.parts
                    or "\\" in item.filename or ":" in item.filename
                    or stat.S_ISLNK(item.external_attr >> 16)):
                raise UpdateError("Unexpected file in the local build.")
            if not item.is_dir():
                dest = folder / path
                dest.parent.mkdir(parents=True, exist_ok=True)
                with dest.open("xb") as handle:
                    handle.write(files.read(item))
    if (_version((folder / "app/__init__.py").read_text(encoding="utf-8")) != release.version
            or not all((folder / f).is_file() for f in (
                "launcher.py", "app/main.py", "requirements.txt", "assets/icon.png", "assets/icon.ico"
            ))):
        raise UpdateError("The committed application is incomplete.")


def _run(args: list[str], cwd: Path, timeout: int, message: str,
         cancel: threading.Event | None) -> None:
    if cancel and cancel.is_set():
        raise UpdateError("Update cancelled.")
    with subprocess.Popen(
        args, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env={**os.environ, "PIP_CONFIG_FILE": os.devnull, "PIP_EXTRA_INDEX_URL": "",
             "PIP_INDEX_URL": "https://pypi.org/simple", "PIP_NO_INPUT": "1"},
        **GitService._hideConsoleKwargs(),
    ) as process:
        deadline = time.monotonic() + timeout
        while process.poll() is None:
            if time.monotonic() >= deadline or (cancel and cancel.is_set()):
                process.kill()
                raise UpdateError("Update cancelled." if cancel and cancel.is_set() else message)
            try:
                process.wait(timeout=0.25)
            except subprocess.TimeoutExpired:
                continue
        if process.returncode:
            raise UpdateError(message)


def prepare(release: Release, root: Path = ROOT, *, baseline=False,
            cancel: threading.Event | None = None) -> Build:
    """Stage from the approved commit. Never install into the running environment."""
    running = "0.0.0" if baseline else __version__
    if checkLocal(root, running) != release:
        raise UpdateError("The local build changed. Check again before updating.")
    current, _ = installed(root)
    uid = uuid.uuid4().hex
    folder = root / "data/builds" / uid
    folder.mkdir(mode=0o700, parents=True)
    try:
        _export(root, release, folder)
        requirements = folder / "requirements.txt"
        changed = not baseline and (
            not current or requirements.read_bytes() !=
            (current.code(root) / "requirements.txt").read_bytes()
        )
        env = uid if changed else current.environment if current else ""
        build = Build(uid, env, release.version, release.commit)
        if changed:
            _run([sys.executable, "-I", "-m", "venv", str(folder / ".venv")],
                 folder, 120, "Could not create a separate Python environment.", cancel)
            _run([str(build.python(root)), "-I", "-m", "pip", "install", "--isolated",
                  "--index-url", "https://pypi.org/simple", "-r", str(requirements)],
                 folder, 600, "Package installation failed. Check the connection and disk space.", cancel)
        if not build.python(root).is_file():
            raise UpdateError("Run the Git Syncher installer to restore the Python environment.")
        if not baseline:
            _run([str(build.python(root)), "-I", "-B", "-c",
                  "import sys; sys.path.insert(0, '.'); import app.main, app.core.handoff; "
                  "assert app.__version__ == sys.argv[1]", release.version],
                 folder, 45, "This build cannot start or does not support session transfer.", cancel)
        return build
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def discardUnused(build: Build | None, root: Path = ROOT) -> None:
    """Retire only a known staged build, keeping both launchable environments."""
    if not build:
        return
    try:
        protected = {CODE.name}
        for retained in installed(root):
            if retained:
                protected.update((retained.directory, retained.environment))
        base = root / "data/builds"
        for name in {build.directory, build.environment} - protected - {""}:
            folder = base / name
            if folder.resolve() == folder and (folder / "launcher.py").is_file():
                shutil.rmtree(folder, ignore_errors=True)
    except (OSError, ValueError, KeyError, TypeError):
        # Cleanup must never undo a successful launch.
        pass


def installBaseline(root: Path = ROOT) -> Build | None:
    """Snapshot the first clean installation. Edited development trees can still run."""
    try:
        release = checkLocal(root, "0.0.0")
        if release and release.version == __version__:
            build = prepare(release, root, baseline=True)
            activate(root, build, None)
            return build
    except (OSError, ValueError, subprocess.SubprocessError, UpdateError, zipfile.BadZipFile):
        pass
    return None
