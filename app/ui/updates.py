"""Dashboard controls for the local release check and one-click handoff."""
from __future__ import annotations

import asyncio
import threading
from typing import TYPE_CHECKING, Callable

import flet as ft

from app import __version__
from app.core.handoff import transfer
from app.core.updater import Release, UpdateError, checkLocal, discardUnused, prepare
from app.ui.dialogs import Dialogs
from app.ui.layout import dialogWidth

if TYPE_CHECKING:
    from app.ui.dashboard import DashboardView


class Updates:
    def __init__(self, dashboard: DashboardView, on_updated: Callable[[], None]):
        self.dashboard = dashboard
        self.page = dashboard.page
        self.on_updated = on_updated
        self.cancel = threading.Event()
        self.timer = None
        self.task = None
        self.applying = False
        self.disposed = False
        self.visible = False
        self.failed = None
        self.button = ft.TextButton(
            "Check for updates", icon=ft.Icons.SYSTEM_UPDATE_ALT,
            tooltip="Check the local Git Syncher folder", height=32,
            on_click=lambda _: self.check(manual=True),
        )

    def start(self):
        if not self.disposed:
            self.check()
            self.timer = asyncio.get_running_loop().call_later(60, self.start)

    def dispose(self):
        self.disposed = True
        self.cancel.set()
        if self.timer:
            self.timer.cancel()
        if self.task:
            self.task.cancel()

    def cancelApply(self):
        if self.applying:
            self.cancel.set()

    def check(self, *, manual=False):
        if self.disposed or self.applying:
            return
        if self.task and not self.task.done():
            self.task.cancel()
        self.task = asyncio.create_task(self._check(manual))

    async def _check(self, manual):
        try:
            release = await asyncio.to_thread(checkLocal)
        except Exception as exc:
            if self.disposed or self.applying:
                return
            self.button.content = "Retry check"
            if manual:
                self._error(exc)
        else:
            if self.disposed or self.applying:
                return
            if not release:
                self.button.content = "Up to date"
            elif release == self.failed:
                self.button.content = "Retry update"
            else:
                self.button.content = f"Update to v{release.version}"
            if (manual and self.visible and not self.dashboard.busy.busy
                    and not Dialogs.hasOpenModal(self.page)):
                if release:
                    self.confirm(release)
                else:
                    Dialogs.showSnack(self.page, "No newer build in the local Git Syncher folder.")
        if self.visible:
            self.page.update()

    def confirm(self, release: Release):
        def approve(_):
            self.page.pop_dialog()
            self.apply(release)

        notes = release.notes.replace("### ", "").replace("\n- ", "\n• ")
        self.page.show_dialog(ft.AlertDialog(
            modal=True, scrollable=True, inset_padding=ft.Padding.all(12),
            title=ft.Text(f"Update v{__version__} → v{release.version}?", size=18),
            content=ft.Column([
                ft.Text("Git Syncher will open a new window with this vault unlocked. "
                        "Only continue if you trust the local code.", size=14),
                ft.Text(f"Local commit {release.commit[:10]} · Changed packages may download from PyPI.",
                        size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                ft.Text(notes, size=13, selectable=True),
            ], tight=True, width=dialogWidth(self.page, 450)),
            actions=[
                ft.TextButton("Later", on_click=lambda _: self.page.pop_dialog()),
                ft.FilledButton("Update now", on_click=approve),
            ],
        ))

    def apply(self, release: Release):
        dash = self.dashboard
        if self.disposed or self.applying or dash.busy.busy or not self.visible:
            return
        if self.page.web:
            Dialogs.showSnack(self.page, "Open the desktop app to update.", error=True)
            return
        dash.pauseAutoRefresh()
        self.cancel.clear()
        self.applying = True
        self.button.content = "Preparing…"
        window = self.page.window
        geometry = dict(width=window.width, height=window.height,
                        maximized=window.maximized, scroll=dash.scroll_offset)

        def work():
            if self.cancel.is_set():
                raise UpdateError("Update cancelled.")
            build = prepare(release, cancel=self.cancel)
            try:
                transfer(build, release, dash.store, geometry, self.cancel)
            except Exception:
                discardUnused(build)
                raise

        def done(_, error):
            self.applying = False
            if self.disposed:
                return
            if error is None:
                self.on_updated()
                return
            self.failed = release
            self.button.content = "Retry update"
            if not self.cancel.is_set():
                self._error(error)
                dash.scheduleAutoRefresh()
            self.page.update()

        dash.busy.run(f"Preparing Git Syncher v{release.version}…", work,
                      on_done=done, wait_for=list(dash.pending.values()))

    def _error(self, error):
        message = (str(error) if isinstance(error, UpdateError) else
                   "Could not load the local build. Check the installation and free disk space.")
        Dialogs.showSnack(self.page, message, error=True)
