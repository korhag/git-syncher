"""Stable desktop entry point. Select an installed build before importing Flet."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

# The same launcher travels with each snapshot. Mutable data belongs to the
# original checkout even when the working directory is a staged build.
CODE = Path(__file__).resolve().parent
ROOT = (CODE.parents[2] if CODE.parent.name == "builds" and CODE.parent.parent.name == "data"
        and re.fullmatch(r"[0-9a-f]{32}", CODE.name) else CODE)


@dataclass(frozen=True)
class Build:
    directory: str
    environment: str
    version: str
    commit: str

    def __post_init__(self):
        for name in (self.directory, self.environment or self.directory):
            if not re.fullmatch(r"[0-9a-f]{32}", name):
                raise ValueError("Invalid build directory")

    def code(self, root: Path) -> Path:
        return root / "data" / "builds" / self.directory

    def python(self, root: Path, *, windowed=False) -> Path:
        env = (root / ".venv" if not self.environment else
               root / "data" / "builds" / self.environment / ".venv")
        if os.name == "nt":
            return env / "Scripts" / ("pythonw.exe" if windowed else "python.exe")
        return env / "bin" / "python"

    def command(self, root: Path, *, resume=False) -> list[str]:
        python = self.python(root, windowed=not resume)
        if not python.is_file():
            python = self.python(root)
        # Only the selected snapshot can provide app modules, even if the
        # caller has a different checkout on PYTHONPATH.
        return [str(python), "-I", "-B", str(self.code(root) / "launcher.py"),
                "--handoff" if resume else "--installed"]


def installed(root: Path) -> tuple[Build | None, Build | None]:
    try:
        state = json.loads((root / "data/builds/active.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, None
    return Build(**state["current"]), Build(**state["previous"]) if state["previous"] else None


def activate(root: Path, build: Build, previous: Build | None) -> None:
    path = root / "data/builds/active.json"
    temp = NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False)
    try:
        with temp:
            json.dump({"current": asdict(build), "previous": asdict(previous) if previous else None}, temp)
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(temp.name, path)
    finally:
        Path(temp.name).unlink(missing_ok=True)


def launch() -> None:
    sys.path.insert(0, str(CODE))
    if CODE == ROOT:
        current, previous = installed(ROOT)
        if not current:
            from app.core.updater import installBaseline
            current = installBaseline(ROOT)
        for build in (current, previous):
            if build:
                args = build.command(ROOT)
                if sys.argv[1:] == ["--restart"]:
                    args[-1] = "--restart"
                if (Path(args[0]).is_file() and Path(args[3]).is_file()
                        and (build.code(ROOT) / "app/main.py").is_file()):
                    if build != current:
                        activate(ROOT, build, None)
                    if os.name == "nt":
                        subprocess.Popen(args, cwd=build.code(ROOT))
                        return
                    os.execv(args[0], args)
        if current:
            raise SystemExit("The installed Git Syncher build is incomplete. Run the installer.")
    from app.main import launchApp
    launchApp()


if __name__ == "__main__":
    launch()
