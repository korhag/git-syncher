from __future__ import annotations

import asyncio
import sys
from typing import Callable

import flet as ft

from app.core.settings import AppSettings, INTERVAL_ERROR, MAX_REFRESH_MINUTES
from app.core.shortcuts import installShortcuts


class SettingsView:
    """Edit app-wide preferences without changing the active vault."""

    def __init__(
        self,
        page: ft.Page,
        settings: AppSettings,
        on_save: Callable[[AppSettings], None],
        on_back: Callable[[], None],
    ) -> None:
        self.page = page
        self.on_save = on_save
        self.on_back = on_back
        self.repair = ft.OutlinedButton(
            "Repair app shortcut", icon=ft.Icons.APPS, on_click=self._repair,
            visible=sys.platform.startswith("linux") or sys.platform == "win32",
        )
        self.feedback = ft.Text("", size=13, visible=False, selectable=True)
        self.interval = ft.TextField(
            label="Automatic refresh interval (minutes)",
            value=str(settings.refresh_interval_minutes),
            keyboard_type=ft.KeyboardType.NUMBER,
            error_max_lines=3,
            on_change=self._clearError,
            on_submit=self._save,
        )

    async def _repair(self, _event) -> None:
        self.repair.disabled = True
        self.feedback.visible = False
        self.page.update()
        try:
            result = await asyncio.to_thread(installShortcuts)
            self.feedback.value = result.message
            self.feedback.color = ft.Colors.PRIMARY if result.ok else ft.Colors.ERROR
        except OSError:
            self.feedback.value = "Could not repair the shortcut. Check application folder permissions."
            self.feedback.color = ft.Colors.ERROR
        finally:
            self.feedback.visible = True
            self.repair.disabled = False
            self.page.update()

    def _clearError(self, _event) -> None:
        if self.interval.error:
            self.interval.error = None
            self.page.update()

    def _save(self, _event) -> None:
        value = (self.interval.value or "").strip()
        try:
            if not value.isdecimal():
                raise ValueError(INTERVAL_ERROR)
            settings = AppSettings(refresh_interval_minutes=int(value))
        except ValueError:
            self.interval.error = INTERVAL_ERROR
            self.page.update()
            return
        try:
            self.on_save(settings)
        except OSError:
            self.interval.error = "Could not save settings. Check data folder permissions and try again."
            self.page.update()

    def build(self) -> ft.Control:
        header = ft.Row(
            [
                ft.IconButton(
                    icon=ft.Icons.ARROW_BACK,
                    tooltip="Back",
                    on_click=lambda _: self.on_back(),
                ),
                ft.Text("Settings", size=20, weight=ft.FontWeight.BOLD),
            ],
            spacing=4,
        )
        form = ft.Column(
            [
                ft.Row(
                    [
                        ft.Icon(ft.Icons.SYNC, color=ft.Colors.PRIMARY),
                        ft.Text("Repository status", size=18, weight=ft.FontWeight.W_600),
                    ],
                ),
                ft.Text(
                    "Applies to all vaults. The dashboard keeps checking even when minimized.",
                    size=13,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                ),
                self.interval,
                ft.Text(
                    f"Choose 1–{MAX_REFRESH_MINUTES} minutes. At 0, checks run only on request "
                    "and before closing.",
                    size=13,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                ),
                ft.Row(
                    [ft.FilledButton("Save", icon=ft.Icons.CHECK, on_click=self._save)],
                    alignment=ft.MainAxisAlignment.END,
                ),
                ft.Divider(visible=self.repair.visible),
                self.repair,
                self.feedback,
            ],
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            spacing=10,
            tight=True,
        )
        panel = ft.Container(
            width=560,
            padding=16,
            bgcolor=ft.Colors.SURFACE_CONTAINER,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=12,
            content=form,
        )
        return ft.Container(
            expand=True,
            padding=12,
            content=ft.Column(
                [
                    header,
                    ft.Divider(height=8),
                    ft.Column(
                        [panel],
                        expand=True,
                        scroll=ft.ScrollMode.AUTO,
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ],
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                spacing=6,
            ),
        )
