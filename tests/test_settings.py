import asyncio
import json
from unittest.mock import AsyncMock, Mock

import flet as ft
import pytest

from app import __version__
from app.core import refresh
from app.core.settings import AppSettings, SettingsStore
from app.core.store import VaultStore
from app.core.vault_registry import VaultRegistry
from app.main import GitSyncherApp
from app.models.project import ProjectConfig, ProjectStatus, SuggestedAction
from app.ui.settings import SettingsView


@pytest.mark.parametrize("minutes", [0, 1, 5, 120])
def test_settings_round_trip(tmp_path, minutes):
    store = SettingsStore(tmp_path / "data")
    assert store.load().refresh_interval_minutes == 5
    assert not store.path.exists()
    store.save(AppSettings(minutes))
    assert SettingsStore(tmp_path / "data").load().refresh_interval_minutes == minutes


@pytest.mark.parametrize("bad", [None, False, True, -1, 121, 1.5, "2"])
def test_invalid_saved_interval_uses_default(tmp_path, bad):
    store = SettingsStore(tmp_path)
    store.path.write_text(json.dumps({"refresh_interval_minutes": bad}), encoding="utf-8")
    assert store.load() == AppSettings(5)
    with pytest.raises(ValueError):
        AppSettings(bad)


@pytest.mark.parametrize("contents", ["", "{broken", "[]", "{}", "null"])
def test_unreadable_settings_are_not_overwritten_on_load(tmp_path, contents):
    store = SettingsStore(tmp_path)
    store.path.write_text(contents, encoding="utf-8")
    assert store.load() == AppSettings(5)
    assert store.path.read_text(encoding="utf-8") == contents


@pytest.mark.parametrize("value", ["", " ", "1.5", "-1", "+1", "121", "1_0", "abc"])
def test_invalid_entry_shows_error_without_saving(value):
    save = Mock()
    view = SettingsView(Mock(), AppSettings(), save, Mock())
    view.interval.value = value
    view.interval.on_submit(None)
    save.assert_not_called()
    assert "0 to 120" in view.interval.error
    view.interval.value = "1"
    view.interval.on_change(None)
    assert not view.interval.error
    view.interval.on_submit(None)
    save.assert_called_once_with(AppSettings(1))


def controls(control):
    yield control
    if isinstance(getattr(control, "content", None), ft.Control):
        yield from controls(control.content)
    for child in getattr(control, "controls", []):
        yield from controls(child)


def find(app, kind, **fields):
    return next(c for c in controls(app.root_content) if isinstance(c, kind)
                and all(getattr(c, key) == value for key, value in fields.items()))


@pytest.fixture
def make_app(tmp_path, monkeypatch):
    monkeypatch.setattr("app.main.VaultRegistry", lambda: VaultRegistry(tmp_path))
    monkeypatch.setattr("app.main.VaultStore", lambda: VaultStore(tmp_path / "vault.enc"))
    monkeypatch.setattr("app.main.fitWindowToScreen", Mock())
    monkeypatch.setattr("app.main.GitService", Mock())

    def make(width=960, height=860):
        page = Mock(width=width, height=height)
        page.pop_dialog.return_value = None
        page._dialogs.controls = []
        return GitSyncherApp(page)

    return make


@pytest.mark.parametrize("size", [(960, 860), (800, 480), (360, 400)])
def test_settings_navigation_save_back_and_restart(make_app, size):
    app = make_app(*size)
    find(app, ft.Text, value=f"v{__version__}")
    app.showDashboard()
    dashboard = app.dashboard
    find(app, ft.Text, value=f"v{__version__}")
    find(app, ft.IconButton, tooltip="Settings").on_click(None)
    field = find(app, ft.TextField)
    assert field.value == "5"
    field.value = "75"
    find(app, ft.IconButton, tooltip="Back").on_click(None)
    assert not app.settings_store.path.exists()
    find(app, ft.IconButton, tooltip="Settings").on_click(None)
    field = find(app, ft.TextField)
    assert field.value == "5"
    field.value = "120"
    find(app, ft.FilledButton, content="Save").on_click(None)
    assert app.dashboard is dashboard
    assert app.settings == AppSettings(120)
    assert make_app().settings == app.settings
    assert dashboard._auto_timer is None  # No projects yet.


def test_failed_write_keeps_previous_preference_and_draft(make_app, monkeypatch):
    app = make_app()
    app.showDashboard()
    app.showSettings()
    find(app, ft.TextField).value = "0"
    find(app, ft.FilledButton, content="Save").on_click(None)
    app.showSettings()
    field = find(app, ft.TextField)
    field.value = "7"
    monkeypatch.setattr("app.core.settings.os.replace", Mock(side_effect=PermissionError))
    find(app, ft.FilledButton, content="Save").on_click(None)
    assert field.value == "7" and "Could not save" in field.error
    assert app.settings == app.settings_store.load() == AppSettings(0)
    assert not app.settings_store.path.with_suffix(".json.tmp").exists()


@pytest.fixture
def checks(monkeypatch):
    async def check(_git, project, _detail):
        return ProjectStatus(project.id, is_repo=True, dirty=True,
                             suggested_action=SuggestedAction.COMMIT), []

    worker = AsyncMock(side_effect=check)
    monkeypatch.setattr(refresh, "runCheck", worker)
    return worker


async def finish(dashboard):
    await asyncio.gather(*dashboard.pending.values(), return_exceptions=True)
    await asyncio.sleep(0)


def test_zero_across_vaults_preserves_manual_detail_and_close_checks(make_app, checks):
    async def scenario():
        app = make_app()
        app.showDashboard()
        app.showSettings()
        find(app, ft.TextField).value = "0"
        find(app, ft.FilledButton, content="Save").on_click(None)
        app.lockVault()
        other = app.registry.add("Other")
        app.store.selectVault(app.registry.pathFor(other))
        app.store.projects = [ProjectConfig("a", "Alpha", "path-a")]
        app.showDashboard()
        dash = app.dashboard
        assert not dash.pending and not dash.statuses and dash._auto_timer is None
        dash.refresh_button.on_click(None)
        await finish(dash)
        assert checks.await_count == 1 and dash._auto_timer is None
        app.showProjectDetail("a")
        await finish(dash)
        assert checks.await_count == 2 and checks.await_args.args[2] is True
        app.showDashboard()
        app._beginCloseCheck()
        await finish(dash)
        assert checks.await_count == 3 and app._close_prompt_open
        app.page.show_dialog.call_args.args[0].actions[-1].on_click(None)
        assert not app._close_prompt_open and dash._auto_timer is None

    asyncio.run(scenario())


def test_auto_refresh_timing_and_guards(make_app, checks, monkeypatch):
    async def scenario():
        loop = asyncio.get_running_loop()
        now = loop.time()
        monkeypatch.setattr(loop, "time", lambda: now)

        async def advance(seconds):
            nonlocal now
            now += seconds
            # Let due timer callbacks and their Git worker tasks run.
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            await finish(dash)

        app = make_app()
        app.store.projects = [ProjectConfig("a", "Alpha", "a"), ProjectConfig("b", "Beta", "b")]
        app.showDashboard()
        dash = app.dashboard
        assert len(dash.pending) == 2 and dash._auto_timer is None
        await finish(dash)
        assert checks.await_count == 2
        app.page.window.minimized = True
        await advance(299)
        assert checks.await_count == 2
        await advance(1)
        assert checks.await_count == 4
        app.page.run_task.assert_not_called()  # No automatic scroll for pending work.

        app.busy.show("Working")
        await advance(300)
        app.busy.hide()
        modal = ft.AlertDialog(open=True, modal=True)
        app.page._dialogs.controls = [modal]
        await advance(300)
        assert checks.await_count == 4
        modal.open = False
        app.page._dialogs.controls.append(ft.SnackBar(content=ft.Text("Saved"), open=True))
        await advance(300)
        assert checks.await_count == 6

        await advance(290)
        previous = dash._auto_timer
        dash.refresh_button.on_click(None)
        assert previous.cancelled() and dash._auto_timer is None
        await finish(dash)
        await advance(10)
        assert checks.await_count == 8
        app.page.run_task.assert_called_once_with(dash.card_grid.scroll_to, offset=0)
        app.showSettings()
        await advance(300)
        assert checks.await_count == 8
        find(app, ft.TextField).value = "1"
        find(app, ft.FilledButton, content="Save").on_click(None)
        await advance(60)
        assert checks.await_count == 10
        app.showProjectDetail("a")
        await finish(dash)
        await advance(60)
        assert checks.await_count == 11 and dash._auto_timer is None
        app.showDashboard()
        await advance(60)
        assert checks.await_count == 13
        app.lockVault()
        await advance(60)
        assert checks.await_count == 13 and dash._auto_timer is None

    asyncio.run(scenario())


def test_cancel_navigation_and_close_never_overlap_checks(make_app, checks):
    async def scenario():
        app = make_app()
        app.store.projects = [ProjectConfig("a", "Alpha", "a")]
        app.showDashboard()
        dash = app.dashboard
        dash.cancel()
        await finish(dash)
        assert dash.statuses["a"].unverified and dash._auto_timer is not None
        dash.refresh_button.on_click(None)
        app.showSettings()
        await finish(dash)
        assert dash._auto_timer is None
        app.page.run_task.assert_not_called()
        app.showDashboard()
        dash.refreshAll()
        app._beginCloseCheck()
        await finish(dash)
        assert checks.await_count == 2  # Closing reused the pending check.
        assert app._close_prompt_open and dash._auto_timer is None
        app.page.show_dialog.call_args.args[0].actions[-1].on_click(None)
        assert dash._auto_timer is not None
        app.lockVault()

    asyncio.run(scenario())
