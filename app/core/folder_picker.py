"""Local filesystem operations for the project folder browser."""
from __future__ import annotations

import os
import sys
from pathlib import Path


def expandFolderPath(raw: str) -> str:
    text = (raw or "").strip()
    if len(text) >= 2 and text[0] in ("'", '"') and text[-1] == text[0]:
        text = text[1:-1]
    if not text:
        return ""
    try:
        return str(Path(text).expanduser())
    except RuntimeError:
        return text  # Unknown ~user. Let the caller report an invalid location.


def folderPath(raw: str, parent: Path | None = None) -> Path:
    value = expandFolderPath(raw)
    if not value:
        raise ValueError("Enter a folder path.")
    return Path(os.path.abspath((parent or Path.cwd()) / value))


def listFolders(path: Path) -> list[Path]:
    folders = []
    with os.scandir(path) as entries:
        for entry in entries:
            try:
                if entry.is_dir():
                    folders.append(Path(entry.path))
            except OSError:
                # A broken link or inaccessible child shouldn't hide its siblings.
                continue
    return sorted(folders, key=lambda item: item.name.casefold())


def folderPlaces() -> list[Path]:
    home = Path.home()
    if sys.platform == "win32":
        if hasattr(os, "listdrives"):
            drives = os.listdrives()
        else:  # Python 3.10 and 3.11. Avoid probing unavailable network shares.
            import ctypes

            mask = ctypes.windll.kernel32.GetLogicalDrives()
            drives = [f"{chr(65 + i)}:/" for i in range(26) if mask & (1 << i)]
        return [home, *map(Path, drives)]

    places = [home, Path("/")]
    roots = [Path("/Volumes")] if sys.platform == "darwin" else [
        Path("/mnt"), Path("/media"), Path("/run/media") / home.name,
    ]
    for root in roots:
        try:
            places.extend(listFolders(root))
        except OSError:
            continue
    return list(dict.fromkeys(places))


def createFolder(parent: Path, name: str) -> Path:
    name = name.strip()
    if not name or name in (".", "..") or "/" in name or "\\" in name or Path(name).drive:
        raise ValueError("Enter a single folder name without a path.")
    child = parent / name
    child.mkdir()
    return child


def checkFolder(path: Path) -> None:
    # Recheck at confirmation in case a drive disconnected during browsing.
    with os.scandir(path) as entries:
        next(entries, None)
