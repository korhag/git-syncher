import asyncio
import os
import subprocess
from unittest.mock import Mock

import pytest

from app.core import refresh
from app.core.commit_preview import CommitPreview, readPreview
from app.core.comparison import compareFile
from app.core.git_service import GitService
from app.models.project import FileChange, FileChangeKind, ProjectConfig, ProjectStatus
from app.ui.activity import activityRows
from app.ui.commit_dialog import CommitDialog


def git(root, *args):
    return subprocess.run(["git", *args], check=True, cwd=root, capture_output=True).stdout


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "local"
    root.mkdir()
    git(root, "init", "-b", "main")
    git(root, "config", "user.name", "Test")
    git(root, "config", "user.email", "test@example.com")
    git(root, "config", "core.autocrlf", "false")
    return root


def test_local_dates_commit_and_push(repo, monkeypatch):
    service = GitService()
    remote = repo.parent / "remote.git"
    git(repo, "init", "--bare", str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    project = ProjectConfig("id", "test", str(repo), remote_url=str(remote))
    target = repo / "file.txt"
    target.write_text("old")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-01-01T00:00:00Z")
    assert service.commit(project, "first").success
    git(repo, "push", "-u", "origin", "main")
    target.write_text("changed")
    os.utime(target, (1770000000, 1770000000))
    status, _ = asyncio.run(refresh.runCheck(service, project, False))
    assert status.local_time == status.cloud_time
    assert status.latestLocalChange() == status.formatTime(1770000000)
    assert len(activityRows(status, compact=True)) == 3
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-03-01T00:00:00Z")
    assert service.commit(project, "second").success
    local = service.getStatus(project, fetch=True)
    assert not local.dirty and local.local_time > local.cloud_time
    assert local.cloud_time == status.cloud_time
    assert len(activityRows(local, compact=False)) == 2
    git(repo, "push")
    pushed = service.getStatus(project, fetch=True)
    assert pushed.local_time == pushed.cloud_time == local.local_time
    assert not readPreview(service, str(repo)).changes


def test_preview_preserves_index_and_compares_working_copy(repo):
    service = GitService()
    for name in ("hello.txt", "old name.txt", "remove.txt", "reverted.txt"):
        (repo / name).write_text("original")
    (repo / ".gitignore").write_text("*.ignored\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "initial")
    git(repo, "mv", "old name.txt", "new name.txt")
    (repo / "remove.txt").unlink()
    (repo / "hello.txt").write_text("staged")
    (repo / "reverted.txt").write_text("staged")
    git(repo, "add", "hello.txt", "reverted.txt")
    (repo / "hello.txt").write_text("final on disk")
    (repo / "reverted.txt").write_text("original")
    (repo / "skip.ignored").write_text("skip")
    fresh = repo / "yeni dosya ş.txt"
    fresh.write_text("new contents")
    os.utime(fresh, (2000000000, 2000000000))
    index = repo / ".git" / "index"
    before = index.read_bytes()
    preview = asyncio.run(refresh.runReview(service, str(repo)))
    by_name = {c.path: c for c in preview.changes}
    assert set(by_name) == {"new name.txt", "remove.txt", "hello.txt", fresh.name}
    assert preview.changes[0].path == fresh.name
    assert preview.changes[-1].modifiedLabel == "—"
    assert by_name["new name.txt"].old_path == "old name.txt"
    assert by_name["new name.txt"].label == "Renamed"
    assert by_name["remove.txt"].label == "Deleted"
    assert by_name[fresh.name].label == "New"
    def compare(name):
        return compareFile(service, str(repo), by_name[name], preview.branch, preview.head)

    added, = compare(fresh.name).lines
    assert (added.kind, added.after) == ("Added", "new contents")
    modified, = compare("hello.txt").lines
    assert (modified.kind, modified.before, modified.after) == ("Modified", "original", "final on disk")
    removed, = compare("remove.txt").lines
    assert (removed.kind, removed.before) == ("Removed", "original")
    renamed = compare("new name.txt")
    assert "Renamed from old name.txt" in renamed.note and not renamed.lines
    assert index.read_bytes() == before


def test_first_commit_and_deleted_only(repo):
    service = GitService()
    target = repo / "sample.dat"
    target.write_bytes(b"a\x00b")
    preview = readPreview(service, str(repo))
    assert not preview.head and preview.changes[0].kind == FileChangeKind.UNTRACKED
    assert "binary" in compareFile(service, str(repo), preview.changes[0], "main", "").note.lower()
    assert not (repo / ".git" / "index").exists()
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "first")
    target.unlink()
    status = service.getStatus(ProjectConfig("id", "demo", str(repo)))
    assert status.latestLocalChange() == "—"
    assert status.cardSummary() == "1 deleted · No remote"


def test_dialog_compare_preserves_draft_and_rechecks_content(repo):
    async def scenario():
        service = GitService()
        target = repo / "file.txt"
        target.write_text("one")
        page = Mock(width=360, height=400)
        project = ProjectConfig("id", "demo", str(repo))
        on_commit = Mock()
        dialog = CommitDialog(page, service, project, on_commit)
        dialog.show()
        await dialog.task
        assert dialog.commit.content == "Commit 1 file"
        dialog.message.value = "my draft"
        dialog.toggle.value = True
        dialog.toggle.on_change(None)
        dialog.branch.value = "testing"
        original_rows = dialog.files.controls
        dialog.files.controls[-1].controls[-1].on_click(None)
        await dialog.task
        assert page.show_dialog.call_count == 2
        assert page.show_dialog.call_args.args[0].title.value == "Compare: file.txt"
        page.show_dialog.call_args.args[0].actions[0].on_click(None)
        assert dialog.files.controls is original_rows
        assert dialog.message.value == "my draft" and dialog.branch.value == "testing"
        stamp = target.stat().st_mtime_ns
        target.write_text("two")
        os.utime(target, ns=(stamp, stamp))
        dialog.commit.on_click(None)
        await dialog.task
        on_commit.assert_not_called()
        assert dialog.note.visible and "updated list" in dialog.note.value
        assert dialog.message.value == "my draft"
        assert dialog.toggle.value and dialog.branch.value == "testing"
        assert not (repo / ".git" / "index").exists()
        dialog.commit.on_click(None)
        await dialog.task
        on_commit.assert_called_once_with("my draft", "testing")
    asyncio.run(scenario())


def test_cancel_large_preview_and_retry_failure(monkeypatch):
    async def scenario():
        page = Mock(width=360, height=400)
        project = ProjectConfig("id", "demo", "folder")
        commit = Mock()
        dialog = CommitDialog(page, GitService(), project, commit)
        changes = [FileChange(f"dir/file {i}.txt", FileChangeKind.MODIFIED) for i in range(500)]
        results = iter([TimeoutError(), CommitPreview("main", "abc", changes, "digest")])

        async def load(*args, **kwargs):
            result = next(results)
            if isinstance(result, TimeoutError):
                raise result
            return result

        monkeypatch.setattr(refresh, "runReview", load)
        dialog.show()
        await dialog.task
        assert dialog.commit.disabled and "timed out" in dialog.note.value
        dialog.refresh.on_click(None)
        await dialog.task
        assert dialog.commit.content == "Commit all 500 files"
        assert dialog.files.expand and dialog.commit in dialog.dialog.actions
        dialog.dialog.actions[0].on_click(None)
        commit.assert_not_called()
        page.pop_dialog.assert_called_once()
    asyncio.run(scenario())


def test_recreated_file_and_undone_add(repo):
    git_service = GitService()
    file = repo / "file.txt"
    file.write_text("base")
    git(repo, "add", "file.txt")
    file.unlink()
    assert not readPreview(git_service, str(repo)).changes
    file.write_text("base")
    git(repo, "commit", "-m", "base")
    git(repo, "rm", "--cached", "file.txt")
    index = repo / ".git" / "index"
    before = index.read_bytes()
    assert not readPreview(git_service, str(repo)).changes
    file.write_text("recreated")
    preview = readPreview(git_service, str(repo))
    change, = preview.changes
    assert change.kind == FileChangeKind.MODIFIED
    diff, = compareFile(git_service, str(repo), change, preview.branch, preview.head).lines
    assert diff.before == "base" and diff.after == "recreated"
    assert index.read_bytes() == before


def test_unmerged_paths_and_special_names():
    from app.core.git_service import GitResult

    result = GitResult(0, "UU both.txt\0R  to -> here.txt\0 old name \0?? ş.txt\0", "")
    changes = GitService()._parseChanges(result)
    assert changes[0].kind == FileChangeKind.CONFLICT
    assert changes[1].path == "to -> here.txt"
    assert changes[1].old_path == " old name "
    assert changes[2].path == "ş.txt"
    assert FileChange.fromDict(changes[1].toDict()) == changes[1]


def test_offline_and_cancel_during_review(repo, monkeypatch):
    async def scenario():
        project = ProjectConfig("id", "demo", str(repo))
        (repo / "pending.txt").write_text("new")
        git(repo, "remote", "add", "origin", str(repo.parent / "unavailable"))
        service = GitService()
        status = service.getStatus(project, fetch=True)
        assert status.unverified and status.latestLocalChange() != "—"
        preview = await refresh.runReview(service, project.path)
        assert preview.changes == status.changes

        async def pending(*args, **kwargs):
            await asyncio.Event().wait()

        monkeypatch.setattr(refresh, "runReview", pending)
        on_commit = Mock()
        dialog = CommitDialog(Mock(), service, project, on_commit)
        dialog.show()
        await asyncio.sleep(0)
        task = dialog.task
        dialog.dialog.actions[0].on_click(None)
        with pytest.raises(asyncio.CancelledError):
            await task
        assert dialog.closed
        on_commit.assert_not_called()

    asyncio.run(scenario())
