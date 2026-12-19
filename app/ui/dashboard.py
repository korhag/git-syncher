from __future__ import annotations

import asyncio
import os
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Callable, Optional

import flet as ft

from app.core import refresh
from app.core.actions import ActionChoice, ActionId, ActionOutcome
from app.core.folder_picker import expandFolderPath, pickDirectory
from app.core.git_service import GitService
from app.core.os_open import openFolderInExplorer, openRemoteInBrowser
from app.core.restart import restartApp
from app.core.store import VaultStore
from app.core.updater import UpdateResult, updateApp
from app.models.account import VaultAccount, findAccountByKey
from app.models.project import ProjectConfig, ProjectStatus, SuggestedAction
from app.ui.activity import activityRows
from app.ui.busy import BusyOverlay
from app.ui.dialogs import Dialogs
from app.ui.layout import dialogHeight, dialogWidth
from app import __version__


# Action chip colors / labels
_ACTION_META: dict[SuggestedAction, tuple[str, str]] = {
    SuggestedAction.SYNCED: ("Synced", ft.Colors.GREEN_400),
    SuggestedAction.COMMIT: ("Commit", ft.Colors.AMBER_400),
    SuggestedAction.PUSH: ("Push", ft.Colors.BLUE_400),
    SuggestedAction.PULL: ("Pull", ft.Colors.CYAN_400),
    SuggestedAction.MERGE: ("Merge", ft.Colors.ORANGE_400),
    SuggestedAction.RESOLVE: ("Resolve", ft.Colors.ORANGE_400),
    SuggestedAction.NOT_A_REPO: ("Init Git", ft.Colors.GREY_400),
    SuggestedAction.MISSING_PATH: ("Missing", ft.Colors.RED_400),
    SuggestedAction.UNKNOWN: ("Check", ft.Colors.GREY_400),
}

def folderKey(project: ProjectConfig) -> str:
    return os.path.normcase(os.path.abspath(project.path))


def _hasPendingWork(status: ProjectStatus) -> bool:
    # A failed fetch can still leave a confirmed list of local edits.
    return status.dirty or bool(status.changes) or status.suggested_action in (
        SuggestedAction.COMMIT, SuggestedAction.PULL, SuggestedAction.PUSH,
        SuggestedAction.MERGE, SuggestedAction.RESOLVE,
    )


def _cardSortKey(status: ProjectStatus | None) -> tuple[int, bool, int]:
    if status is None:
        return 1, True, 0
    if _hasPendingWork(status):
        group = 0
    elif status.suggested_action == SuggestedAction.SYNCED and not status.unverified:
        group = 2
    else:
        group = 1

    # Git dates are in seconds. Compare them with file times at full precision.
    newest = status.latestLocalChangeNs()
    for stamp in (status.local_time, status.cloud_time):
        if stamp is not None:
            ns = stamp * 1_000_000_000
            if newest is None or ns > newest:
                newest = ns
    return group, newest is None, -(newest or 0)


# ------------------------------------------------------------
# Function: cardBorderColor
# Purpose: Accent color for a project that is not synced with Git.
#          Synced cards stay unaccented so the ones that need work stand out.
# Output: Flet color, or None when the project is synced.
# ------------------------------------------------------------
def cardBorderColor(action: SuggestedAction) -> Optional[ft.Colors]:
    if action == SuggestedAction.SYNCED:
        return None
    _label, color = _ACTION_META.get(action, ("Check", ft.Colors.GREY_400))
    return color


# ------------------------------------------------------------
# Class: DashboardView
# Purpose: Project cards, Refresh all, and Add project entry.
# ------------------------------------------------------------
class DashboardView:
    # --------------------------------------------------------
    # Method: __init__
    # Purpose: Wire store, git service, and navigation callbacks.
    # --------------------------------------------------------
    def __init__(
        self,
        page: ft.Page,
        store: VaultStore,
        git: GitService,
        busy: BusyOverlay,
        on_open_project: Callable[[str], None],
        on_lock: Callable[[], None],
        on_open_settings: Callable[[], None] | None = None,
    ) -> None:
        self.page = page
        self.store = store
        self.git = git
        self.busy = busy
        self.on_open_project = on_open_project
        self.on_lock = on_lock
        self.on_open_settings = on_open_settings
        self.statuses: dict[str, ProjectStatus] = {}
        self._card_order: list[str] = []
        self._scroll_on_finish = False
        self.pending: dict[str, asyncio.Task] = {}
        self._slots = asyncio.Semaphore(6)
        self._folders: dict[str, asyncio.Lock] = {}
        self._batch: set[str] = set()
        self._deadline = 0.0
        self._closing = None
        self._close_timer = None
        self._refresh_minutes = 0
        self._auto_timer: asyncio.TimerHandle | None = None
        self._disposed = False
        self._config_controls: list[ft.Control] = []
        self._pending_folders: set[str] = set()
        self.empty_state = self._buildEmptyState()
        self.card_grid = ft.GridView(
            expand=True,

            spacing=10,
            run_spacing=10,
            padding=2,
            scroll=ft.ScrollMode.AUTO,
        )
        self.cancel_button = ft.OutlinedButton(
            "Cancel", icon=ft.Icons.CLOSE, visible=False, on_click=lambda _: self.cancel()
        )
        self.status_text = ft.Text("", size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.refresh_button = ft.FilledButton(
            "Refresh",
            icon=ft.Icons.REFRESH,
            on_click=lambda _e: self.refreshAll(manual=True),
        )

    # --------------------------------------------------------
    # Method: build
    # Purpose: Construct the dashboard layout.
    # --------------------------------------------------------
    def build(self) -> ft.Control:
        open_settings = self.on_open_settings
        header = ft.Column(
            [
                ft.Row(
                    [
                        ft.Icon(ft.Icons.SYNC, color=ft.Colors.PRIMARY),
                        ft.Text("Git Syncher", size=22, weight=ft.FontWeight.BOLD, expand=True),
                        ft.IconButton(
                            icon=ft.Icons.SETTINGS,
                            tooltip="Settings",
                            visible=open_settings is not None,
                            on_click=lambda _: open_settings() if open_settings else None,
                        ),
                    ],
                    spacing=8,
                ),
                ft.Row(
                    [
                        self.status_text,
                        self.refresh_button,
                        self.cancel_button,
                        ft.OutlinedButton(
                            "Accounts",
                            icon=ft.Icons.PERSON,
                            on_click=lambda _e: self.openManageAccountsDialog(),
                        ),
                        ft.OutlinedButton(
                            "Add project",
                            icon=ft.Icons.ADD,
                            on_click=lambda _e: self.openAddProjectDialog(),
                        ),
                        ft.IconButton(
                            icon=ft.Icons.RESTART_ALT,
                            tooltip="Update from Git and restart",
                            on_click=lambda _e: self._confirmUpdate(),
                        ),
                        ft.IconButton(
                            icon=ft.Icons.LOCK,
                            tooltip="Lock vault",
                            on_click=lambda _e: self.on_lock(),
                        ),
                    ],
                    spacing=8,
                    wrap=True,
                    run_spacing=8,
                ),
            ],
            spacing=8,
            tight=True,
        )

        # Accounts, Add and Restart can change a running check's configuration.
        self._config_controls = header.controls[1].controls[3:6]
        self.page.on_resize = self._resize
        self._resize()
        self._renderProgress()
        footer = ft.Row(
            [
                ft.Container(expand=True),
                ft.Text(
                    f"v{__version__}",
                    size=11,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                ),
            ],
            alignment=ft.MainAxisAlignment.END,
        )
        return ft.Container(
            expand=True,
            padding=12,
            content=ft.Column(
                [
                    header,
                    ft.Divider(),
                    self.empty_state,
                    self.card_grid,
                    footer,
                ],
                expand=True,
            ),
        )

    # --------------------------------------------------------
    # Method: _confirmUpdate
    # Purpose: Confirm, download this app from Git, refresh the menu
    #          icon, then relaunch. Offer a plain restart if that fails.
    # --------------------------------------------------------
    def _confirmUpdate(self) -> None:
        def do_update() -> None:
            def work() -> UpdateResult:
                return updateApp()

            def done(result: Optional[UpdateResult], error: Optional[BaseException]) -> None:
                if error is not None or result is None or not result.ok:
                    if error is not None:
                        reason = str(error)
                    elif result is not None:
                        reason = result.message
                    else:
                        reason = "Update failed."
                    self._offerRestartAnyway(reason)
                    return
                self._restartOrWarn()

            self.busy.runOrSnack("Updating from Git…", work, on_done=done)

        Dialogs.showYesNo(
            self.page,
            title="Update and restart?",
            message=(
                "This downloads the latest Git Syncher from Git, "
                "refreshes the Start Menu or application menu icon, "
                "then starts the app again."
            ),
            confirm_label="Update and restart",
            on_confirm=do_update,
        )

    # --------------------------------------------------------
    # Method: _offerRestartAnyway
    # Purpose: Update failed. Let the user keep working or relaunch
    #          the version that is already installed.
    # --------------------------------------------------------
    def _offerRestartAnyway(self, reason: str) -> None:
        Dialogs.showWarningChoice(
            self.page,
            title="Update failed",
            message=f"{reason}\n\nRestart the current version anyway?",
            stay_label="Stay",
            continue_label="Restart anyway",
            on_stay=lambda: None,
            on_continue=self._restartOrWarn,
        )

    # --------------------------------------------------------
    # Method: _restartOrWarn
    # Purpose: Relaunch via the venv interpreter, or explain why not.
    # --------------------------------------------------------
    def _restartOrWarn(self) -> None:
        if restartApp(self.page):
            self.leave()
            return
        Dialogs.showSnack(
            self.page,
            "Could not find the app's Python. Run the installer again.",
            error=True,
        )

    # --------------------------------------------------------
    def _resize(self, _event=None):
        width = max(280, (self.page.width or self.page.window.width or 960) - 28)
        count = max(1, int((width + 10) // 294))
        self.card_grid.runs_count = count
        self.card_grid.child_aspect_ratio = (width - 10 * (count - 1)) / count / 232

    def checking(self, project: ProjectConfig) -> bool:
        return folderKey(project) in self._pending_folders

    def _renderProgress(self) -> None:
        self._pending_folders = {
            folderKey(p) for p in self.store.projects if p.id in self.pending
        }
        running = bool(self.pending)
        self.refresh_button.visible = not running
        self.cancel_button.visible = running
        for control in self._config_controls:
            control.disabled = running
        total = len(self._batch)
        if running:
            left = [p.name for p in self.store.projects if p.id in self.pending]
            msg = f"{total - len(self.pending)} of {total} checked"
            if len(left) == 1:
                msg += f" · Waiting for {left[0]}"
            self.status_text.value = msg
        elif total:
            failed = sum(s.unverified for s in self.statuses.values())
            self.status_text.value = (f"{failed} incomplete" if failed else
                                      f"Checked {total} project{'s' if total != 1 else ''}")
        else:
            self.status_text.value = ""
        self._rebuildCards()

    def cancel(self, pid: str | None = None) -> None:
        for key, task in self.pending.items():
            if (pid is None or key == pid) and not task.cancelling():
                task.cancel()

    def pauseAutoRefresh(self) -> None:
        if self._auto_timer is not None:
            self._auto_timer.cancel()
            self._auto_timer = None

    def scheduleAutoRefresh(self, minutes: int | None = None) -> None:
        """Wait a full interval after returning to the dashboard or finishing a batch."""
        self.pauseAutoRefresh()
        if minutes is not None:
            self._refresh_minutes = minutes
        if self._disposed or not self._refresh_minutes or self.pending or not self.store.projects:
            return
        self._auto_timer = asyncio.get_running_loop().call_later(
            self._refresh_minutes * 60, self._autoRefresh
        )

    def _autoRefresh(self) -> None:
        self._auto_timer = None
        if self._disposed or not self._refresh_minutes or self.pending:
            return
        # A modal can be editing the very configuration the worker would read.
        if Dialogs.hasOpenModal(self.page) or not self.refreshAll():
            self.scheduleAutoRefresh()

    def leave(self) -> None:
        """Keep completed results but stop dashboard-only activity while off screen."""
        self.scheduleAutoRefresh(0)
        self._scroll_on_finish = False
        self.page.on_resize = None

    def dispose(self) -> None:
        self._disposed = True
        self.leave()
        self.cancel()
        self.statuses.clear()

    def refreshAll(self, on_finished=None, *, manual: bool = False) -> bool:
        if self._disposed or self.busy.busy or not self.store.projects:
            return False
        self._scroll_on_finish = manual
        if on_finished:
            self._closing = on_finished
            self.busy.show("Checking before closing…")
            self._close_timer = asyncio.get_running_loop().call_later(
                refresh.CLOSE_SECONDS, self.cancel
            )
        reuse = set(self._batch) if self.pending else set()
        for project in self.store.projects:
            if project.id not in reuse:
                self.check(project, render=False)
        self._renderProgress()
        self.page.update()
        return True

    def check(self, project: ProjectConfig, detail_done=None, render: bool = True) -> None:
        """Run on the Flet event loop. Never issue two simultaneous fetches in one folder."""
        pid = project.id
        if self._disposed or pid in self.pending:
            return
        if not self.pending:
            self.pauseAutoRefresh()
            self._batch.clear()
            self._deadline = asyncio.get_running_loop().time() + refresh.SCAN_SECONDS
        self._batch.add(pid)
        lock = self._folders.setdefault(folderKey(project), asyncio.Lock())
        snapshot = replace(project)
        deadline = self._deadline

        async def work():
            async with asyncio.timeout_at(deadline):
                async with lock, self._slots:
                    async with asyncio.timeout(refresh.PROJECT_SECONDS):
                        return await refresh.runCheck(self.git, snapshot, detail_done is not None)

        def finished(task):
            self.pending.pop(pid)
            if not self.pending:
                self._folders.clear()
            if self._disposed:
                if not task.cancelled():
                    task.exception()
                return
            old = self.statuses.get(pid)
            branches = []
            try:
                status, branches = task.result()
                if status.unverified:
                    status = refresh.incomplete(pid, status.error_message, old, status)
            except asyncio.CancelledError:
                status = refresh.incomplete(pid, "Check cancelled", old)
            except TimeoutError:
                status = refresh.incomplete(pid, "Check timed out", old)
            except Exception:
                status = refresh.incomplete(pid, "Check failed", old)

            try:
                if self.store.getProject(pid) == snapshot:
                    self.statuses[pid] = status
                    if detail_done:
                        detail_done(status, branches)
                self._renderProgress()
                self.page.update()
                if not self.pending and self._scroll_on_finish:
                    self._scroll_on_finish = False
                    if any(_hasPendingWork(s) for s in self.statuses.values()):
                        self.page.run_task(self.card_grid.scroll_to, offset=0)
            finally:
                if not self.pending and self._closing:
                    callback, self._closing = self._closing, None
                    self._close_timer.cancel()
                    self.busy.hide()
                    callback(self.statuses, None)
                elif not self.pending:
                    self.scheduleAutoRefresh()

        task = asyncio.create_task(work())
        self.pending[pid] = task
        task.add_done_callback(finished)
        if render:
            self._renderProgress()
            self.page.update()

    # --------------------------------------------------------
    # Method: _buildEmptyState
    # Purpose: Centered prompt shown when the vault has no projects.
    #          Kept out of the grid so it is not squeezed into a tile.
    # --------------------------------------------------------
    def _buildEmptyState(self) -> ft.Container:
        return ft.Container(
            visible=False,
            expand=True,
            content=ft.Column(
                [
                    ft.Icon(ft.Icons.FOLDER_OFF_OUTLINED, size=48, color=ft.Colors.OUTLINE),
                    ft.Text("No projects yet", size=18, weight=ft.FontWeight.W_500),
                    ft.Text(
                        "Add a folder to start tracking Git status in one place.",
                        color=ft.Colors.ON_SURFACE_VARIANT,
                    ),
                    ft.FilledButton(
                        "Add project",
                        icon=ft.Icons.ADD,
                        on_click=lambda _e: self.openAddProjectDialog(),
                    ),
                ],
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                spacing=10,
            ),
            alignment=ft.Alignment.CENTER,
            padding=40,
        )

    # --------------------------------------------------------
    # Method: _rebuildCards
    # Purpose: Render project cards from store + statuses.
    # --------------------------------------------------------
    def _rebuildCards(self) -> None:
        self.card_grid.controls.clear()
        if not self.store.projects:
            self._card_order.clear()
            self.empty_state.visible = True
            self.card_grid.visible = False
            return

        self.empty_state.visible = False
        self.card_grid.visible = True
        # Keep the displayed order through partial results and for ties. New
        # projects join at the end until the last outstanding check finishes.
        remaining = {p.id: p for p in self.store.projects}
        projects = [remaining.pop(pid) for pid in self._card_order if pid in remaining]
        projects.extend(remaining.values())
        if not self.pending:
            projects.sort(key=lambda p: _cardSortKey(self.statuses.get(p.id)))
        self._card_order = [p.id for p in projects]
        for project in projects:
            status = self.statuses.get(project.id)
            self.card_grid.controls.append(self._buildCard(project, status))

    def _openProject(self, pid: str) -> None:
        # A manual scan may finish while the grid is off screen.
        self._scroll_on_finish = False
        self.on_open_project(pid)

    # --------------------------------------------------------
    # Method: _buildCard
    # Purpose: One grid tile: name, path, status, and actions.
    #          A colored border marks anything that is not synced.
    # --------------------------------------------------------
    def _buildCard(
        self,
        project: ProjectConfig,
        status: Optional[ProjectStatus],
    ) -> ft.Control:
        action = status.suggested_action if status else SuggestedAction.UNKNOWN
        label, color = _ACTION_META.get(action, ("Check", ft.Colors.GREY_400))

        branch_name = status.comparedGitBranch() if status else ""
        pending = self.checking(project)
        retry = status and status.unverified
        if pending:
            label, color = "Checking…", ft.Colors.PRIMARY
        elif retry:
            label, color = "Retry", ft.Colors.ORANGE_400

        def open_detail(_e: ft.ControlEvent, pid: str = project.id) -> None:
            if not self.checking(project):
                self._openProject(pid)

        def quick_action(_e: ft.ControlEvent, pid: str = project.id) -> None:
            if self.checking(project):
                return
            if retry:
                self.check(project)
            elif action == SuggestedAction.MERGE:
                self.openMergeDialog(pid)
            else:
                self._openProject(pid)

        def open_folder(_e: ft.ControlEvent, folder: str = project.path) -> None:
            if not openFolderInExplorer(folder):
                Dialogs.showSnack(
                    self.page,
                    "Could not open folder. Check that the path still exists.",
                    error=True,
                )

        remote = ""
        if status and status.remote_url:
            remote = status.remote_url
        elif project.remote_url:
            remote = project.remote_url

        globe_branch = branch_name or project.default_branch

        def open_remote(
            _e: ft.ControlEvent,
            url: str = remote,
            branch: str = globe_branch,
        ) -> None:
            if not openRemoteInBrowser(url, branch=branch):
                Dialogs.showSnack(
                    self.page,
                    "No remote URL set — open project settings and add the repo URL.",
                    error=True,
                )

        def edit_project(_e: ft.ControlEvent, proj: ProjectConfig = project) -> None:
            self.openAddProjectDialog(existing=proj)

        def remove_project(_e: ft.ControlEvent, proj: ProjectConfig = project) -> None:
            self._confirmRemoveProject(proj)

        title_row_controls: list[ft.Control] = [
            ft.Text(
                project.name,
                size=15,
                weight=ft.FontWeight.W_600,
                expand=True,
                max_lines=1,
                overflow=ft.TextOverflow.ELLIPSIS,
            ),
        ]
        icon_style = ft.ButtonStyle(padding=2)
        action_row = ft.Row(
            [
                ft.IconButton(
                    icon=ft.Icons.FOLDER_OPEN,
                    tooltip="Open folder in Explorer",
                    icon_size=18,
                    style=icon_style,
                    on_click=open_folder,
                ),
                ft.IconButton(
                    icon=ft.Icons.PUBLIC,
                    tooltip="Open Git repo in browser",
                    icon_size=18,
                    style=icon_style,
                    on_click=open_remote,
                    disabled=not bool(remote),
                ),
                ft.IconButton(
                    icon=ft.Icons.EDIT_OUTLINED,
                    tooltip="Edit project",
                    icon_size=18,
                    style=icon_style,
                    disabled=bool(self.pending),
                    on_click=edit_project,
                ),
                ft.IconButton(
                    icon=ft.Icons.DELETE_OUTLINE,
                    tooltip="Remove from Syncher",
                    icon_size=18,
                    icon_color=ft.Colors.RED_400,
                    style=icon_style,
                    on_click=remove_project,
                ),
                ft.Container(expand=True),
                ft.Container(
                    content=ft.Text(label, size=12, weight=ft.FontWeight.BOLD, color=color),
                    padding=ft.Padding.symmetric(horizontal=10, vertical=4),
                    border=ft.Border.all(1, color),
                    border_radius=16,
                    on_click=quick_action,
                ),
            ],
            spacing=0,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        lines = []
        if status and (status.is_repo or status.cloud_commit):
            lines.extend(activityRows(status, compact=True))
        summary = "Checking…" if pending else status.cardSummary() if status else "Not refreshed yet"
        lines.append(ft.Text(summary, size=12, color=color if retry else None,
                             tooltip=summary, max_lines=2, overflow=ft.TextOverflow.ELLIPSIS))
        status_block = ft.Column(lines, spacing=4)

        accent = cardBorderColor(action)
        if accent is None:
            border = ft.Border.all(1, ft.Colors.OUTLINE_VARIANT)
        else:
            border = ft.Border.all(2, accent)

        return ft.Container(
            expand=True,
            border=border,
            border_radius=12,
            bgcolor=ft.Colors.SURFACE_CONTAINER,
            padding=10,
            ink=True,
            disabled=pending,
            on_click=open_detail,
            content=ft.Column(
                [
                    ft.Row(
                        title_row_controls,
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Text(
                        project.path,
                        size=11,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                        max_lines=1,
                        overflow=ft.TextOverflow.ELLIPSIS,
                        tooltip=project.path,
                    ),
                    ft.Container(content=status_block, expand=True),
                    action_row,
                ],
                spacing=6,
                expand=True,
            ),
        )

    # --------------------------------------------------------
    # Method: _confirmRemoveProject
    # Purpose: Confirm, then drop a Syncher entry (not disk files).
    # --------------------------------------------------------
    def _confirmRemoveProject(self, project: ProjectConfig) -> None:
        def confirm() -> None:
            self.store.removeProject(project.id)
            self.statuses.pop(project.id, None)
            self._batch.discard(project.id)
            Dialogs.showSnack(self.page, "Project removed from Syncher")
            self._renderProgress()
            self.page.update()

        Dialogs.showYesNo(
            self.page,
            title="Remove project?",
            message=(
                f"Remove “{project.name}” from Git Syncher?\n"
                "This does not delete files on disk — only the Syncher entry and stored PAT."
            ),
            confirm_label="Remove",
            on_confirm=confirm,
        )

    # --------------------------------------------------------
    # Method: openMergeDialog
    # Purpose: Pick merge direction (bring Git vs send to Git).
    # --------------------------------------------------------
    def openMergeDialog(self, project_id: str) -> None:
        project = next((p for p in self.store.projects if p.id == project_id), None)
        if not project:
            return
        status = self.statuses.get(project_id)
        if status is None:
            status = ProjectStatus(project_id=project_id, is_repo=True, path_exists=True)
            status.branch = self.git.detectBranch(project.path)
            status.remote_default_branch = self.git.detectRemoteDefaultBranch(project.path)
            if (
                status.branch
                and status.remote_default_branch
                and status.branch != status.remote_default_branch
            ):
                status.diverges_from_default = True
        current = status.branch or self.git.detectBranch(project.path)
        compared = status.comparedGitBranch() or (
            self.git.detectRemoteDefaultBranch(project.path) or current
        )
        if not status.branch and current:
            status.branch = current
        explain = status.mergeExplain()

        outcome = ActionOutcome(
            title="Merge",
            message=explain["body"],
            choices=[
                ActionChoice(
                    ActionId.MERGE_BRING_REMOTE,
                    explain["bring_label"],
                    description=explain["bring_description"],
                ),
                ActionChoice(
                    ActionId.MERGE_SEND_TO_REMOTE,
                    explain["send_label"],
                    description=explain["send_description"],
                ),
                ActionChoice(
                    ActionId.MATCH_REMOTE,
                    "Make this computer match Git",
                    description=explain["match_description"],
                    destructive=True,
                    requires_confirm=True,
                ),
                ActionChoice(
                    ActionId.OVERWRITE_REMOTE,
                    "Overwrite remote",
                    description=explain["overwrite_description"],
                    destructive=True,
                    requires_confirm=True,
                ),
                ActionChoice(ActionId.CANCEL, "Cancel"),
            ],
        )

        def on_choice(action_id: ActionId) -> None:
            self._dispatchMergeChoice(project, compared, action_id, explain)

        Dialogs.showChoice(self.page, outcome, on_choice)

    # --------------------------------------------------------
    # Method: _dispatchMergeChoice
    # Purpose: Run merge / destructive resolve from the dashboard dialog.
    # --------------------------------------------------------
    def _dispatchMergeChoice(
        self,
        project: ProjectConfig,
        compared: str,
        action_id: ActionId,
        explain: Optional[dict[str, str]] = None,
    ) -> None:
        if action_id == ActionId.CANCEL:
            return

        current = self.git.detectBranch(project.path) or "…"
        text = explain or {}

        if action_id == ActionId.MERGE_BRING_REMOTE:
            Dialogs.showConfirm(
                self.page,
                title=text.get("bring_label", "Merge Git → this computer?"),
                message=text.get(
                    "bring_confirm",
                    f"Merge Git {compared} into this computer’s {current}.",
                ),
                confirm_label="Merge",
                on_confirm=lambda: self._runMergeBring(project, compared),
            )
            return

        if action_id == ActionId.MERGE_SEND_TO_REMOTE:
            Dialogs.showConfirm(
                self.page,
                title=text.get("send_label", "Merge this computer → Git?"),
                message=text.get(
                    "send_confirm",
                    f"Merge {current} into Git {compared}, then push.",
                ),
                confirm_label="Merge and push",
                on_confirm=lambda: self._runMergeSend(project, compared),
            )
            return

        if action_id == ActionId.MATCH_REMOTE:
            Dialogs.showConfirm(
                self.page,
                title="Make this computer match Git?",
                message=text.get(
                    "match_description",
                    "This deletes local commits and uncommitted files on this computer. "
                    "Git online is not changed.",
                ),
                confirm_label="Match Git",
                on_confirm=lambda: self._runMatchRemote(project),
            )
            return

        if action_id == ActionId.OVERWRITE_REMOTE:
            Dialogs.showConfirm(
                self.page,
                title="Overwrite remote?",
                message=text.get(
                    "overwrite_description",
                    "This force-pushes your local branch and can erase commits on the remote. "
                    "Only continue if you are sure.",
                ),
                confirm_label="Overwrite remote",
                on_confirm=lambda: self._runOverwriteRemote(project),
            )
            return

    def _runMergeBring(self, project: ProjectConfig, compared: str) -> None:
        def work() -> ActionOutcome:
            return self.git.mergeBringRemote(project, compared)

        def done(
            outcome: Optional[ActionOutcome],
            error: Optional[BaseException],
        ) -> None:
            if error is not None:
                Dialogs.showSnack(self.page, str(error), error=True)
                return
            assert outcome is not None
            if outcome.success:
                Dialogs.showSnack(
                    self.page,
                    outcome.title + (f" — {outcome.message}" if outcome.message else ""),
                )
                self.check(project)
                return
            Dialogs.showChoice(
                self.page,
                outcome,
                lambda aid: self._onMergeFailureChoice(project, aid),
            )
            self.check(project)

        self.busy.runOrSnack("Merging…", work, on_done=done)

    def _runMergeSend(self, project: ProjectConfig, compared: str) -> None:
        def work() -> ActionOutcome:
            return self.git.mergeSendToRemote(project, compared)

        def done(
            outcome: Optional[ActionOutcome],
            error: Optional[BaseException],
        ) -> None:
            if error is not None:
                Dialogs.showSnack(self.page, str(error), error=True)
                return
            assert outcome is not None
            if outcome.success:
                Dialogs.showSnack(
                    self.page,
                    outcome.title + (f" — {outcome.message}" if outcome.message else ""),
                )
                try:
                    self.store.save()
                except Exception:
                    pass
                self.check(project)
                return
            Dialogs.showChoice(
                self.page,
                outcome,
                lambda aid: self._onMergeFailureChoice(project, aid),
            )
            self.check(project)

        self.busy.runOrSnack("Merging and pushing…", work, on_done=done)

    def _runMatchRemote(self, project: ProjectConfig) -> None:
        def work() -> ActionOutcome:
            return self.git.resetToRemote(project)

        def done(
            outcome: Optional[ActionOutcome],
            error: Optional[BaseException],
        ) -> None:
            if error is not None:
                Dialogs.showSnack(self.page, str(error), error=True)
                return
            assert outcome is not None
            if outcome.success:
                Dialogs.showSnack(self.page, outcome.title)
                try:
                    self.store.save()
                except Exception:
                    pass
                self.check(project)
                return
            Dialogs.showSnack(self.page, outcome.message or outcome.title, error=True)

        self.busy.runOrSnack("Matching Git…", work, on_done=done)

    def _runOverwriteRemote(self, project: ProjectConfig) -> None:
        def work() -> ActionOutcome:
            return self.git.push(project, force=True)

        def done(
            outcome: Optional[ActionOutcome],
            error: Optional[BaseException],
        ) -> None:
            if error is not None:
                Dialogs.showSnack(self.page, str(error), error=True)
                return
            assert outcome is not None
            if outcome.success:
                Dialogs.showSnack(
                    self.page,
                    outcome.title + (f" — {outcome.message}" if outcome.message else ""),
                )
                self.check(project)
                return
            Dialogs.showSnack(self.page, outcome.message or outcome.title, error=True)

        self.busy.runOrSnack("Overwriting remote…", work, on_done=done)

    def _onMergeFailureChoice(self, project: ProjectConfig, action_id: ActionId) -> None:
        if action_id == ActionId.VIEW_DIFFS:
            self._openProject(project.id)
            return
        if action_id == ActionId.CANCEL:
            return
        if action_id == ActionId.OPEN_SETTINGS:
            self.openAddProjectDialog(existing=project)
            return
        if action_id == ActionId.RETRY:
            self.openMergeDialog(project.id)
            return

    # --------------------------------------------------------
    # Method: openManageAccountsDialog
    # Purpose: List, add, edit, and remove saved Git identities.
    # --------------------------------------------------------
    def openManageAccountsDialog(self) -> None:
        list_column = ft.Column(
            spacing=8,
            scroll=ft.ScrollMode.AUTO,
            height=dialogHeight(self.page, preferred=280),
        )
        empty_hint = ft.Text(
            "No saved accounts yet. Add one to autofill Git username and email "
            "when creating projects.",
            size=13,
            color=ft.Colors.ON_SURFACE_VARIANT,
        )

        def rebuild_list() -> None:
            list_column.controls.clear()
            if not self.store.accounts:
                list_column.controls.append(empty_hint)
                return
            for account in self.store.accounts:
                def edit_account(
                    _e: ft.ControlEvent,
                    acc: VaultAccount = account,
                ) -> None:
                    open_account_form(acc)

                def remove_account(
                    _e: ft.ControlEvent,
                    acc: VaultAccount = account,
                ) -> None:
                    def confirm() -> None:
                        self.store.removeAccount(acc.id)
                        Dialogs.showSnack(self.page, f"Removed account “{acc.label}”")
                        rebuild_list()
                        self.page.update()

                    Dialogs.showYesNo(
                        self.page,
                        title="Remove account?",
                        message=(
                            f"Remove “{acc.label}” from saved Git accounts?\n"
                            "Existing projects keep their username and email."
                        ),
                        confirm_label="Remove",
                        on_confirm=confirm,
                    )

                list_column.controls.append(
                    ft.Container(
                        padding=10,
                        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                        border_radius=8,
                        content=ft.Row(
                            [
                                ft.Column(
                                    [
                                        ft.Text(
                                            account.label,
                                            weight=ft.FontWeight.W_600,
                                            size=14,
                                        ),
                                        ft.Text(
                                            f"{account.username} · {account.email}",
                                            size=12,
                                            color=ft.Colors.ON_SURFACE_VARIANT,
                                        ),
                                    ],
                                    spacing=2,
                                    expand=True,
                                ),
                                ft.IconButton(
                                    icon=ft.Icons.EDIT,
                                    tooltip="Edit account",
                                    on_click=edit_account,
                                ),
                                ft.IconButton(
                                    icon=ft.Icons.DELETE_OUTLINE,
                                    tooltip="Remove account",
                                    on_click=remove_account,
                                ),
                            ],
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    )
                )

        def open_account_form(existing: Optional[VaultAccount] = None) -> None:
            editing = existing is not None
            label_field = ft.TextField(
                label="Label",
                value=existing.label if existing else "",
                hint_text="e.g. Work GitHub",
            )
            user_field = ft.TextField(
                label="Git username",
                value=existing.username if existing else "",
            )
            email_field = ft.TextField(
                label="Git email",
                value=existing.email if existing else "",
            )
            form_error = ft.Text("", color=ft.Colors.RED_400, size=12)

            def close_form() -> None:
                self.page.pop_dialog()

            def save_account(_e: ft.ControlEvent) -> None:
                label = (label_field.value or "").strip()
                username = (user_field.value or "").strip()
                email = (email_field.value or "").strip()
                try:
                    if editing and existing is not None:
                        account = VaultAccount(
                            id=existing.id,
                            label=label,
                            username=username,
                            email=email,
                        )
                        self.store.updateAccount(account)
                        snack = "Account updated"
                    else:
                        account = VaultAccount(
                            id=str(uuid.uuid4()),
                            label=label,
                            username=username,
                            email=email,
                        )
                        self.store.addAccount(account)
                        snack = "Account added"
                except ValueError as exc:
                    form_error.value = str(exc)
                    self.page.update()
                    return
                except KeyError as exc:
                    form_error.value = str(exc)
                    self.page.update()
                    return

                # Pop the form before the snack — showSnack uses show_dialog
                # and would otherwise steal the dialog stack.
                close_form()
                rebuild_list()
                Dialogs.showSnack(self.page, snack)
                self.page.update()

            form_dialog = ft.AlertDialog(
                modal=True,
                scrollable=True,
                title=ft.Text("Edit account" if editing else "Add account"),
                content=ft.Container(
                    width=dialogWidth(self.page, preferred=400),
                    content=ft.Column(
                        [label_field, user_field, email_field, form_error],
                        tight=True,
                        spacing=10,
                        scroll=ft.ScrollMode.AUTO,
                    ),
                ),
                actions=[
                    ft.TextButton("Cancel", on_click=lambda _e: close_form()),
                    ft.FilledButton(
                        "Save",
                        on_click=save_account,
                    ),
                ],
                actions_alignment=ft.MainAxisAlignment.END,
            )
            self.page.show_dialog(form_dialog)

        def close() -> None:
            self.page.pop_dialog()

        rebuild_list()
        dialog = ft.AlertDialog(
            modal=True,
            scrollable=True,
            title=ft.Text("Git accounts"),
            content=ft.Container(
                width=dialogWidth(self.page, preferred=480),
                content=ft.Column(
                    [
                        ft.Text(
                            "Saved identities autofill Git username and email "
                            "when you add or edit a project.",
                            size=13,
                            color=ft.Colors.ON_SURFACE_VARIANT,
                        ),
                        list_column,
                    ],
                    spacing=12,
                    tight=True,
                ),
            ),
            actions=[
                ft.TextButton("Close", on_click=lambda _e: close()),
                ft.OutlinedButton(
                    "Add account",
                    icon=ft.Icons.ADD,
                    on_click=lambda _e: open_account_form(),
                ),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self.page.show_dialog(dialog)

    # --------------------------------------------------------
    # Method: openAddProjectDialog
    # Purpose: Folder picker + Git settings form.
    # --------------------------------------------------------
    def openAddProjectDialog(
        self, existing: Optional[ProjectConfig] = None,
        on_saved: Optional[Callable[[], None]] = None,
    ) -> None:
        editing = existing is not None
        # Fixed trailing slot so rows with/without icon buttons share one width.
        trailing_slot_width = 40

        def field_row(
            field: ft.Control,
            trailing: Optional[ft.Control] = None,
        ) -> ft.Row:
            end = trailing if trailing is not None else ft.Container(
                width=trailing_slot_width
            )
            return ft.Row(
                [field, end],
                spacing=4,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )

        def build_account_options() -> list[ft.DropdownOption]:
            options: list[ft.DropdownOption] = [
                ft.DropdownOption(key="", text="(Manual)")
            ]
            for account in self.store.accounts:
                options.append(
                    ft.DropdownOption(
                        key=account.id,
                        text=f"{account.label} ({account.username})",
                    )
                )
            return options

        def find_matching_account_id(username: str, email: str) -> str:
            user = (username or "").strip()
            mail = (email or "").strip()
            for account in self.store.accounts:
                if account.username == user and account.email == mail:
                    return account.id
            return ""

        initial_account_id = ""
        if existing:
            initial_account_id = find_matching_account_id(
                existing.username,
                existing.email,
            )

        selected_account_id = {"value": initial_account_id}
        account_field = ft.Dropdown(
            label="Account picker",
            hint_text="Fills Git username and email",
            value=initial_account_id or None,
            options=build_account_options(),
            expand=True,
            dense=True,
        )
        name_field = ft.TextField(
            label="Display name",
            value=existing.name if existing else "",
            expand=True,
            dense=True,
        )
        path_field = ft.TextField(
            label="Folder path",
            value=existing.path if existing else "",
            hint_text="Type a path (e.g. ~/Projects/my-app) or Browse",
            expand=True,
            dense=True,
        )
        remote_field = ft.TextField(
            label="Remote URL (HTTPS)",
            value=existing.remote_url if existing else "",
            expand=True,
            dense=True,
        )
        user_field = ft.TextField(
            label="Git username",
            value=existing.username if existing else "",
            expand=True,
            dense=True,
        )
        email_field = ft.TextField(
            label="Git email",
            value=existing.email if existing else "",
            expand=True,
            dense=True,
        )
        pat_field = ft.TextField(
            label="Personal Access Token (PAT)",
            value=existing.pat if existing else "",
            password=True,
            can_reveal_password=True,
            expand=True,
            dense=True,
        )
        initial_branch = (existing.default_branch if existing else "") or ""
        branch_options: list[ft.DropdownOption] = []
        if initial_branch:
            branch_options.append(
                ft.DropdownOption(key=initial_branch, text=initial_branch)
            )
        elif existing and existing.path:
            for name in self.git.suggestBranchNames(existing.path):
                branch_options.append(ft.DropdownOption(key=name, text=name))
            if branch_options:
                initial_branch = branch_options[0].key or "main"
        branch_field = ft.Dropdown(
            label="Default branch",
            hint_text="Pick a folder or Refresh — new / empty remotes use main",
            value=initial_branch or None,
            options=branch_options,
            editable=True,
            expand=True,
            dense=True,
        )
        init_checkbox = ft.Checkbox(
            label="Initialize Git in this folder",
            value=False,
            visible=not editing,
        )
        note_text = ft.Text(size=12)
        note_area = ft.Column(
            [ft.Semantics(content=note_text, live_region=True)],
            visible=False,
            height=60,
            scroll=ft.ScrollMode.ADAPTIVE,
        )
        applying_account = {"active": False}
        from_git = {"value": False}

        this_computer_hint = "Publish a folder on this computer to Git."
        from_git_hint = (
            "Clone a Git repo into an empty folder on this computer."
        )
        def apply_from_git_mode(enabled: bool) -> None:
            from_git["value"] = enabled
            if enabled:
                init_checkbox.visible = False
                path_field.label = "Empty folder to clone into"
                path_field.hint_text = "Must be empty — type a path or Browse"
                branch_field.hint_text = (
                    "Refresh loads remote branches, then clone that branch"
                )
            else:
                path = expandFolderPath(path_field.value or "")
                init_checkbox.visible = not path or not self.git.isRepo(path)
                path_field.label = "Folder path"
                path_field.hint_text = "Type a path (e.g. ~/Projects/my-app) or Browse"
                branch_field.hint_text = (
                    "Pick a folder or Refresh — new / empty remotes use main"
                )

        def on_mode_change(e: ft.ControlEvent) -> None:
            idx = 0
            control = getattr(e, "control", None)
            if control is not None:
                idx = int(getattr(control, "selected_index", 0) or 0)
            apply_from_git_mode(idx == 1)
            clear_note()
            self.page.update()

        def maybe_fill_name_from_url() -> None:
            if editing or (name_field.value or "").strip():
                return
            derived = GitService.displayNameFromRemoteUrl(
                (remote_field.value or "").strip()
            )
            if derived:
                name_field.value = derived

        def on_remote_change(_e: ft.ControlEvent) -> None:
            maybe_fill_name_from_url()
            self.page.update()

        remote_field.on_change = on_remote_change

        def resolve_account(raw: str) -> Optional[VaultAccount]:
            return findAccountByKey(self.store.accounts, raw)

        def apply_account_identity(account: VaultAccount) -> None:
            selected_account_id["value"] = account.id
            account_field.value = account.id
            applying_account["active"] = True
            try:
                user_field.value = account.username
                email_field.value = account.email
            finally:
                applying_account["active"] = False

        def on_account_select(e: ft.ControlEvent) -> None:
            raw = ""
            control = getattr(e, "control", None)
            if control is not None:
                raw = (getattr(control, "value", None) or "").strip()
            if not raw:
                raw = (account_field.value or "").strip()
            if not raw:
                selected_account_id["value"] = ""
                self.page.update()
                return
            account = resolve_account(raw)
            if account is None:
                selected_account_id["value"] = ""
                self.page.update()
                return
            apply_account_identity(account)
            self.page.update()

        def on_identity_edit(_e: ft.ControlEvent) -> None:
            if applying_account["active"]:
                return
            acc_id = selected_account_id["value"]
            if not acc_id:
                return
            account = self.store.getAccount(acc_id)
            if not account:
                selected_account_id["value"] = ""
                account_field.value = None
                self.page.update()
                return
            current_user = (user_field.value or "").strip()
            current_email = (email_field.value or "").strip()
            if current_user != account.username or current_email != account.email:
                selected_account_id["value"] = ""
                account_field.value = None
                self.page.update()

        account_field.on_select = on_account_select
        user_field.on_change = on_identity_edit
        email_field.on_change = on_identity_edit

        def set_error(message: str) -> None:
            note_text.color = ft.Colors.RED_400
            note_text.value = message
            note_area.visible = True

        def set_info(message: str) -> None:
            note_text.color = ft.Colors.ON_SURFACE_VARIANT
            note_text.value = message
            note_area.visible = True

        def clear_note() -> None:
            note_text.value = ""
            note_area.visible = False

        def note_existing_if_any() -> None:
            if editing:
                return
            path = (path_field.value or "").strip()
            branch = (branch_field.value or "").strip()
            if not path or not branch:
                return
            dup = self.store.findDuplicate(path, branch)
            if dup is not None:
                set_info(
                    f"Already on the dashboard as “{dup.name}” for {branch}. "
                    "Save will update that card."
                )

        def ensure_branch_option(name: str) -> None:
            name = (name or "").strip()
            if not name:
                return
            existing_keys = {
                (opt.key or opt.text or "")
                for opt in (branch_field.options or [])
            }
            if name not in existing_keys:
                branch_field.options = list(branch_field.options or []) + [
                    ft.DropdownOption(key=name, text=name)
                ]
            branch_field.value = name

        def apply_selected_path(selected: str) -> None:
            selected = expandFolderPath(selected)
            if not selected:
                return
            path_field.value = selected
            if not (name_field.value or "").strip():
                name_field.value = (
                    selected.replace("\\", "/").rstrip("/").split("/")[-1]
                )
            if from_git["value"]:
                init_checkbox.visible = False
                if self.git.isRepo(selected):
                    set_error(
                        "This folder is already a Git repo. "
                        "Use the This computer tab, or pick an empty folder."
                    )
                elif not self.git.isEmptyDirectory(selected):
                    set_error("Choose an empty folder to clone into.")
                else:
                    clear_note()
                    note_existing_if_any()
                self.page.update()
                return
            if self.git.isRepo(selected):
                remote_field.value = self.git.detectRemoteUrl(selected) or remote_field.value
                names = self.git.suggestBranchNames(selected)
                if names:
                    branch_field.options = [
                        ft.DropdownOption(key=name, text=name) for name in names
                    ]
                    branch_field.value = names[0]
                uname, uemail = self.git.detectLocalUser(selected)
                if uname and not user_field.value:
                    user_field.value = uname
                if uemail and not email_field.value:
                    email_field.value = uemail
                init_checkbox.value = False
                init_checkbox.visible = False
            else:
                init_checkbox.visible = True
                if Path(selected).is_dir():
                    branch_field.options = [
                        ft.DropdownOption(key="main", text="main")
                    ]
                    branch_field.value = "main"
            clear_note()
            note_existing_if_any()
            self.page.update()

        def commit_typed_path(_e: ft.ControlEvent) -> None:
            raw = (path_field.value or "").strip()
            if not raw:
                return
            apply_selected_path(raw)

        path_field.on_blur = commit_typed_path
        path_field.on_submit = commit_typed_path

        def pick_folder(_e: ft.ControlEvent) -> None:
            selected, error = pickDirectory(
                title="Select project folder",
                initial_directory=(path_field.value or "").strip(),
            )
            if error:
                set_error(error)
                self.page.update()
                return
            if not selected:
                return
            apply_selected_path(selected)

        def refresh_branches(_e: ft.ControlEvent) -> None:
            path = expandFolderPath(path_field.value or "")
            if path:
                path_field.value = path
            remote = (remote_field.value or "").strip()
            if not remote:
                set_error("Enter a remote URL first.")
                self.page.update()
                return
            if not from_git["value"] and not path:
                set_error("Enter a folder path first.")
                self.page.update()
                return

            temp = ProjectConfig(
                id="temp-branch-list",
                name="temp",
                path=path,
                remote_url=remote,
                username=(user_field.value or "").strip(),
                email=(email_field.value or "").strip(),
                pat=(pat_field.value or "").strip(),
            )

            def work() -> tuple[list[str], str, str]:
                return self.git.listRemoteBranches(temp)

            def done(
                result: Optional[tuple[list[str], str, str]],
                error: Optional[BaseException],
            ) -> None:
                if error is not None:
                    set_error(str(error))
                    self.page.update()
                    return
                assert result is not None
                branches, remote_default, err = result
                if err:
                    set_error(err)
                    self.page.update()
                    return

                empty_remote = not branches
                if empty_remote:
                    if from_git["value"]:
                        set_error(
                            "Remote has no branches yet. "
                            "Use This computer to publish the first commit."
                        )
                        self.page.update()
                        return
                    branches = self.git.suggestBranchNames(path)
                    remote_default = branches[0] if branches else "main"
                    set_info(
                        "Remote has no branches yet — using "
                        f"{remote_default} for the first push."
                    )
                else:
                    clear_note()

                branch_field.options = [
                    ft.DropdownOption(key=name, text=name) for name in branches
                ]
                current = (branch_field.value or "").strip()
                if current and current in branches:
                    branch_field.value = current
                elif remote_default and remote_default in branches:
                    branch_field.value = remote_default
                else:
                    branch_field.value = branches[0]
                note_existing_if_any()
                self.page.update()

            set_info("Loading branches from Git…")
            self.page.update()
            self.busy.runOrSnack("Loading branches…", work, on_done=done)

        def close() -> None:
            self.page.pop_dialog()

        save_button = ft.FilledButton("Save")
        save_busy_note = "Another operation was running. Try Save again."

        def save(_e: ft.ControlEvent) -> None:
            if self.busy.busy:
                set_info(save_busy_note)
                self.page.update()
                return
            path = expandFolderPath(path_field.value or "")
            if path:
                path_field.value = path
            name = (name_field.value or "").strip()
            if from_git["value"] and not name:
                maybe_fill_name_from_url()
                name = (name_field.value or "").strip()
            if not path:
                set_error("Enter a folder path or use Browse.")
                self.page.update()
                return
            if not name:
                set_error("Enter a display name.")
                self.page.update()
                return
            clone_from_git = from_git["value"] and not editing
            if clone_from_git:
                remote_url = (remote_field.value or "").strip()
                if not remote_url:
                    set_error("Enter a remote URL.")
                    self.page.update()
                    return
                if self.git.isRepo(path):
                    set_error(
                        "This folder is already a Git repo. "
                        "Use the This computer tab instead."
                    )
                    self.page.update()
                    return
                if not self.git.isEmptyDirectory(path):
                    set_error("Choose an empty folder to clone into.")
                    self.page.update()
                    return
                branch_value = (branch_field.value or "").strip()
            else:
                branch_value = self.git.resolveBranchForSave(
                    path,
                    (branch_field.value or "").strip(),
                )
                ensure_branch_option(branch_value)
                branch_field.value = branch_value

            dup = self.store.findDuplicate(
                path,
                branch_value,
                exclude_id=existing.id if existing else None,
            )
            updating_existing = False
            if editing:
                if dup is not None:
                    set_error(
                        f"This folder is already tracked for branch {branch_value}."
                    )
                    self.page.update()
                    return
                project = existing
            elif dup is not None:
                # Same folder+branch already on the dashboard — update that card.
                project = dup
                updating_existing = True
            else:
                project = ProjectConfig(
                    id=str(uuid.uuid4()),
                    name=name,
                    path=path,
                )
            project.name = name
            project.path = path
            project.remote_url = (remote_field.value or "").strip()
            project.username = (user_field.value or "").strip()
            project.email = (email_field.value or "").strip()
            project.pat = (pat_field.value or "").strip()
            project.default_branch = branch_value
            should_init = init_checkbox.visible and bool(init_checkbox.value)

            def work() -> tuple[Optional[ActionOutcome], Optional[str]]:
                """Return the outcome or an error, or (None, None) to request initialization."""
                if clone_from_git:
                    clone_out = self.git.cloneRepo(project, path, branch_value)
                    if not clone_out.success:
                        return None, clone_out.message or clone_out.title
                    detected = self.git.detectBranch(path)
                    if detected:
                        project.default_branch = detected
                    if updating_existing:
                        self.store.updateProject(project)
                    else:
                        self.store.addProject(project)
                    return clone_out, None

                if not self.git.isRepo(path):
                    if should_init:
                        outcome = self.git.initRepo(path, branch_value)
                        if not outcome.success:
                            return None, outcome.message or outcome.title
                    else:
                        return None, None

                if project.remote_url:
                    remote_outcome = self.git.setRemote(path, project.remote_url)
                    if not remote_outcome.success:
                        return None, remote_outcome.message or remote_outcome.title

                self.git.applyLocalIdentity(path, project.username, project.email)
                switch = self.git.checkoutSavedBranch(project)
                if editing or updating_existing:
                    self.store.updateProject(project)
                else:
                    self.store.addProject(project)
                return switch, None

            def done(
                result: Optional[tuple[Optional[ActionOutcome], Optional[str]]],
                error: Optional[BaseException],
            ) -> None:
                save_button.disabled = False
                if error is not None:
                    set_error(str(error))
                    self.page.update()
                    return
                assert result is not None
                switch, err_msg = result
                if err_msg:
                    set_error(err_msg)
                    self.page.update()
                    return
                if switch is None:
                    if not from_git["value"]:
                        init_checkbox.visible = True
                        set_error(
                            "This folder is not a Git repository. "
                            "Check Initialize Git or choose another folder."
                        )
                    self.page.update()
                    return
                self.statuses.pop(project.id, None)
                if not switch.success:
                    # Still saved the picked branch; tell the user why checkout failed.
                    set_error(switch.message or switch.title)
                    self.page.update()
                    self.check(project)
                    return

                close()
                if updating_existing:
                    Dialogs.showSnack(
                        self.page,
                        f"Updated existing project “{project.name}”",
                    )
                elif switch.message and (
                    switch.title.startswith("Switched")
                    or switch.title.startswith("Ready for first push")
                    or switch.title.startswith("Cloned")
                ):
                    Dialogs.showSnack(
                        self.page,
                        switch.title
                        + (f" — {switch.message}" if switch.message else ""),
                    )
                else:
                    Dialogs.showSnack(self.page, "Project saved")
                if on_saved:
                    on_saved()
                else:
                    self.check(project)

            save_button.disabled = True
            set_info("Saving project…")
            self.page.update()
            if not self.busy.runOrSnack("Saving project…", work, on_done=done):
                save_button.disabled = False
                set_info(save_busy_note)
                self.page.update()

        save_button.on_click = save

        browse_button = ft.IconButton(
            icon=ft.Icons.FOLDER_OPEN,
            tooltip="Browse for a folder",
            on_click=pick_folder,
            width=trailing_slot_width,
        )
        refresh_button = ft.IconButton(
            icon=ft.Icons.REFRESH,
            tooltip="Load branches from Git",
            on_click=refresh_branches,
            width=trailing_slot_width,
        )
        form_controls: list[ft.Control] = [
            field_row(account_field),
            field_row(name_field),
            field_row(path_field, browse_button),
            field_row(remote_field),
            field_row(user_field),
            field_row(email_field),
            field_row(pat_field),
            field_row(branch_field, refresh_button),
        ]
        if not editing:
            form_controls.insert(
                0,
                ft.Tabs(
                    length=2,
                    selected_index=0,
                    on_change=on_mode_change,
                    content=ft.Column(
                        [
                            ft.TabBar(
                                tabs=[
                                    ft.Tab(label="This computer"),
                                    ft.Tab(label="From Git"),
                                ]
                            ),
                            ft.TabBarView(
                                height=40,
                                controls=[
                                    ft.Text(
                                        this_computer_hint,
                                        size=12,
                                        color=ft.Colors.ON_SURFACE_VARIANT,
                                    ),
                                    ft.Text(
                                        from_git_hint,
                                        size=12,
                                        color=ft.Colors.ON_SURFACE_VARIANT,
                                    ),
                                ],
                            ),
                        ],
                        tight=True,
                    ),
                ),
            )
        fields = ft.Column(
            form_controls,
            scroll=ft.ScrollMode.ADAPTIVE,
            expand=True,
        )
        dialog = ft.AlertDialog(
            modal=True,
            title=ft.Text("Edit project" if editing else "Add project"),
            inset_padding=ft.Padding.symmetric(horizontal=16, vertical=16),
            content_padding=ft.Padding(left=24, top=12, right=24, bottom=0),
            content=ft.Container(
                width=560,
                height=580,
                content=ft.Column(
                    [fields, init_checkbox, note_area],
                    spacing=8,
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                ),
            ),
            actions=[
                ft.TextButton("Cancel", on_click=lambda _e: close()),
                save_button,
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        self.page.show_dialog(dialog)
