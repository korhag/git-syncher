from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import flet as ft
import pytest

from app.core.folder_picker import createFolder, expandFolderPath, folderPath, folderPlaces, listFolders
from app.ui.folder_picker import FolderPicker


# ------------------------------------------------------------
# Tests: folder paths and navigation
# ------------------------------------------------------------
class TestFolderPicker:
    # --------------------------------------------------------
    # Method: testExpandHomeAndQuotes
    # --------------------------------------------------------
    def testExpandHomeAndQuotes(self) -> None:
        expanded = expandFolderPath("~/Projects/demo")
        assert Path(expanded) == Path.home() / "Projects" / "demo"
        assert expandFolderPath('  "/tmp/repo"  ') == str(Path("/tmp/repo"))
        assert expandFolderPath("") == ""


def test_directory_listing_and_places(tmp_path):
    for name in ("z", ".hidden", "A", "a folder", "O'Brien"):
        (tmp_path / name).mkdir()
    (tmp_path / "file").touch()
    assert [p.name for p in listFolders(tmp_path)] == [".hidden", "A", "a folder", "O'Brien", "z"]
    assert folderPath('"a folder"', tmp_path) == tmp_path / "a folder"
    assert folderPath("..", tmp_path) == tmp_path.parent
    assert folderPlaces()[0] == Path.home()


@pytest.mark.parametrize("name", ["", " ", ".", "..", "../escape", "a/b", r"a\b"])
def test_create_only_one_child(tmp_path, name):
    with pytest.raises(ValueError):
        createFolder(tmp_path, name)
    assert not list(tmp_path.iterdir())


async def show_picker(path):
    page = Mock(width=960, height=860, on_keyboard_event=None, on_resize=None)
    picker = FolderPicker(page, Mock(), Mock(focus=AsyncMock()))
    picker.show(str(path))
    await picker.task
    await picker.places_task
    return picker


def test_selection_and_navigation(tmp_path, monkeypatch):
    folder = createFolder(tmp_path, "MyNotes")
    monkeypatch.setattr(ft.KeyboardListener, "focus", AsyncMock())
    monkeypatch.setattr(ft.ListView, "scroll_to", AsyncMock())

    async def run():
        picker = await show_picker(tmp_path)
        row = picker.listing.controls[0]
        await row.on_tap(SimpleNamespace(control=row))
        assert picker.selected == folder and picker.current == tmp_path
        assert picker.status.value == str(folder)
        picker.on_select.assert_not_called()
        row.on_double_tap(None)
        await picker.task
        assert picker.current == folder and picker.selected is None
        await picker.keys.on_key_down(SimpleNamespace(key="Backspace"))
        await picker.task
        await picker.keys.on_key_down(SimpleNamespace(key="Arrow Down"))
        assert picker.selected == folder
        await picker.keys.on_key_down(SimpleNamespace(key="Enter"))
        await picker.task
        picker.confirm.on_click(None)
        picker.confirm.on_click(None)
        await picker.task
        picker.on_select.assert_called_once_with(str(folder))
        picker.page.pop_dialog.assert_called_once()
        assert picker.page.on_resize is None and picker.page.on_keyboard_event is None
        await picker.dialog.on_dismiss(None)
        picker.return_focus.focus.assert_awaited_once()

    asyncio.run(run())


def test_filter_and_resize_preserve_explicit_choice(tmp_path, monkeypatch):
    paths = [tmp_path / f"Project{i}" for i in range(2500)]
    monkeypatch.setattr("app.ui.folder_picker.listFolders", lambda _: paths)

    async def run():
        p = await show_picker(tmp_path)
        assert len(p.listing.controls) == 101
        p.listing.controls[-1].on_click(None)
        assert len(p.listing.controls) == 201
        p.search.value = "PROject2499"
        p.search.on_change(None)
        assert p.matches == [paths[-1]]
        p._select(paths[-1])
        p.grip.on_pan_update(SimpleNamespace(global_delta=ft.Offset(-60, -30)))
        assert (p.body.width, p.body.height) == (600, 470)
        p.maximize.on_click(None)
        assert p.body.width > 600 and not p.grip.visible
        p.maximize.on_click(None)
        assert p.body.width == 600
        for w, h in [(800, 480), (360, 400), (320, 320)]:
            p.page.width, p.page.height = w, h
            p.page.on_resize(None)
            assert p.body.width < w and p.body.height < h
            assert p.confirm.visible and p.selected == paths[-1]
        assert p.places_button.visible
        p.cancel()
        p.on_select.assert_not_called()

    asyncio.run(run())


def test_slow_scan_does_not_block_escape_or_change_form(tmp_path, monkeypatch):
    started, release = threading.Event(), threading.Event()

    def slow(_):
        started.set()
        release.wait(timeout=3)
        return [tmp_path / "late"]

    async def run():
        picker = await show_picker(tmp_path)
        monkeypatch.setattr("app.ui.folder_picker.listFolders", slow)
        picker._load(tmp_path)
        assert await asyncio.to_thread(started.wait, 2)
        escape = picker.page.on_keyboard_event
        escape(SimpleNamespace(key="Escape"))
        escape(SimpleNamespace(key="Escape"))
        picker.page.pop_dialog.assert_called_once()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await picker.task
        assert not picker.folders
        picker.on_select.assert_not_called()

    asyncio.run(run())


def test_missing_and_inaccessible_locations(tmp_path, monkeypatch):
    folder = createFolder(tmp_path, "gone")

    async def run():
        p = await show_picker(tmp_path)
        p._select(folder)
        folder.rmdir()
        p.confirm.on_click(None)
        await p.task
        assert "unavailable" in p.status.value
        p.on_select.assert_not_called()
        monkeypatch.setattr("app.ui.folder_picker.listFolders", Mock(side_effect=PermissionError()))
        p.address.value = str(tmp_path)
        p.address.on_submit(None)
        await p.task
        assert "Access denied" in p.status.value and p.confirm.disabled
        p.cancel()

    asyncio.run(run())
