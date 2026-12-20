from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Optional

from app.core import windows_shortcut
from launcher import ROOT

APP_NAME = "Git Syncher"
APP_USER_MODEL_ID = "GitSyncher.Desktop"
LINUX_APP_ID = "git-syncher"
LINUX_DESKTOP_NAME = f"{LINUX_APP_ID}.desktop"
# GTK 3 capitalizes the first letter of the program name for the X11 class.
LINUX_WM_CLASS = LINUX_APP_ID.capitalize()


# ------------------------------------------------------------
# Class: ShortcutResult
# Purpose: Outcome of writing the Start Menu / application menu icon.
# ------------------------------------------------------------
@dataclass
class ShortcutResult:
    ok: bool
    message: str
    path: Optional[Path] = None
    skipped: bool = False


# ------------------------------------------------------------
# Function: projectRoot
# Purpose: Repo root (folder that contains run.bat / run.sh).
# ------------------------------------------------------------
def projectRoot() -> Path:
    return ROOT


# ------------------------------------------------------------
# Function: consolePython
# Purpose: Venv interpreter for pip and scripts (python.exe, not pythonw).
# ------------------------------------------------------------
def consolePython(root: Path) -> Optional[Path]:
    if os.name == "nt":
        python = root / ".venv" / "Scripts" / "python.exe"
    else:
        python = root / ".venv" / "bin" / "python"
    if python.is_file():
        return python
    return None


# ------------------------------------------------------------
# Function: launcherPython
# Purpose: Interpreter the menu icon should start. Prefers pythonw on Windows.
# ------------------------------------------------------------
def launcherPython(root: Path) -> Optional[Path]:
    if os.name == "nt":
        return _windowsLauncher(root)
    return consolePython(root)


# ------------------------------------------------------------
# Function: _windowsLauncher
# Purpose: pythonw/python path used by the Windows shortcut, even if tests
#          call this on another operating system.
# ------------------------------------------------------------
def _windowsLauncher(root: Path) -> Optional[Path]:
    pythonw = root / ".venv" / "Scripts" / "pythonw.exe"
    if pythonw.is_file():
        return pythonw
    python = root / ".venv" / "Scripts" / "python.exe"
    if python.is_file():
        return python
    return None


# ------------------------------------------------------------
# Function: _unixLauncher
# Purpose: venv python path used by the Linux .desktop file.
# ------------------------------------------------------------
def _unixLauncher(root: Path) -> Optional[Path]:
    python = root / ".venv" / "bin" / "python"
    if python.is_file():
        return python
    return None


# ------------------------------------------------------------
# Function: _desktopQuote
# Purpose: Quote one Exec argument for a .desktop file.
# ------------------------------------------------------------
def _desktopQuote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def ensureWindowsShortcut(root: Path) -> ShortcutResult:
    """Register this checkout and repair shortcuts created by earlier versions."""
    root = root.resolve()
    python = _windowsLauncher(root)
    if python is None:
        return ShortcutResult(ok=False, message="Virtual environment was not found.")
    if not (root / "launcher.py").is_file():
        return ShortcutResult(ok=False, message="Git Syncher launcher.py is missing. Restore the app folder.")
    icon = root / "assets" / "icon.ico"
    if not icon.is_file():
        return ShortcutResult(ok=False, message=f"The Git Syncher icon is missing: {icon}")

    try:
        link_path = windows_shortcut.programsFolder() / f"{APP_NAME}.lnk"
        windows_shortcut.ensureLink(
            link_path,
            windows_shortcut.Link(
                target=python,
                working_directory=root,
                arguments="-I launcher.py",
                icon=icon,
                description=APP_NAME,
                app_id=APP_USER_MODEL_ID,
            ),
        )
    except OSError as exc:
        return ShortcutResult(ok=False, message=f"Could not register the Start Menu shortcut: {exc}")
    return ShortcutResult(ok=True, message=f"Start Menu shortcut: {link_path}", path=link_path)


def _writeIfChanged(path: Path, content: bytes) -> bool:
    """Leave valid menu entries alone and never expose a partially written file."""
    if path.is_file() and path.read_bytes() == content:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = NamedTemporaryFile(dir=path.parent, delete=False)
    staging = Path(temp.name)
    try:
        with temp:
            temp.write(content)
        staging.replace(path)
    finally:
        staging.unlink(missing_ok=True)
    return True


def _installLinux(root: Path) -> ShortcutResult:
    if not (root / "launcher.py").is_file():
        return ShortcutResult(ok=False, message="Git Syncher launcher.py is missing. Restore the app folder.")
    python = _unixLauncher(root)
    if python is None:
        return ShortcutResult(
            ok=False,
            message="Virtual environment was not found, so the application menu shortcut was not created.",
        )

    data = Path(os.environ.get("XDG_DATA_HOME", ""))
    if not data.is_absolute():
        data = Path.home() / ".local" / "share"
    applications = data / "applications"
    desktop_path = applications / LINUX_DESKTOP_NAME
    icon_path = root / "assets" / "icon.png"
    theme = data / "icons" / "hicolor"
    installed_icon = theme / "512x512" / "apps" / f"{LINUX_APP_ID}.png"
    if not icon_path.is_file():
        return ShortcutResult(ok=False, message=f"The Git Syncher icon is missing: {icon_path}")

    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Version=1.1",
        f"Name={APP_NAME}",
        "Comment=Track and sync local Git projects",
        f"Exec={_desktopQuote(str(python))} -I {_desktopQuote(str(root / 'launcher.py'))}",
        f"Path={root}",
        "Terminal=false",
        "Categories=Development;RevisionControl;",
        "GenericName=Git repository manager",
        "Keywords=sync;version control;pull;push;commit;",
        "StartupNotify=true",
        f"StartupWMClass={LINUX_WM_CLASS}",
        f"Icon={LINUX_APP_ID}",
    ]
    content = "\n".join(lines) + "\n"

    try:
        if _writeIfChanged(installed_icon, icon_path.read_bytes()):
            # Notify icon theme caches even if only the PNG contents changed.
            os.utime(theme, None)
        changed = _writeIfChanged(desktop_path, content.encode("utf-8"))
    except OSError as exc:
        return ShortcutResult(
            ok=False,
            message=f"Could not write the application menu shortcut: {exc}",
        )

    updater = shutil.which("update-desktop-database") if changed else None
    if updater:
        try:
            subprocess.run(
                [updater, str(applications)],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass

    return ShortcutResult(
        ok=True,
        message="Git Syncher is registered in the applications menu. Look under Programming on Raspberry Pi OS.",
        path=desktop_path,
    )


# ------------------------------------------------------------
# Function: installShortcuts
# Purpose: Create or refresh the menu icon for this install.
#          Running it again rewrites the paths (safe after a move).
# Input: root - repo folder. Defaults to this checkout.
# ------------------------------------------------------------
def installShortcuts(root: Optional[Path] = None) -> ShortcutResult:
    folder = (root or projectRoot()).resolve()
    if os.name == "nt":
        return ensureWindowsShortcut(folder)
    if sys.platform == "darwin":
        return ShortcutResult(
            ok=False,
            skipped=True,
            message="Shortcuts are not installed on macOS.",
        )
    if sys.platform.startswith("linux"):
        return _installLinux(folder)
    return ShortcutResult(
        ok=False,
        skipped=True,
        message="Shortcuts are not supported on this system.",
    )


# ------------------------------------------------------------
# Function: main
# Purpose: CLI used by scripts/install.bat and scripts/install.sh.
# Output: int - 0 when the icon was written or this OS is skipped.
# ------------------------------------------------------------
def main() -> int:
    result = installShortcuts()
    print(result.message)
    if result.ok or result.skipped:
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
