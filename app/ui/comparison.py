"""One read-only comparison dialog shared by Commit and the project view."""
from __future__ import annotations

import asyncio

import flet as ft

from app.core import refresh
from app.core.comparison import Comparison, Line, MAX_VISIBLE, visibleRows
from app.models.project import FileChange, ProjectStatus

_COLORS = {
    "Added": ft.Colors.GREEN_300, "Removed": ft.Colors.RED_300,
    "Modified": ft.Colors.AMBER_300, "Unchanged": ft.Colors.ON_SURFACE_VARIANT,
}


class ComparisonDialog:
    def __init__(self, page, git, path: str, change: FileChange, *,
                 head: str | None = None, status: ProjectStatus | None = None):
        self.page, self.git, self.path = page, git, path
        self.change, self.head, self.status = change, head, status
        self.cloud = False
        self.closed = False
        self.result: Comparison | None = None
        self.task = None
        self.expanded = set()
        self.position = 0
        self.start = 0
        self.targets = []
        self.controls = ft.Column(spacing=6, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self.body = ft.Column(expand=True, spacing=3, scroll=ft.ScrollMode.AUTO,
                              horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self.dialog = ft.AlertDialog(
            modal=True, title=ft.Text(f"Compare: {change.displayPath}", size=17,
                                      max_lines=2, overflow=ft.TextOverflow.ELLIPSIS,
                                      tooltip=change.displayPath),
            inset_padding=ft.Padding.all(10),
            title_padding=ft.Padding(left=16, top=12, right=16, bottom=0),
            content_padding=ft.Padding(left=14, top=6, right=14, bottom=0),
            content=ft.Container(content=self.controls, width=1150, height=740),
            actions=[ft.TextButton("Close", on_click=self.close)],
            on_dismiss=lambda _: self._stop(),
        )

    def show(self):
        self.previous_resize = self.page.on_resize
        self.page.on_resize = self._resize
        self.page.show_dialog(self.dialog)
        return self.load(False)

    def _resize(self, event):
        if self.previous_resize:
            self.previous_resize(event)
        if self.result and not self.closed:
            self.render()

    def _stop(self):
        if not self.closed:
            self.closed = True
            self.page.on_resize = self.previous_resize
            if self.task and not self.task.done():
                self.task.cancel()

    def close(self, _event):
        self._stop()
        self.page.pop_dialog()

    def _selector(self):
        if self.status is None:
            return []
        return [ft.Row([
            ft.TextButton("Local commit vs current file", icon=None if self.cloud else ft.Icons.CHECK,
                          on_click=lambda _: self.load(False)),
            ft.TextButton("Cloud vs current file", icon=ft.Icons.CHECK if self.cloud else None,
                          on_click=lambda _: self.load(True)),
        ], wrap=True, spacing=4, run_spacing=0)]

    def load(self, cloud):
        if self.task and not self.task.done():
            self.task.cancel()
        self.cloud = cloud
        self.result = None
        self.expanded.clear()
        self.position = self.start = 0
        self.controls.controls = [*self._selector(), ft.ProgressBar(), ft.Text("Comparing versions…")]
        self.dialog.actions[0].content = "Cancel"
        self.page.update()
        self.task = asyncio.create_task(self._load(cloud))
        return self.task

    async def _load(self, cloud):
        status = self.status
        try:
            if cloud and (not status.cloud_commit or not status.cloud_checked):
                raise ValueError("No verified cloud commit is available. Refresh the project and try again.")
            result = await refresh.runReview(
                self.git, self.path, change=self.change.toDict(), cloud=cloud,
                branch=f"origin/{status.comparedGitBranch()}" if cloud else "",
                head=status.cloud_commit if cloud else self.head,
                checked=status.cloud_checked if cloud else None,
            )
            if not isinstance(result, Comparison):
                raise ValueError("Could not load this file comparison.")
        except TimeoutError:
            error = "Comparison timed out. Close and try again."
        except ValueError as exc:
            error = str(exc)
        except (RuntimeError, OSError):
            error = "Could not read these versions. Refresh the project and try again."
        else:
            if not self.closed and self.task is asyncio.current_task():
                self.result = result
                self.dialog.actions[0].content = "Close"
                self.render()
            return
        if not self.closed and self.task is asyncio.current_task():
            self.dialog.actions[0].content = "Close"
            self.controls.controls = [*self._selector(), ft.Text(error)]
            self.page.update()

    def _heading(self, left):
        r = self.result
        if left:
            title = "Cloud commit" if r.cloud else "Last local commit"
            desc = (f"{r.branch} · {r.commit} · {ProjectStatus.formatTime(r.committed)}"
                    if r.commit else "No local commits yet")
        else:
            title = "Current local file"
            desc = ProjectStatus.formatTime(r.modified) if r.modified is not None else "Missing on disk"
        return ft.Container(
            content=ft.Column([ft.Text(title, size=13, weight=ft.FontWeight.BOLD),
                               ft.Text(desc, size=11, tooltip=desc, max_lines=2,
                                       overflow=ft.TextOverflow.ELLIPSIS)], spacing=1),
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGHEST, padding=7, border_radius=5, expand=True,
        )

    def _cell(self, line: Line, left: bool, narrow: bool):
        number = line.before_no if left else line.after_no
        parts = line.before_parts if left else line.after_parts
        text = line.before if left else line.after
        color = _COLORS[line.kind]
        if number is None:
            text = "Absent before" if left else "Missing locally"
        spans = [
            ft.TextSpan(part, style=ft.TextStyle(
                bgcolor=("#903938" if left else "#176541") if i % 2 else None,
                color=ft.Colors.WHITE if i % 2 else None,
            )) for i, part in enumerate(parts) if part
        ]
        prefix = ("Before " if left else "After ") if narrow else ""
        return ft.Container(
            expand=not narrow, padding=6, border_radius=4,
            bgcolor=ft.Colors.with_opacity(0.10, color) if line.kind != "Unchanged" else None,
            content=ft.Row([
                ft.Text(prefix + str(number or "—"), size=11, color=color),
                ft.Text(None if spans else text or " ", spans=spans, expand=True,
                        size=13, font_family="Consolas", selectable=True,
                        color=None if number else ft.Colors.ON_SURFACE_VARIANT),
            ], spacing=8, vertical_alignment=ft.CrossAxisAlignment.START),
        )

    def _line(self, index, narrow):
        line = self.result.lines[index]
        cells = [self._cell(line, True, narrow), self._cell(line, False, narrow)]
        label = ft.Text(line.kind, width=75, size=11, color=_COLORS[line.kind],
                        weight=ft.FontWeight.W_600)
        inner = (ft.Column([label, *cells], spacing=2, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
                 if narrow else ft.Row([label, *cells], spacing=6,
                                       vertical_alignment=ft.CrossAxisAlignment.START))
        return ft.Container(content=inner, key=ft.ScrollKey(f"line-{index}"))

    async def _move(self, step):
        self.position = (self.position + step) % len(self.targets)
        target = self.targets[self.position]
        self.render(target)
        await self.body.scroll_to(scroll_key=f"line-{target}", duration=150)

    async def _prev(self, _):
        await self._move(-1)

    async def _next(self, _):
        await self._move(1)

    def _expand(self, start):
        self.expanded.add(start)
        self.render(start)

    async def _more(self, _):
        self.start += MAX_VISIBLE
        self.render()
        await self.body.scroll_to(offset=0)

    async def _back(self, _):
        self.start = max(0, self.start - MAX_VISIBLE)
        self.render()
        await self.body.scroll_to(offset=0)

    def render(self, target=None):
        r = self.result
        narrow = (self.page.width or 960) < 760
        short = (self.page.height or 860) < 610
        rows = list(visibleRows(r.lines, self.expanded))
        self.targets = [i for i, line in enumerate(r.lines) if line.kind != "Unchanged"]
        if target is not None:
            self.start = rows.index(target) // MAX_VISIBLE * MAX_VISIBLE
        content = []
        if self.start:
            content.append(ft.TextButton("Show previous lines", on_click=self._back))
        for item in rows[self.start:self.start + MAX_VISIBLE]:
            if isinstance(item, int):
                content.append(self._line(item, narrow))
            else:
                first, end = item
                count = end - first
                unit = "line" if count == 1 else "lines"
                content.append(ft.TextButton(f"Show {count} unchanged {unit}",
                                             on_click=lambda _, i=first: self._expand(i)))
        if len(rows) > self.start + MAX_VISIBLE:
            content.append(ft.TextButton("Show more lines", on_click=self._more))
        if r.cloud:
            explanation = (
                "Cloud differences can include uncommitted edits and local commits waiting to be pushed. "
                f"Cloud checked {ProjectStatus.formatTime(r.checked)}."
            )
        elif not r.commit:
            explanation = "There is no local commit yet. These lines will be added in your first commit."
        elif narrow:
            explanation = "Before shows your last local commit. After shows the file with your uncommitted edits."
        else:
            explanation = (
                "The left side shows your last local commit. "
                "The right side shows the file on disk with your uncommitted edits."
            )
        info = [ft.Text(explanation, size=12, color=ft.Colors.ON_SURFACE_VARIANT)]
        if r.note:
            info.append(ft.Text(r.note, size=13))
        if r.truncated or len(rows) > MAX_VISIBLE:
            info.append(ft.Text("Long lines are shortened to 2,000 characters." if r.truncated else
                                "Large comparison · showing up to 240 rows at a time.", size=12))
        heading = ft.Row([*([ft.Container(width=75)] if not narrow else []),
                          self._heading(True), self._heading(False)], spacing=6)
        controls = self._selector()
        if short:
            info = [*controls, *info]
            controls = []
        if self.targets:
            controls.append(ft.Row([
                ft.Text(r.summary(), expand=True, size=12),
                ft.IconButton(icon=ft.Icons.KEYBOARD_ARROW_UP, tooltip="Previous change",
                              on_click=self._prev),
                ft.IconButton(icon=ft.Icons.KEYBOARD_ARROW_DOWN, tooltip="Next change",
                              on_click=self._next),
            ], spacing=2))
        self.body.controls = [*(info if short else []), *content]
        self.controls.controls = [*controls, *([] if short else info), heading, self.body]
        self.page.update()
