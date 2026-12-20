from __future__ import annotations

import logging
import os
import sys
import time

import flet as ft

from app import __version__
from launcher import CODE, ROOT
from app.core.close_check import closeWarningMessage, unsyncedProjectNames
from app.core.git_service import GitService
from app.core.instance_lock import (
    acquireAppLock,
    getAppLock,
    releaseAppLock,
    showAlreadyRunningAndExit,
)
from app.core.settings import AppSettings, SettingsStore
from app.core.shortcuts import APP_NAME, APP_USER_MODEL_ID, ensureWindowsShortcut, projectRoot
from app.core.store import VaultStore
from app.core.vault_registry import VaultRegistry
from app.core.windows_activation import WindowsActivation, requestActivation
from app.models.project import ProjectStatus
from app.ui.busy import BusyOverlay
from app.ui.dashboard import DashboardView
from app.ui.dialogs import Dialogs
from app.ui.layout import fitWindowToScreen
from app.ui.project_detail import ProjectDetailView
from app.ui.settings import SettingsView
from app.ui.unlock import UnlockView

_logger = logging.getLogger(__name__)


# ------------------------------------------------------------
# Class: GitSyncherApp
# Purpose: Top-level window routing for the vault and app settings.
# ------------------------------------------------------------
class GitSyncherApp:
    # --------------------------------------------------------
    # Method: __init__
    # Purpose: Create the vault registry, store, and git service.
    # --------------------------------------------------------
    def __init__(self, page: ft.Page, *, restoring=False) -> None:
        self.page = page
        self.registry = VaultRegistry()
        self.settings_store = SettingsStore(self.registry.data_dir)
        self.settings = self.settings_store.load()
        self.store = VaultStore()
        last = self.registry.last()
        if last is not None:
            self.store.selectVault(self.registry.pathFor(last))
        self.git = GitService()
        self.dashboard: DashboardView | None = None
        self.busy = BusyOverlay(page)
        self.root_content = ft.Container(expand=True)
        self._close_check_in_progress = False
        self._close_prompt_open = False
        self._configurePage()
        if sys.platform != "win32":
            page.on_close = self._onWindowClose
        page.window.on_event = self._onWindowEvent
        page.add(
            ft.Stack(
                [
                    self.root_content,
                    self.busy.control,
                ],
                expand=True,
            )
        )
        if not restoring:
            self.showUnlock()

    # --------------------------------------------------------
    # Method: _configurePage
    # Purpose: Window chrome and theme defaults.
    # --------------------------------------------------------
    def _configurePage(self) -> None:
        self.page.title = APP_NAME
        self.page.theme_mode = ft.ThemeMode.DARK
        self.page.padding = 0
        self.page.theme = ft.Theme(color_scheme_seed=ft.Colors.TEAL)
        self.page.window.prevent_close = True
        fitWindowToScreen(self.page)

    # --------------------------------------------------------
    # Method: _onWindowClose
    # Purpose: Release the single-instance lock on exit.
    # --------------------------------------------------------
    def _onWindowClose(self, _e: ft.ControlEvent) -> None:
        if self.dashboard:
            self.dashboard.dispose()
        releaseAppLock()

    # --------------------------------------------------------
    # Method: _onWindowEvent
    # Purpose: Intercept the close button, scan once more, and
    #          warn when repositories are still unsynced.
    # --------------------------------------------------------
    def _onWindowEvent(self, e: ft.WindowEvent) -> None:
        event_type = getattr(e, "type", None)
        type_value = getattr(event_type, "value", event_type)
        if type_value not in (ft.WindowEventType.CLOSE, "close"):
            return
        if self._close_prompt_open or self._close_check_in_progress:
            return
        self._beginCloseCheck()

    # --------------------------------------------------------
    # Method: _beginCloseCheck
    # Purpose: Wait for Git work to finish, refresh, then warn
    #          or close.
    # --------------------------------------------------------
    def _beginCloseCheck(self) -> None:
        self._close_check_in_progress = True
        if self.dashboard:
            self.dashboard.updates.cancelApply()
            self.dashboard.pauseAutoRefresh()
        self.busy.whenIdle(self._scanThenConfirmClose)

    # --------------------------------------------------------
    # Method: _scanThenConfirmClose
    # Purpose: One last refresh, then close or show a warning.
    # --------------------------------------------------------
    def _scanThenConfirmClose(self) -> None:
        dashboard = self.dashboard
        if dashboard is None or not self.store.projects:
            self._destroyWindow()
            return

        def after_scan(
            result: dict[str, ProjectStatus] | None,
            _error: BaseException | None,
        ) -> None:
            statuses = result if result is not None else dashboard.statuses
            names = unsyncedProjectNames(self.store.projects, statuses)
            unknown = [
                p.name for p in self.store.projects
                if _error or p.id not in statuses or statuses[p.id].unverified
            ]
            if unknown:
                self._showUnsyncedCloseWarning(names, unknown)
                return
            if not names:
                self._destroyWindow()
                return
            self._showUnsyncedCloseWarning(names)

        if not dashboard.refreshAll(on_finished=after_scan):
            after_scan(dashboard.statuses, RuntimeError("Check unavailable"))

    # --------------------------------------------------------
    # Method: _showUnsyncedCloseWarning
    # Purpose: Warning notification: close anyway or stay to sync.
    # --------------------------------------------------------
    def _showUnsyncedCloseWarning(self, names: list[str], unknown=None) -> None:
        self._close_check_in_progress = False
        self._close_prompt_open = True

        def stay() -> None:
            self._close_prompt_open = False
            if self.dashboard:
                self.dashboard.scheduleAutoRefresh()
            Dialogs.showSnack(
                self.page,
                "Close cancelled — you can keep syncing.",
            )

        def close_anyway() -> None:
            self._close_prompt_open = False
            self._destroyWindow()

        Dialogs.showWarningChoice(
            self.page,
            title="Incomplete check" if unknown else "Unsynced repositories",
            message=(
                "Could not verify " + ", ".join(unknown) + ".\n\n"
                + (closeWarningMessage(names) if names else "Close anyway?")
                if unknown else closeWarningMessage(names)
            ),
            stay_label="Stay and sync",
            continue_label="Close anyway",
            on_stay=stay,
            on_continue=close_anyway,
        )
        self.page.update()

    # --------------------------------------------------------
    # Method: _destroyWindow
    # Purpose: Allow native close and destroy the window.
    # --------------------------------------------------------
    def _destroyWindow(self) -> None:
        if self.dashboard:
            self.dashboard.dispose()
        self.store.lock()
        self._close_check_in_progress = False
        self._close_prompt_open = False
        self.page.window.prevent_close = False
        try:
            self.page.update()
        except Exception:
            pass
        # On Windows, keep the lock until Flet and the activation listener
        # have stopped so a new launch cannot race the closing window.
        if sys.platform != "win32":
            releaseAppLock()

        async def destroy() -> None:
            await self.page.window.destroy()

        self.page.run_task(destroy)

    # --------------------------------------------------------
    # Method: clear
    # Purpose: Remove view content before switching screens.
    # --------------------------------------------------------
    def clear(self) -> None:
        if self.dashboard:
            self.dashboard.leave()
        self.root_content.content = None
        # Close any open dialogs when switching screens.
        while self.page.pop_dialog() is not None:
            pass

    # --------------------------------------------------------
    # Method: showUnlock
    # Purpose: Show create / unlock vault screen.
    # --------------------------------------------------------
    def showUnlock(self) -> None:
        self.clear()
        last = self.registry.last()
        if last is not None:
            self.store.selectVault(self.registry.pathFor(last))
        view = UnlockView(
            page=self.page,
            store=self.store,
            on_unlocked=self.showDashboard,
            git_available=self.git.isGitAvailable(),
            git_version=self.git.gitVersion(),
            registry=self.registry,
        )
        self.root_content.content = view.build()
        self.page.update()

    # --------------------------------------------------------
    # Method: showDashboard
    # Purpose: Main project list after vault unlock.
    # --------------------------------------------------------
    def showDashboard(self, *, defer=False) -> None:
        self.clear()
        just_unlocked = self.dashboard is None
        if self.dashboard is None:
            self.dashboard = DashboardView(
                page=self.page,
                store=self.store,
                git=self.git,
                busy=self.busy,
                on_open_project=self.showProjectDetail,
                on_lock=self.lockVault,
                on_open_settings=self.showSettings,
                on_updated=self._destroyWindow,
            )
        self.root_content.content = self.dashboard.build()
        self.page.update()
        if defer:
            return
        if just_unlocked and self.store.crypto and self.store.crypto.isUnlocked():
            self.dashboard.updates.start()
        minutes = self.settings.refresh_interval_minutes
        if just_unlocked and minutes and self.store.projects:
            self.dashboard.refreshAll()
        self.dashboard.scheduleAutoRefresh(minutes)

    def resumeDashboard(self, offset: float) -> None:
        dashboard = self.dashboard
        if offset and self.store.projects:
            self.page.run_task(dashboard.card_grid.scroll_to, offset=offset)
        dashboard.updates.start()
        dashboard.scheduleAutoRefresh(self.settings.refresh_interval_minutes)
        dashboard.refreshAll()
        Dialogs.showSnack(self.page, f"Updated to v{__version__}. Your vault is still unlocked.")

    def showSettings(self) -> None:
        self.clear()
        view = SettingsView(
            page=self.page,
            settings=self.settings,
            on_save=self._saveSettings,
            on_back=self.showDashboard,
        )
        self.root_content.content = view.build()
        self.page.update()

    def _saveSettings(self, settings: AppSettings) -> None:
        self.settings_store.save(settings)
        self.settings = settings
        self.showDashboard()

    # --------------------------------------------------------
    # Method: showProjectDetail
    # Purpose: Open detail screen for one project id.
    # --------------------------------------------------------
    def showProjectDetail(self, project_id: str) -> None:
        if self.dashboard is None:
            self.showDashboard()
        assert self.dashboard is not None
        self.clear()
        detail = ProjectDetailView(
            page=self.page,
            store=self.store,
            git=self.git,
            busy=self.busy,
            project_id=project_id,
            on_back=self.showDashboard,
            dashboard=self.dashboard,
        )
        self.root_content.content = detail.build()
        self.page.update()
        # Status fetch runs after the layout paints (see ProjectDetailView).
        detail.reloadAsync(silent=True)

    # --------------------------------------------------------
    # Method: lockVault
    # Purpose: Clear secrets from memory and return to unlock.
    # --------------------------------------------------------
    def lockVault(self) -> None:
        if self.dashboard:
            self.dashboard.dispose()
        self.store.lock()
        self.dashboard = None
        self.showUnlock()


# ------------------------------------------------------------
# Function: main
# Purpose: Flet entrypoint (lock already held by __main__).
# ------------------------------------------------------------
def main(page: ft.Page) -> None:
    GitSyncherApp(page)


# ------------------------------------------------------------
# Function: runApp
# Purpose: Start Flet with ft.run (0.80+). Fail clearly if the
#          venv still has Flet 0.28 from Python 3.9.
# ------------------------------------------------------------
def runApp(target, activation: WindowsActivation | None = None, *, hidden=False) -> None:
    if not callable(getattr(ft, "run", None)):
        flet_ver = getattr(getattr(ft, "version", None), "version", None) or "unknown"
        raise SystemExit(
            "Git Syncher needs Flet 0.80 or newer "
            f"(this venv has {flet_ver}, which has no ft.run).\n"
            "Python 3.11+ is required. Recreate the virtual environment:\n"
            "  rm -rf .venv && ./install.sh"
        )
    root = projectRoot()
    assets = (CODE if CODE != ROOT else root) / "assets"
    options = {"view": ft.AppView.FLET_APP_HIDDEN} if hidden else {}
    if sys.platform.startswith("linux"):
        from app.core.linux_desktop import runLinux

        runLinux(target, root, hidden=hidden)
        return
    if sys.platform != "win32":
        ft.run(target, assets_dir=str(assets), **options)
        return

    os.environ["FLET_APP_USER_MODEL_ID"] = APP_USER_MODEL_ID
    if not hidden:
        shortcut = ensureWindowsShortcut(root)
        if not shortcut.ok:
            _logger.warning("%s", shortcut.message)

    def showApp(page: ft.Page) -> None:
        # Flet processes the title, content, and ICO before showing the
        # native window. The application ID is already set by its runner.
        icon = assets / "icon.ico"
        if icon.is_file():
            page.window.icon = str(icon)
        try:
            target(page)
        finally:
            # Let Flet display its startup error if initialization failed.
            if not hidden:
                page.window.visible = True
                page.update()
        if activation is not None:
            activation.attach(page)

    ft.run(showApp, view=ft.AppView.FLET_APP_HIDDEN, assets_dir=str(assets))


# ------------------------------------------------------------
# Function: launchApp
# Purpose: Shared entry point for the shortcut, scripts, and restarts.
# ------------------------------------------------------------
def launchApp() -> None:
    if sys.argv[1:] == ["--handoff"]:
        from app.core.handoff import receive
        receive(runApp, GitSyncherApp)
        return
    if sys.platform == "win32":
        lock_path = getAppLock().lock_path
        # The new process can start before the previous viewer exits.
        deadline = time.monotonic() + (10 if sys.argv[1:] == ["--restart"] else 0)
        while not acquireAppLock():
            if time.monotonic() >= deadline:
                requestActivation(lock_path)
                return
            time.sleep(0.1)
        activation = WindowsActivation(lock_path)
        try:
            activation.start()
            runApp(main, activation)
        finally:
            activation.close()
            releaseAppLock()
        return

    if not acquireAppLock():
        showAlreadyRunningAndExit()
    try:
        runApp(main)
    finally:
        releaseAppLock()


if __name__ == "__main__":
    # Also migrate shortcuts created by earlier releases using python -m app.main.
    from launcher import launch
    launch()
