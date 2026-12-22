from __future__ import annotations

import asyncio
from collections.abc import Iterator
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import flet as ft
import pytest

from app.core.actions import ActionOutcome
from app.core.git_service import GitService
from app.models.project import ProjectConfig
from app.ui.dashboard import DashboardView


def visible_controls(control: ft.Control) -> Iterator[ft.Control]:
    """Walk displayed dialog content, including its action buttons."""
    if not control.visible:
        return
    yield control
    content = getattr(control, "content", None)
    if isinstance(content, ft.Control):
        yield from visible_controls(content)
    for children in ("controls", "actions"):
        for child in getattr(control, children, []):
            yield from visible_controls(child)


def folder_field(dialog: ft.AlertDialog) -> ft.TextField:
    return next(
        c for c in visible_controls(dialog)
        if isinstance(c, ft.TextField) and c.label == "Folder path"
    )


def assert_pinned(dialog: ft.AlertDialog, control: ft.Control) -> None:
    """The control must remain visible when the project fields are scrolled."""
    assert not dialog.scrollable
    assert any(c is control for c in visible_controls(dialog))
    folder = folder_field(dialog)
    (fields,) = (
        c for c in visible_controls(dialog)
        if isinstance(c, ft.Column) and c.scroll
        and any(child is folder for child in visible_controls(c))
    )
    assert all(c is not control for c in visible_controls(fields))


@pytest.fixture
def dashboard() -> DashboardView:
    page = Mock(width=960, height=860)
    page.window.width, page.window.height = 960, 860
    store = Mock(accounts=[])
    store.findDuplicate.return_value = None
    git = Mock()
    git.isRepo.return_value = False
    git.resolveBranchForSave.return_value = "main"
    busy = Mock(busy=False)

    def run_work(_message, work, on_done):
        on_done(work(), None)
        return True

    busy.runOrSnack.side_effect = run_work
    return DashboardView(page, store, git, busy, Mock(), Mock())


def open_dialog(
    dashboard: DashboardView, existing: ProjectConfig | None = None
) -> ft.AlertDialog:
    dashboard.openAddProjectDialog(existing)
    return dashboard.page.show_dialog.call_args.args[0]


@pytest.mark.parametrize("size", [(960, 860), (800, 480)])
def test_add_shows_initialization_and_missing_path_feedback(dashboard, size):
    dashboard.page.width, dashboard.page.height = size
    dashboard.page.window.width, dashboard.page.window.height = size
    dialog = open_dialog(dashboard)
    init = next(c for c in visible_controls(dialog) if isinstance(c, ft.Checkbox))
    assert not init.value
    assert_pinned(dialog, init)

    save = next(c for c in visible_controls(dialog) if isinstance(c, ft.FilledButton))
    save.on_click(None)
    message = next(
        c for c in visible_controls(dialog)
        if isinstance(c, ft.Text) and "folder path" in (c.value or "").lower()
    )
    assert_pinned(dialog, message)
    dashboard.page.pop_dialog.assert_not_called()
    dashboard.busy.runOrSnack.assert_not_called()


def test_unchecked_non_repo_explains_save_and_allows_retry(dashboard, tmp_path):
    dialog = open_dialog(dashboard)
    folder = folder_field(dialog)
    folder.value = str(tmp_path)
    folder.on_blur(None)
    init = next(c for c in visible_controls(dialog) if isinstance(c, ft.Checkbox))
    save = next(c for c in visible_controls(dialog) if isinstance(c, ft.FilledButton))
    save.on_click(None)
    message = next(
        c for c in visible_controls(dialog)
        if isinstance(c, ft.Text) and "initialize git" in (c.value or "").lower()
    )
    assert_pinned(dialog, message)
    assert not save.disabled
    dashboard.git.initRepo.assert_not_called()
    dashboard.store.addProject.assert_not_called()
    dashboard.page.pop_dialog.assert_not_called()

    dashboard.git.initRepo.return_value = ActionOutcome("Initialized", "", success=True)
    dashboard.git.checkoutSavedBranch.return_value = ActionOutcome("Ready", "", success=True)
    dashboard.check = Mock()
    init.value = True
    save.on_click(None)
    dashboard.git.initRepo.assert_called_once_with(str(tmp_path), "main")
    dashboard.store.addProject.assert_called_once()
    dashboard.check.assert_called_once_with(dashboard.store.addProject.call_args.args[0])
    dashboard.page.pop_dialog.assert_called_once()


def test_initialization_visibility_follows_mode_and_selected_folder(dashboard, tmp_path):
    dialog = open_dialog(dashboard)
    init = next(c for c in visible_controls(dialog) if isinstance(c, ft.Checkbox))
    tabs = next(c for c in visible_controls(dialog) if isinstance(c, ft.Tabs))

    def switch_tab(index):
        tabs.selected_index = index
        tabs.on_change(SimpleNamespace(control=tabs))

    switch_tab(1)
    assert all(c is not init for c in visible_controls(dialog))
    switch_tab(0)
    assert_pinned(dialog, init)

    dashboard.git.isRepo.return_value = True
    dashboard.git.detectRemoteUrl.return_value = ""
    dashboard.git.suggestBranchNames.return_value = ["main"]
    dashboard.git.detectLocalUser.return_value = ("", "")
    folder = folder_field(dialog)
    folder.value = str(tmp_path)
    folder.on_blur(None)
    assert all(c is not init for c in visible_controls(dialog))
    switch_tab(1)
    switch_tab(0)
    assert all(c is not init for c in visible_controls(dialog))

    project = ProjectConfig(
        id="p", name="Project", path=str(tmp_path), default_branch="main"
    )
    edit = open_dialog(dashboard, existing=project)
    assert all(not isinstance(c, ft.Checkbox) for c in visible_controls(edit))


def browse(dashboard, dialog):
    button = next(c for c in visible_controls(dialog) if c.tooltip == "Browse for a folder")
    button.on_click(None)
    return dashboard.page.show_dialog.call_args.args[0].on_dismiss.__self__


@pytest.mark.parametrize("editing", [False, True])
def test_browse_cancel_then_confirm_once(dashboard, tmp_path, editing, monkeypatch):
    monkeypatch.setattr(ft.KeyboardListener, "focus", AsyncMock())
    target = tmp_path / "MyNotes"
    target.mkdir()
    project = ProjectConfig(id="p", path=str(tmp_path), name="Draft", default_branch="main")
    dialog = open_dialog(dashboard, project if editing else None)
    field = folder_field(dialog)
    field.value = f'"{tmp_path}"'
    name = next(c for c in visible_controls(dialog) if getattr(c, "label", "") == "Display name")
    name.value = "Draft"

    async def run():
        field.on_blur(None)
        picker = browse(dashboard, dialog)
        await picker.task
        assert picker.current == tmp_path
        picker.cancel()
        assert field.value == f'"{tmp_path}"' and name.value == "Draft"
        dashboard.git.isRepo.assert_not_called()
        picker = browse(dashboard, dialog)
        await picker.task
        row = picker.listing.controls[0]
        await row.on_tap(SimpleNamespace(control=row))
        assert field.value == f'"{tmp_path}"'
        picker.confirm.on_click(None)
        await picker.task
        assert field.value == str(target) and name.value == "Draft"
        dashboard.git.isRepo.assert_called_once_with(str(target))
        dashboard.store.addProject.assert_not_called()
        dashboard.busy.runOrSnack.assert_not_called()

    asyncio.run(run())


def test_clone_picker_rejects_hidden_files_and_creates_empty_folder(dashboard, tmp_path, monkeypatch):
    monkeypatch.setattr(ft.TextField, "focus", AsyncMock())
    dashboard.git.isEmptyDirectory.side_effect = GitService.isEmptyDirectory
    (tmp_path / ".hidden").touch()
    dialog = open_dialog(dashboard)
    field = folder_field(dialog)
    tabs = next(c for c in visible_controls(dialog) if isinstance(c, ft.Tabs))
    tabs.selected_index = 1
    tabs.on_change(SimpleNamespace(control=tabs))
    field.value = str(tmp_path)

    async def run():
        p = browse(dashboard, dialog)
        await p.task
        p.confirm.on_click(None)
        await p.task
        assert "empty folder" in p.status.value and not p.closed
        await p.new_label.on_click(None)
        p.name.value = "Clone"
        p.name.on_submit(None)
        await p.task
        await p.task
        assert p.current == tmp_path / "Clone"
        dashboard.git.isRepo.return_value = True
        p.confirm.on_click(None)
        await p.task
        assert "Git repo" in p.status.value and not p.closed
        p.cancel()
        assert field.value == str(tmp_path) and (tmp_path / "Clone").is_dir()
        dashboard.git.isRepo.return_value = False
        p = browse(dashboard, dialog)
        await p.task
        p._select(tmp_path / "Clone")
        p.confirm.on_click(None)
        await p.task
        assert field.value == str(tmp_path / "Clone")
        dashboard.git.cloneRepo.assert_not_called()
        assert tabs.selected_index == 1

    asyncio.run(run())
