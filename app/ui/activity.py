"""The same working-file and commit timeline on cards and project pages."""
import flet as ft

from app.models.project import ProjectStatus


def activityRows(status: ProjectStatus, *, compact: bool) -> list[ft.Control]:
    rows = []

    def row(label: str, description: str, date: str, hint: str, color=None):
        heading = ft.Text(label, size=12, weight=ft.FontWeight.W_600, color=color)
        stamp = ft.Text(date, size=11 if compact else 12, color=color)
        if compact:
            middle = ft.Text(
                description, expand=True, size=11, max_lines=1,
                overflow=ft.TextOverflow.ELLIPSIS, tooltip=description,
            )
            content = ft.Row([heading, middle, stamp], spacing=6)
        else:
            content = ft.Column([
                ft.Row([heading, stamp], wrap=True, spacing=12, run_spacing=2),
                ft.Text(description, size=12, selectable=True, color=ft.Colors.ON_SURFACE_VARIANT),
            ], spacing=2)
        rows.append(ft.Container(content=content, tooltip=hint))

    if status.changes:
        count = len(status.changes)
        noun = "file" if count == 1 else "files"
        row("Uncommitted", f"{count} {noun}", status.latestLocalChange(),
            "Newest modification time among changed files on this computer. "
            "Deleted or unavailable files have no date.", ft.Colors.AMBER_400)
    for (side, ref, date), commit in zip(
        status.commitRows(), (status.local_commit, status.cloud_commit)
    ):
        local = side == "Local"
        label = "Local commit" if local else "Cloud commit"
        if status.unverified and commit and not local:
            label = "Cloud (cached)"
        hint = ("When the current local commit was created." if local else
                "When the commit on the cloud branch was created. The last check is separate.")
        description = ref if compact else " · ".join(filter(None, (ref, commit)))
        row(label, description, date, hint)
    return rows
