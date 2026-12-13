import asyncio
import subprocess
from unittest.mock import AsyncMock, Mock

import flet as ft
import pytest

from app.core import refresh
from app.core.comparison import MAX_WIDTH, align, compareFile, visibleRows
from app.core.git_service import GitService
from app.models.project import FileChange, ProjectStatus
from app.ui.comparison import ComparisonDialog


def test_alignment_and_multiple_spans():
    rows = align("a\nold 11 costs 22\nb\ndelete\nc\n",
                 "new\na\nold 15 costs 29\nb\nc\n")
    assert [(row.kind, row.before_no, row.after_no) for row in rows] == [
        ("Added", None, 1), ("Unchanged", 1, 2), ("Modified", 2, 3),
        ("Unchanged", 3, 4), ("Removed", 4, None), ("Unchanged", 5, 5)]
    assert rows[2].before_parts[1::2] == ["1", "2"]
    assert rows[2].after_parts[1::2] == ["5", "9"]
    assert "".join(rows[2].after_parts) == rows[2].after


def test_context():
    text = "".join(f"line {i}\n" for i in range(15))
    rows = align(text, text.replace("line 7", "changed"))
    assert list(visibleRows(rows, set())) == [(0, 4), *range(4, 11), (11, 15)]
    assert list(visibleRows(rows, {0, 11})) == list(range(15))


def git(root, *args):
    return subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
                           *args], cwd=root, capture_output=True, check=True).stdout.decode().strip()


def test_modes_and_layout(tmp_path, monkeypatch):
    git(tmp_path, "init", "-b", "main")
    file = tmp_path / "örnek.txt"
    file.write_text("shared\ncloud\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "cloud")
    cloud = git(tmp_path, "rev-parse", "--short", "HEAD")
    file.write_text("shared\nlocal\n")
    git(tmp_path, "commit", "-am", "local")
    status = ProjectStatus("demo", branch="main", cloud_commit=cloud, cloud_checked=1780000000)

    async def scenario():
        page = Mock(width=1060, height=760, on_resize=None)
        dialog = ComparisonDialog(page, GitService(), str(tmp_path), FileChange(file.name), status=status)
        await dialog.show()
        assert "No text changes" in dialog.result.note
        await dialog.load(True)
        assert dialog.result.branch == "origin/main"
        assert dialog.result.commit == cloud and dialog.result.checked == status.cloud_checked
        assert dialog.result.lines[-1].before == "cloud"
        assert dialog.result.lines[-1].after == "local"
        file.write_text("edited\nfinal\n")
        await dialog.load(False)
        assert dialog.result.lines[-1].before == "local"
        await dialog.load(True)
        assert dialog.result.lines[-1].before == "cloud"
        assert dialog.result.lines[-1].after == "final"
        assert isinstance(dialog.body.controls[-1].content, ft.Row)
        page.width, page.height = 360, 480
        dialog._resize(None)
        assert dialog.controls.controls[-1] is dialog.body
        assert isinstance(dialog.controls.controls[-2], ft.Row)
        stack = dialog.body.controls[-1].content
        assert isinstance(stack, ft.Column)
        assert stack.controls[1].content.controls[0].value == "Before 2"
        assert stack.controls[2].content.controls[0].value == "After 2"
        scroll = AsyncMock()
        monkeypatch.setattr(ft.Column, "scroll_to", scroll)
        await dialog._next(None)
        scroll.assert_awaited_with(scroll_key="line-1", duration=150)
        await dialog._prev(None)
        scroll.assert_awaited_with(scroll_key="line-0", duration=150)
        status.cloud_checked = None
        await dialog.load(True)
        assert "No verified cloud" in dialog.controls.controls[-1].value
        dialog.close(None)
        assert page.on_resize is None
    asyncio.run(scenario())


def test_limits_and_unavailable(tmp_path):
    def compare():
        return compareFile(GitService(), str(tmp_path), FileChange("new.txt"), "", None)

    with pytest.raises(ValueError, match="working folder"):
        compare()
    git(tmp_path, "init", "-b", "main")
    file = tmp_path / "new.txt"
    file.touch()
    assert "empty" in compare().note
    file.write_bytes(b"x" * (MAX_WIDTH + 1))
    result = compare()
    assert result.truncated and len(result.lines[0].after) == MAX_WIDTH
    file.write_bytes(b"x" * (1024 * 1024 + 1))
    assert "1 MB" in compare().note


def test_unrelated_preview_and_timeout(monkeypatch):
    async def scenario():
        page = Mock(width=900, height=720, on_resize=None)
        dialog = ComparisonDialog(page, GitService(), ".", FileChange("requested.txt"), head="")
        monkeypatch.setattr(refresh, "_runWorker", AsyncMock(
            return_value=b'{"result":{"changes":[{"path":"unrelated.txt"}]}}'))
        await dialog.show()
        assert dialog.controls.controls[-1].value == "Could not load this file comparison."
        assert dialog.result is None
        monkeypatch.setattr(refresh, "runReview", AsyncMock(side_effect=TimeoutError))
        await dialog.load(False)
        assert "timed out" in dialog.controls.controls[-1].value
        assert not dialog._selector()
        dialog.close(None)
    asyncio.run(scenario())


def test_cancel_comparison(monkeypatch):
    async def scenario():
        started = asyncio.Event()

        async def slow(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(refresh, "runReview", slow)
        previous = Mock()
        page = Mock(width=960, height=720, on_resize=previous)
        dialog = ComparisonDialog(page, GitService(), ".", FileChange("file"))
        task = dialog.show()
        await started.wait()
        assert dialog.dialog.actions[0].content == "Cancel"
        dialog.close(None)
        with pytest.raises(asyncio.CancelledError):
            await task
        assert page.on_resize == previous and dialog.result is None
        page.pop_dialog.assert_called_once()
    asyncio.run(scenario())
