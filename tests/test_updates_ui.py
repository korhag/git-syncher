import asyncio
from unittest.mock import Mock

import flet as ft
import pytest

from app import __version__
from app.core.settings import AppSettings
from app.core.shortcuts import ShortcutResult
from app.core.updater import Release, UpdateError
from app.ui import settings, updates
from app.ui.busy import BusyOverlay
from app.ui.dashboard import DashboardView

release = Release("9.0.0", "abcdef012345", "### Added\n\n- Release notes")


def dashboard():
    page = Mock(web=False, width=800, height=416)
    page._dialogs.controls = []
    page.run_task.side_effect = lambda fn, *a, **kw: asyncio.create_task(fn(*a, **kw))
    dash = DashboardView(page, Mock(projects=[]), Mock(), BusyOverlay(page),
                         Mock(), Mock(), on_updated=Mock())
    dash.build()
    return dash


def test_local_check_timer_manual_review_and_lock(monkeypatch):
    check = Mock(side_effect=[None, release, release, UpdateError("Check the commit")])
    monkeypatch.setattr(updates, "checkLocal", check)

    async def scenario():
        dash = dashboard()
        ui = dash.updates
        ui.start()
        await ui.task
        assert ui.button.content == "Up to date"
        assert 58 < ui.timer.when() - asyncio.get_running_loop().time() <= 60
        ui.check()
        await ui.task
        assert ui.button.content == "Update to v9.0.0"
        dash.page.show_dialog.assert_not_called()
        ui.button.on_click(None)
        await ui.task
        dialog = dash.page.show_dialog.call_args.args[0]
        assert dialog.scrollable and __version__ in dialog.title.value and release.version in dialog.title.value
        assert "Release notes" in dialog.content.controls[-1].value
        assert [a.content for a in dialog.actions] == ["Later", "Update now"]
        dialog.actions[0].on_click(None)
        assert not ui.applying and not dash.busy.busy
        ui.button.on_click(None)
        await ui.task
        assert ui.button.content == "Retry check"
        assert "Check the commit" in dash.page.show_dialog.call_args.args[0].content.value
        dash.dispose()
        assert ui.timer.cancelled() and ui.cancel.is_set()
        ui.check()
        assert check.call_count == 4

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["fail", "success", "lock"])
def test_update_waits_for_git_and_prevents_duplicate_clicks(monkeypatch, mode):
    build = Mock()
    prepare = Mock(return_value=build)
    transfer = Mock(side_effect=UpdateError("Unable to start") if mode == "fail" else None)
    cleanup = Mock()
    monkeypatch.setattr(updates, "prepare", prepare)
    monkeypatch.setattr(updates, "transfer", transfer)
    monkeypatch.setattr(updates, "discardUnused", cleanup)

    async def scenario():
        dash = dashboard()
        ui = dash.updates
        dash.scroll_offset = 71
        git_done = asyncio.Event()
        dash.pending["1"] = asyncio.create_task(git_done.wait())
        ui.apply(release)
        ui.apply(release)
        await asyncio.sleep(0)
        assert ui.applying and dash.busy.busy and not prepare.called
        if mode == "lock":
            dash.dispose()
        git_done.set()
        async with asyncio.timeout(2):
            while ui.applying:
                await asyncio.sleep(.01)
        assert not dash.busy.busy
        if mode == "lock":
            prepare.assert_not_called()
            transfer.assert_not_called()
            return
        prepare.assert_called_once()
        assert transfer.call_count == 1 and transfer.call_args.args[3]["scroll"] == 71
        if mode == "success":
            ui.on_updated.assert_called_once()
            cleanup.assert_not_called()
        else:
            ui.on_updated.assert_not_called()
            assert ui.button.content == "Retry update"
            cleanup.assert_called_once_with(build)

    asyncio.run(scenario())


@pytest.mark.parametrize("ok", [True, False])
def test_menu_repair_reports_result(monkeypatch, ok):
    outcome = ShortcutResult(ok, "Registered" if ok else "Access denied")
    monkeypatch.setattr(settings, "installShortcuts", lambda: outcome)
    view = settings.SettingsView(Mock(), AppSettings(), Mock(), Mock())
    asyncio.run(view.repair.on_click(None))
    assert view.feedback.value == outcome.message and view.feedback.visible
    assert not view.repair.disabled
    assert view.feedback.color == (ft.Colors.PRIMARY if ok else ft.Colors.ERROR)
