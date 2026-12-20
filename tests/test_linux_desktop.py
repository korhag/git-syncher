import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import main
from app.core import linux_desktop as desktop
from app.core.shortcuts import ShortcutResult


@pytest.fixture
def viewer(tmp_path, monkeypatch):
    import flet_desktop

    for name in ("FLET_VIEW_PATH", "FLET_PLATFORM", "FLET_FORCE_WEB_SERVER",
                 "FLET_DISPLAY_URL_PREFIX", "DISPLAY", "WAYLAND_DISPLAY"):
        monkeypatch.delenv(name, raising=False)
    root = tmp_path / "Git Syncher"
    (root / ".venv").mkdir(parents=True)
    cache = tmp_path / "Flet's cache"
    client = cache / "flet/flet"
    client.parent.mkdir(parents=True)
    client.write_bytes(b"original")
    client.chmod(0o700)
    monkeypatch.setattr(flet_desktop, "ensure_client_cached", lambda: cache)
    monkeypatch.setattr(main, "projectRoot", lambda: root)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(desktop, "installShortcuts", Mock(return_value=ShortcutResult(True, "")))
    monkeypatch.setattr(desktop.threading, "Thread", Mock())
    access = os.access
    monkeypatch.setattr(os, "access", lambda path, mode: path == "/bin/bash" or access(path, mode))
    return root, client


@pytest.mark.parametrize("session", ["DISPLAY", "WAYLAND_DISPLAY"])
def test_desktop_viewer_is_private_and_restart_gets_a_fresh_launch(viewer, monkeypatch, session):
    root, client = viewer
    monkeypatch.setenv(session, ":1" if session == "DISPLAY" else "wayland-0")
    directories = []

    def launch(target, assets_dir):
        assert assets_dir == str(root / "assets")
        assert "DISPLAY" in os.environ
        directory = Path(os.environ["FLET_VIEW_PATH"])
        directories.append(directory)
        script = (directory / "flet").read_text()
        assert 'exec -a git-syncher ' in script and script.endswith(' "$@"\n')
        assert "unset FLET_VIEW_PATH" in script
        (directory / "viewer.pid").write_text("123\n")
        target("page")

    def show(page):
        assert page == "page"
        assert "FLET_VIEW_PATH" not in os.environ
        assert ("DISPLAY" in os.environ) == (session == "DISPLAY")
        assert not directories[-1].exists()

    monkeypatch.setattr(main.ft, "run", launch)
    main.runApp(show)
    main.runApp(show)
    assert directories[0] != directories[1]
    assert client.read_bytes() == b"original"
    assert desktop.installShortcuts.call_count == 2
    if session == "DISPLAY":
        assert desktop.threading.Thread.call_args.kwargs["args"] == (123, root / "assets/icon.png")
        assert desktop.threading.Thread.return_value.start.call_count == 2
    else:
        desktop.threading.Thread.assert_not_called()


def test_launcher_failure_does_not_prevent_startup(viewer, monkeypatch):
    root, client = viewer
    client.unlink()
    monkeypatch.setenv("DISPLAY", ":1")
    desktop.installShortcuts.return_value = ShortcutResult(False, "Missing icon")
    run = Mock()
    monkeypatch.setattr(main.ft, "run", run)
    target = Mock()
    main.runApp(target)
    run.assert_called_once_with(target, assets_dir=str(root / "assets"))
    assert "FLET_VIEW_PATH" not in os.environ
    assert not list((root / ".venv").iterdir())


def test_flet_startup_error_restores_environment(viewer, monkeypatch):
    root, _ = viewer
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-1")
    monkeypatch.setattr(main.ft, "run", Mock(side_effect=RuntimeError("startup failed")))
    with pytest.raises(RuntimeError, match="startup failed"):
        main.runApp(Mock())
    assert "DISPLAY" not in os.environ
    assert "FLET_VIEW_PATH" not in os.environ
    assert not list((root / ".venv").iterdir())


def test_explicit_viewer_is_preserved(viewer, monkeypatch):
    root, _ = viewer
    monkeypatch.setenv("DISPLAY", ":1")
    monkeypatch.setenv("FLET_VIEW_PATH", "/custom")
    run = Mock()
    monkeypatch.setattr(main.ft, "run", run)
    target = Mock()
    main.runApp(target)
    run.assert_called_once_with(target, assets_dir=str(root / "assets"))
    assert os.environ["FLET_VIEW_PATH"] == "/custom"


def test_only_the_expected_viewer_receives_the_icon(monkeypatch):
    class BadWindow(Exception):
        pass

    x11 = SimpleNamespace(Xatom=SimpleNamespace(WINDOW=33, CARDINAL=6),
                          display=Mock(), error=SimpleNamespace(BadWindow=BadWindow))
    monkeypatch.setitem(sys.modules, "Xlib", x11)
    connection = x11.display.Display.return_value
    connection.intern_atom.side_effect = lambda name: name
    root = connection.screen.return_value.root
    root.get_full_property.side_effect = [None, SimpleNamespace(value=[1, 2, 3, 4])]
    closed, other, unrelated, ours = [Mock() for _ in range(4)]
    closed.get_full_property.side_effect = BadWindow
    for window, pid in [(other, 246), (unrelated, 123), (ours, 123)]:
        window.get_full_property.return_value = SimpleNamespace(value=[pid])
        window.get_wm_class.return_value = ("git-syncher", "Git-syncher")
    unrelated.get_wm_class.return_value = ("other", "Other")
    connection.create_resource_object.side_effect = [closed, other, unrelated, ours]
    monkeypatch.setattr(desktop.time, "sleep", Mock())
    monkeypatch.setattr(desktop, "_iconData", lambda _: [1, 1, 0xFF008080])
    desktop._setPanelIcon(123, Path("icon.png"))
    ours.change_property.assert_called_once_with("_NET_WM_ICON", 6, 32, [1, 1, 0xFF008080])
    for window in (closed, other, unrelated):
        window.change_property.assert_not_called()
    connection.close.assert_called_once()


def test_x11_icon_sizes_and_alpha():
    pytest.importorskip("PIL.Image")
    pixels = desktop._iconData(Path(__file__).resolve().parents[1] / "assets/icon.png")
    offset = 0
    for size in (16, 24, 32, 48, 64, 128):
        assert pixels[offset:offset + 2] == [size, size]
        offset += 2
        assert pixels[offset] < 0x01000000
        assert pixels[offset + size * size // 2 + size // 2] >> 24 == 255
        offset += size * size
    assert offset == len(pixels)
