"""Give the stock Flet GTK viewer a per-application identity on Linux."""

from __future__ import annotations

import logging
import os
import shlex
import tempfile
import threading
import time
from contextlib import ExitStack
from pathlib import Path

import flet as ft

from app.core.shortcuts import LINUX_APP_ID, LINUX_WM_CLASS, installShortcuts

_logger = logging.getLogger(__name__)


def _iconData(path: Path) -> list[int]:
    """EWMH expects width, height and packed 32-bit ARGB for each size."""
    from PIL import Image

    values = []
    with Image.open(path) as source:
        image = source.convert("RGBA")
        for size in (16, 24, 32, 48, 64, 128):
            tile = image.resize((size, size), Image.Resampling.LANCZOS)
            values.extend((size, size))
            values.extend((a << 24) | (r << 16) | (g << 8) | b
                          for r, g, b, a in tile.get_flattened_data())
    return values


def _setPanelIcon(pid: int, icon: Path) -> None:
    """Some X11 panels read only the window property, ignoring desktop files."""
    try:
        from Xlib import Xatom, display, error

        connection = display.Display()
        try:
            root = connection.screen().root
            clients = connection.intern_atom("_NET_CLIENT_LIST")
            owner = connection.intern_atom("_NET_WM_PID")
            # The viewer may connect to Python before the window manager maps it.
            for _ in range(12):
                windows = root.get_full_property(clients, Xatom.WINDOW)
                for xid in windows.value if windows else ():
                    window = connection.create_resource_object("window", xid)
                    try:
                        prop = window.get_full_property(owner, Xatom.CARDINAL)
                        if not prop or list(prop.value) != [pid]:
                            continue
                        if window.get_wm_class() not in (
                            (LINUX_APP_ID, LINUX_WM_CLASS), ("flet", "Flet"),
                        ):
                            continue
                        window.change_property(connection.intern_atom("_NET_WM_ICON"),
                                               Xatom.CARDINAL, 32, _iconData(icon))
                        connection.sync()
                        return
                    except error.BadWindow:
                        continue  # A window was closed during enumeration.
                time.sleep(0.2)
        finally:
            connection.close()
    except Exception as exc:
        # The desktop entry still works without X11 or optional image support.
        _logger.warning("Could not set the X11 window icon: %s", exc)


def _prepareViewer(directory: Path) -> Path:
    """Use Flet's viewer override without changing the shared client or its files."""
    import flet_desktop

    client = flet_desktop.ensure_client_cached() / "flet" / "flet"
    if not client.is_file() or not os.access(client, os.X_OK):
        raise OSError(f"Flet viewer unavailable: {client}")
    launcher = directory / "flet"
    pid_file = directory / "viewer.pid"
    # GTK 3 derives its Wayland app_id and X11 class from argv[0]. exec keeps
    # the PID, the Flet lifecycle and all viewer arguments (including assets).
    launcher.write_text(
        "#!/bin/bash\n"
        "unset FLET_VIEW_PATH\n"
        'if [[ -z "$DISPLAY" ]]; then unset DISPLAY; fi\n'
        f'echo "$$" > {shlex.quote(str(pid_file))}\n'
        f'exec -a {LINUX_APP_ID} {shlex.quote(str(client))} "$@"\n',
        encoding="utf-8", newline="\n",
    )
    launcher.chmod(0o700)
    if not os.access(launcher, os.X_OK) or not os.access("/bin/bash", os.X_OK):
        raise OSError("Cannot execute the Linux viewer launcher")
    return pid_file


def runLinux(target, root: Path, *, hidden=False) -> None:
    """Repair old installations and brand only this launch of the desktop client."""
    from launcher import CODE, ROOT
    assets = str((CODE if CODE != ROOT else root) / "assets")
    options = {"view": ft.AppView.FLET_APP_HIDDEN} if hidden else {}
    if (not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
            or os.environ.get("FLET_FORCE_WEB_SERVER")
            or "FLET_PLATFORM" in os.environ or "FLET_DISPLAY_URL_PREFIX" in os.environ):
        ft.run(target, assets_dir=assets, **options)
        return

    if not hidden:
        shortcut = installShortcuts(root)
        if not shortcut.ok:
            _logger.warning("%s", shortcut.message)
    if "FLET_VIEW_PATH" in os.environ:
        ft.run(target, assets_dir=assets, **options)
        return

    with ExitStack() as startup:
        if "DISPLAY" not in os.environ:
            # Flet 0.86 treats an absent DISPLAY as a headless server even if
            # WAYLAND_DISPLAY is present. The launcher unsets it before GTK runs.
            os.environ["DISPLAY"] = ""
            startup.callback(os.environ.pop, "DISPLAY", None)
        try:
            directory = startup.enter_context(tempfile.TemporaryDirectory(
                dir=root / ".venv", prefix="git-syncher-", ignore_cleanup_errors=True,
            ))
            pid_file = _prepareViewer(Path(directory))
        except Exception as exc:
            _logger.warning("Using the default Flet viewer: %s", exc)
            ft.run(target, assets_dir=assets, **options)
            return

        os.environ["FLET_VIEW_PATH"] = directory
        startup.callback(os.environ.pop, "FLET_VIEW_PATH", None)

        def ready(page: ft.Page):
            if os.environ.get("DISPLAY"):
                try:
                    pid = int(pid_file.read_text(encoding="ascii"))
                    threading.Thread(
                        target=_setPanelIcon, args=(pid, Path(assets) / "icon.png"), daemon=True,
                    ).start()
                except (OSError, ValueError, RuntimeError) as exc:
                    _logger.warning("Could not identify the Flet viewer: %s", exc)
            # A restart must never inherit this viewer's path or PID.
            startup.close()
            target(page)

        ft.run(ready, assets_dir=assets, **options)
