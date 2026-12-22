"""A folder browser that stays in the same window as the project form."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path

import flet as ft

from app.core.folder_picker import checkFolder, createFolder, folderPath, folderPlaces, listFolders


def _icon(icon, label, action):
    return ft.IconButton(icon=icon, tooltip=label, on_click=action,
                         width=36, height=36, icon_size=20, padding=6)


def _line(value="", **kwargs):
    return ft.Text(value, size=13, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS, **kwargs)


class FolderPicker:
    def __init__(self, page: ft.Page, on_select: Callable[[str], None],
                 return_focus: ft.IconButton, validate: Callable[[str], str] | None = None):
        self.page = page
        self.on_select = on_select
        self.return_focus = return_focus
        self.validate = validate
        self.current: Path | None = None
        self.selected: Path | None = None
        self.folders: list[Path] = []
        self.matches: list[Path] = []
        self.task: asyncio.Task | None = None
        self.closed = False
        self.expanded = False
        self.preferred = (720, 530)

        self.maximize = _icon(ft.Icons.OPEN_IN_FULL, "Expand", self._expand)
        self.places_button = _icon(ft.Icons.STORAGE_ROUNDED, "Home and drives", self._places)
        self.up = _icon(ft.Icons.ARROW_UPWARD, "Up one level", self._up)
        self.address = ft.TextField(
            border_radius=10, border_color=ft.Colors.OUTLINE_VARIANT,
            dense=True, expand=True, text_size=13, hint_text="Enter a folder path",
            on_change=self._typing, on_submit=self._go,
        )
        self.crumbs = ft.Row(spacing=0, height=32, scroll=ft.ScrollMode.AUTO, auto_scroll=True)
        self.search = ft.TextField(
            border_radius=10, border_color=ft.Colors.OUTLINE_VARIANT,
            dense=True, expand=True, text_size=13, prefix_icon=ft.Icons.SEARCH,
            hint_text="Filter folders", on_change=self._filter,
        )
        self.new_button = _icon(ft.Icons.CREATE_NEW_FOLDER_OUTLINED, "New folder", self._new)
        self.new_label = ft.TextButton("New folder", icon=ft.Icons.CREATE_NEW_FOLDER_OUTLINED,
                                       on_click=self._new)
        self.tools = ft.Row([self.search, self.new_button, self.new_label], spacing=4)
        self.name = ft.TextField(dense=True, text_size=13, expand=True,
                                 hint_text="Folder name", on_submit=self._create)
        self.creation = ft.Row([
            self.name, ft.TextButton("Create", on_click=self._create),
            _icon(ft.Icons.CLOSE, "Cancel new folder", self._end_new),
        ], visible=False, spacing=2)
        self.places = ft.Column(scroll=ft.ScrollMode.AUTO, spacing=2)
        self.listing = ft.ListView(expand=True, spacing=0, padding=4)
        self.keys = ft.KeyboardListener(content=self.listing, autofocus=True,
                                        on_key_down=self._list_key)
        self.panel = ft.Container(self.keys, expand=True, border_radius=12,
                                  bgcolor=ft.Colors.SURFACE_CONTAINER_LOWEST)
        self.status = ft.Text(size=12, max_lines=1, no_wrap=True)
        # Keep the final component visible even after the window gets narrower.
        self.target = ft.ListView([self.status], horizontal=True, reverse=True, height=20,
                                  scroll=ft.ScrollMode.HIDDEN)
        self.confirm = ft.FilledButton("Select folder", on_click=self._confirm)
        self.grip = ft.GestureDetector(
            content=ft.Icon(ft.Icons.DRAG_INDICATOR, size=20, color=ft.Colors.ON_SURFACE_VARIANT),
            tooltip="Drag to resize", width=26, height=32,
            mouse_cursor=ft.MouseCursor.RESIZE_UP_LEFT_DOWN_RIGHT,
            on_pan_update=self._drag,
        )
        self.body = ft.Container(content=ft.Column([
            ft.Row([ft.Text("Select project folder", size=18, expand=True, max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS), self.places_button, self.maximize],
                   spacing=2),
            self.crumbs,
            ft.Row([self.up, self.address, _icon(ft.Icons.ARROW_FORWARD, "Go", self._go)],
                   spacing=2),
            self.tools, self.creation,
            ft.Row([self.places, self.panel], expand=True, spacing=10,
                   vertical_alignment=ft.CrossAxisAlignment.STRETCH),
            ft.Semantics(content=self.target, live_region=True),
            ft.Row([ft.TextButton("Cancel", on_click=self.cancel), self.confirm, self.grip],
                   spacing=4, alignment=ft.MainAxisAlignment.END),
        ], spacing=6, horizontal_alignment=ft.CrossAxisAlignment.STRETCH))
        self.dialog = ft.AlertDialog(
            modal=True, content=self.body, semantics_label="Select project folder",
            inset_padding=ft.Padding.all(6), content_padding=ft.Padding.all(0),
            on_dismiss=self._dismiss,
        )

    def show(self, initial: str):
        self.previous_resize = self.page.on_resize
        self.previous_keyboard = self.page.on_keyboard_event
        self.page.on_resize = self._resize
        self.page.on_keyboard_event = self._keyboard
        self._layout()
        self._set_places([Path.home()])
        self._load(initial or str(Path.home()), initial=True)
        self.page.show_dialog(self.dialog)
        self.places_task = asyncio.create_task(self._load_places())

    def _layout(self):
        max_w = max(1, (self.page.width or self.page.window.width or 960) - 16)
        max_h = max(1, (self.page.height or self.page.window.height or 860) - 16)
        w, h = self.preferred
        self.body.width = max_w if self.expanded else min(max_w, max(312, w))
        self.body.height = max_h if self.expanded else min(max_h, max(344, h))
        compact = self.body.width < 540
        self.body.padding = 10 if compact or self.body.height < 420 else 16
        self.crumbs.visible = self.body.height >= 390
        self.places_button.visible = compact
        self.new_button.visible = compact
        self.new_label.visible = not compact
        self.places.width = None if compact else 142
        self.places.expand = compact
        if not compact:
            self.panel.visible = True
        self.places.visible = not compact or not self.panel.visible
        self.grip.visible = not self.expanded
        self.maximize.icon = ft.Icons.CLOSE_FULLSCREEN if self.expanded else ft.Icons.OPEN_IN_FULL
        self.maximize.tooltip = "Restore" if self.expanded else "Expand"

    def _resize(self, event):
        if self.previous_resize:
            self.previous_resize(event)
        self._layout()
        self.page.update()

    def _expand(self, _):
        self.expanded = not self.expanded
        self._layout()
        self.page.update()

    def _drag(self, event):
        # The dialog stays centered, so its two edges move by equal amounts.
        delta = event.global_delta or event.local_delta
        if delta and not self.expanded:
            self.preferred = (self.body.width + 2 * delta.x, self.body.height + 2 * delta.y)
            self._layout()
            self.preferred = (self.body.width, self.body.height)
            self.page.update()

    def _places(self, _):
        self.panel.visible = not self.panel.visible
        self.places.visible = not self.panel.visible
        self.page.update()

    def _set_places(self, paths):
        self.places.controls = [
            ft.TextButton(
                content=_line("Home" if i == 0 else (path.name or str(path))),
                icon=ft.Icons.HOME_OUTLINED if i == 0 else ft.Icons.STORAGE_ROUNDED,
                tooltip=str(path), on_click=lambda _, p=path: self._load(p),
            ) for i, path in enumerate(paths)
        ]

    async def _load_places(self):
        try:
            paths = await asyncio.to_thread(folderPlaces)
        except OSError:
            return
        if not self.closed:
            self._set_places(paths)
            self.page.update()

    def _up(self, _):
        if self.current:
            self._load(self.current.parent)

    def _typing(self, _):
        self._interrupt()
        self._actions(False)
        self._message("Press Enter or Go to open this path.")

    def _go(self, _):
        self._load(self.address.value or "")

    def _interrupt(self):
        if self.task and not self.task.done() and self.task is not asyncio.current_task():
            self.task.cancel()

    def _actions(self, enabled):
        self.confirm.disabled = not enabled
        self.new_button.disabled = self.new_label.disabled = not enabled

    def _start(self, work, message):
        self._interrupt()
        self._actions(False)
        self._message(message)
        self.task = asyncio.create_task(work)

    def _load(self, path: str | Path, initial=False):
        if self.closed:
            return
        self.creation.visible = False
        self.panel.disabled = self.creation.disabled = self.address.disabled = False
        self.search.disabled = True
        self.tools.visible = self.panel.visible = True
        self.places.visible = not self.places_button.visible
        self.search.value = ""
        self.selected = None
        self.address.value = str(path)
        self.listing.controls = [ft.ProgressBar()]
        self.matches = self.folders = []
        self._start(self._read(path, initial), "Loading folders…")
        if not initial:
            self.page.update()

    async def _read(self, path, initial):
        try:
            if isinstance(path, str):
                path = await asyncio.to_thread(folderPath, path, self.current)
            folders = await asyncio.to_thread(listFolders, path)
        except (ValueError, OSError) as exc:
            if initial and str(path) != str(Path.home()):
                self._load(Path.home())
                return
            self.listing.controls = [
                ft.TextButton("Go home", on_click=lambda _: self._load(Path.home()))
            ]
            if self.current:
                self.listing.controls.insert(0, ft.TextButton(
                    "Return to previous folder", on_click=lambda _: self._load(self.current)))
            self._error(exc)
            return
        self.current = path
        self.search.disabled = False
        self.folders = folders
        self.up.disabled = path.parent == path
        self.crumbs.controls = []
        for part in [*reversed(path.parents), path]:
            if self.crumbs.controls:
                self.crumbs.controls.append(ft.Icon(ft.Icons.CHEVRON_RIGHT, size=16))
            self.crumbs.controls.append(ft.TextButton(
                part.name or str(part), on_click=lambda _, p=part: self._load(p),
            ))
        self._filter(None)

    def _message(self, message, error=False):
        self.status.value = self.status.tooltip = message
        self.status.color = ft.Colors.ERROR if error else ft.Colors.ON_SURFACE_VARIANT

    def _error(self, exc):
        if isinstance(exc, PermissionError):
            message = "Access denied. Choose another folder."
        elif isinstance(exc, FileExistsError):
            message = "That name already exists. Try another name."
        elif isinstance(exc, (FileNotFoundError, NotADirectoryError)):
            message = "Folder unavailable. Check the path or choose another folder."
        else:
            message = str(exc)
        self._message(message, error=True)
        self.page.update()

    def _filter(self, _):
        if self.search.disabled:
            return
        query = (self.search.value or "").casefold()
        self.matches = [p for p in self.folders if query in p.name.casefold()]
        self.listing.controls.clear()
        self._more()
        if not self.matches:
            self.listing.controls.append(ft.Container(
                _line("No matching folders" if query else "No subfolders"), padding=12))
        self._select(None)

    def _more(self, _=None):
        # Bound the first Flet update even for directories with thousands of entries.
        if self.listing.controls:
            self.listing.controls.pop()  # Show more
        start = len(self.listing.controls)
        for path in self.matches[start:start + 100]:
            row = ft.Container(ft.Row([
                ft.Icon(ft.Icons.FOLDER_ROUNDED, size=20, color=ft.Colors.PRIMARY),
                _line(path.name, expand=True),
                ft.Icon(ft.Icons.CHECK, size=18, visible=False),
            ]), height=40, padding=ft.Padding.symmetric(horizontal=10), border_radius=8)
            self.listing.controls.append(ft.GestureDetector(
                content=row, tooltip=path.name, mouse_cursor=ft.MouseCursor.CLICK,
                data=path, on_tap=self._tap, on_double_tap=lambda _, p=path: self._load(p),
            ))
        if len(self.listing.controls) < len(self.matches):
            self.listing.controls.append(ft.TextButton("Show more", on_click=self._more))

    def _select(self, path):
        self._interrupt()
        self.selected = path
        for item in self.listing.controls:
            if isinstance(item, ft.GestureDetector):
                active = item.data == path
                item.content.bgcolor = ft.Colors.SECONDARY_CONTAINER if active else None
                item.content.content.controls[-1].visible = active
        self.address.value = str(self.current or "")
        self._actions(self.current is not None)
        self._message(str(path or self.current or ""))
        self.page.update()

    async def _tap(self, event):
        if self.closed or self.panel.disabled or event.control not in self.listing.controls:
            return
        self._select(event.control.data)
        await self.keys.focus()

    async def _list_key(self, event):
        if self.closed or self.panel.disabled:
            return
        key = event.key.replace(" ", "")
        if key == "Enter" and self.selected:
            self._load(self.selected)
        elif key == "Backspace":
            self._up(None)
        elif key in ("ArrowDown", "ArrowUp") and self.matches:
            i = self.matches.index(self.selected) if self.selected else -1
            i = min(len(self.matches) - 1, max(0, i + (1 if key == "ArrowDown" else -1)))
            if i == len(self.listing.controls) - 1 and isinstance(self.listing.controls[-1], ft.TextButton):
                self._more()
            self._select(self.matches[i])
            await self.listing.scroll_to(offset=max(0, (i - 1) * 40))

    def _keyboard(self, event):
        if event.key == "Escape":
            self.cancel()

    async def _new(self, _):
        if self.closed or self.new_button.disabled:
            return
        self.panel.disabled = self.address.disabled = True
        self.tools.visible = False
        self.creation.visible = True
        self.confirm.disabled = True
        self.name.value = ""
        self._message("Created folders stay on disk after Cancel.")
        self.page.update()
        await self.name.focus()

    def _end_new(self, _):
        self.panel.disabled = self.address.disabled = False
        self.tools.visible = True
        self.creation.visible = False
        self._select(self.selected)

    def _create(self, _):
        if not self.closed and self.current and self.creation.visible and not self.creation.disabled:
            self.creation.disabled = True
            self._start(self._mkdir(self.current, self.name.value or ""), "Creating folder…")

    async def _mkdir(self, parent, name):
        try:
            path = await asyncio.to_thread(createFolder, parent, name)
        except (OSError, ValueError) as exc:
            self.creation.disabled = False
            self._error(exc)
            return
        self._load(path)

    def _confirm(self, _):
        path = self.selected or self.current
        if path and not self.confirm.disabled and not self.closed:
            self._start(self._check(path), "Checking folder…")

    async def _check(self, path):
        try:
            await asyncio.to_thread(checkFolder, path)
            error = await asyncio.to_thread(self.validate, str(path)) if self.validate else ""
        except (OSError, ValueError) as exc:
            self.new_button.disabled = self.new_label.disabled = False
            self._error(exc)
            return
        if error:
            self._message(error, error=True)
            self.new_button.disabled = self.new_label.disabled = False
            self.page.update()
            return
        self.cancel()
        self.on_select(str(path))

    def _stop(self):
        self.closed = True
        self.page.on_resize = self.previous_resize
        self.page.on_keyboard_event = self.previous_keyboard
        self.places_task.cancel()
        self._interrupt()

    def cancel(self, _=None):
        if not self.closed:
            self._stop()
            self.page.pop_dialog()

    async def _dismiss(self, _):
        if not self.closed:
            self._stop()
        await self.return_focus.focus()
