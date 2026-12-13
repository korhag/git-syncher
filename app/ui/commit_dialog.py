"""Review local changes without touching the index or contacting the remote."""
from __future__ import annotations

import asyncio
from typing import Callable

import flet as ft

from app.core import refresh
from app.core.commit_preview import CommitPreview
from app.core.git_service import GitService
from app.models.project import FileChange, ProjectConfig
from app.ui.comparison import ComparisonDialog

_COLORS = {
    "Modified": ft.Colors.AMBER_400,
    "New": ft.Colors.GREEN_400,
    "Deleted": ft.Colors.RED_400,
    "Renamed": ft.Colors.BLUE_300,
    "Conflict": ft.Colors.ORANGE_400,
}


class CommitDialog:
    def __init__(
        self, page: ft.Page, git: GitService, project: ProjectConfig,
        on_commit: Callable[[str, str], None], message: str = "", new_branch: str = "",
    ):
        self.page = page
        self.git = git
        self.project = project
        self.on_commit = on_commit
        self.preview: CommitPreview | None = None
        self.task: asyncio.Task | None = None
        self.closed = False

        self.message = ft.TextField(
            label="Commit message", value=message, multiline=True,
            min_lines=2, max_lines=5, autofocus=True,
        )
        self.branch = ft.TextField(label="Branch name", value=new_branch, visible=bool(new_branch))
        self.toggle = ft.Checkbox(
            label="Put this on a new branch and push it", value=bool(new_branch),
            on_change=self._toggleBranch,
        )
        self.summary = ft.Text(weight=ft.FontWeight.W_600, size=14)
        self.note = ft.Text(size=12, color=ft.Colors.AMBER_400, visible=False)
        self.loading = ft.ProgressBar(visible=False)
        self.refresh = ft.IconButton(
            icon=ft.Icons.REFRESH, tooltip="Refresh local changes",
            on_click=lambda _: self._start(),
        )
        self.commit = ft.FilledButton("Commit", disabled=True, on_click=self._confirm)
        self.files = ft.ListView(expand=True, spacing=8)
        self.form = [
            self.message, self.toggle, self.branch,
            ft.Text("All changes will be committed using the files on disk, including edits "
                    "made after staging.", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
        ]
        self.files.controls = self.form.copy()
        self.dialog = ft.AlertDialog(
            modal=True, title=ft.Text("Commit changes"),
            inset_padding=ft.Padding.symmetric(horizontal=12, vertical=12),
            content_padding=ft.Padding(left=18, top=6, right=18, bottom=0),
            content=ft.Container(
                width=620, height=530,
                content=ft.Column([
                    ft.Row([ft.Container(content=self.summary, expand=True), self.refresh]),
                    self.loading, self.note, self.files,
                ], spacing=6, horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
            ),
            actions=[
                ft.TextButton("Cancel", on_click=self._cancel),
                self.commit,
            ],
            on_dismiss=lambda _: self._stop(),
        )

    def show(self):
        self.page.show_dialog(self.dialog)
        self._start()

    def _stop(self):
        self.closed = True
        if self.task and not self.task.done():
            self.task.cancel()

    def _cancel(self, _event):
        self._stop()
        self.page.pop_dialog()

    def _toggleBranch(self, _event):
        self.branch.visible = self.toggle.value
        self._updateControls()
        self.page.update()

    def _updateControls(self):
        count = len(self.preview.changes) if self.preview else 0
        self.commit.content = (
            f"Commit all {count} files" if count > 1 else "Commit 1 file" if count else "Commit"
        ) + (" and push" if self.toggle.value else "")
        self.loading.visible = self.refresh.disabled = self.files.disabled = bool(self.task)
        self.commit.disabled = not count or bool(self.task)

    def _notice(self, message: str):
        self.note.value = message
        self.note.visible = bool(message)

    def _fileRow(self, change: FileChange):
        return ft.Row([
            ft.Column([
                ft.Text(change.displayPath, selectable=True, size=13),
                ft.Row([
                    ft.Text(change.label, color=_COLORS.get(change.label), size=12),
                    ft.Text(change.modifiedLabel, size=12, color=ft.Colors.ON_SURFACE_VARIANT,
                            tooltip="File modification time on this computer"),
                ], spacing=8, wrap=True, run_spacing=0),
            ], spacing=2, expand=True),
            ft.TextButton("Compare", on_click=lambda _: self._start(change=change)),
        ], spacing=4)

    def _renderPreview(self, preview: CommitPreview):
        changes = preview.changes
        count = len(changes)
        self.summary.value = (
            f"{count} {'file' if count == 1 else 'files'} · {FileChange.breakdown(changes)}"
            if count else "No local changes to commit"
        )
        if preview.suggestion and not self.message.value:
            self.message.value = preview.suggestion
        self.files.controls = [
            *self.form, ft.Divider(),
            ft.Text(f"Local changes · {preview.branch or 'Detached HEAD'} · newest first", size=12),
            *(self._fileRow(change) for change in changes),
        ]
        self.preview = preview

    def _confirm(self, _event):
        if not self.preview or not self.preview.changes:
            return
        if not (self.message.value or "").strip():
            self._notice("Enter a commit message.")
        elif self.toggle.value and not (self.branch.value or "").strip():
            self._notice("Enter a branch name.")
        else:
            self._start(confirm=True)
            return
        self.page.update()

    def _start(self, *, confirm=False, change: FileChange | None = None):
        if self.task or self.closed:
            return
        self._notice("")
        self.task = asyncio.create_task(self._inspect(confirm, change))
        self._updateControls()
        self.page.update()

    async def _inspect(self, confirm: bool, change: FileChange | None):
        branch = (self.branch.value or "").strip() if self.toggle.value else ""
        try:
            if change is not None:
                await ComparisonDialog(
                    self.page, self.git, self.project.path, change, head=self.preview.head
                ).show()
                return
            current = await refresh.runReview(
                self.git, self.project.path, new_branch=branch if confirm else "",
                suggest=self.preview is None and not self.message.value,
            )
            if self.closed:
                return
            if confirm and self.preview.signature != current.signature:
                self._notice("Local changes or branch changed. Review the updated list before committing.")
            elif current.problem:
                self._notice(current.problem)
            elif confirm and current.changes:
                self.closed = True
                self.page.pop_dialog()
                self.on_commit(self.message.value.strip(), branch)
                return
            self._renderPreview(current)
        except TimeoutError:
            self._notice("Checking files timed out. Refresh to try again.")
        except ValueError as exc:
            self._notice(str(exc))
        except (OSError, RuntimeError):
            self._notice("Could not check files. Refresh to try again.")
        finally:
            self.task = None
            if not self.closed:
                self._updateControls()
                self.page.update()
