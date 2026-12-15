import asyncio
import subprocess
from unittest.mock import Mock

import pytest

from app.core import refresh
from app.core.git_service import GitService, GitResult
from app.models.project import FileChange, ProjectConfig, ProjectStatus, SuggestedAction
from app.ui.dashboard import DashboardView


def dashboard(count=7):
    page = Mock(width=960, height=640)
    projects = [ProjectConfig(str(i), f"Repo {i}", f"path{i}") for i in range(count)]
    store = Mock(projects=projects)
    store.getProject.side_effect = lambda pid: projects[int(pid)]
    dash = DashboardView(page, store, GitService(), Mock(busy=False), Mock(), Mock())
    dash.build()
    return dash


async def wait_for_checks(dash):
    await asyncio.wait_for(asyncio.gather(*dash.pending.values(), return_exceptions=True), 3)
    await asyncio.sleep(0)


def card_names(dash):
    return [card.content.controls[0].controls[0].value for card in dash.card_grid.controls]


def test_card_order_by_work_then_activity():
    dash = dashboard(12)
    action = SuggestedAction
    dash.statuses = {
        "0": ProjectStatus("0", suggested_action=action.SYNCED, local_time=80, cloud_checked=999),
        "1": ProjectStatus("1", suggested_action=action.MERGE, local_time=10, cloud_time=20),
        "2": ProjectStatus("2", suggested_action=action.NOT_A_REPO),
        "3": ProjectStatus("3", suggested_action=action.PUSH, local_time=30),
        "4": ProjectStatus("4", suggested_action=action.MISSING_PATH),
        "5": ProjectStatus("5", suggested_action=action.COMMIT, dirty=True, local_time=2,
                           changes=[FileChange("old"), FileChange("new", modified_ns=30_000_000_001)]),
        "6": ProjectStatus("6", suggested_action=action.PULL, cloud_time=40),
        "7": ProjectStatus("7", suggested_action=action.RESOLVE),
        "8": ProjectStatus("8", suggested_action=action.SYNCED, cloud_time=90),
        "9": refresh.incomplete("9", "Offline", current=ProjectStatus("9", local_time=100)),
        "10": refresh.incomplete("10", "Offline", current=ProjectStatus(
            "10", is_repo=True, dirty=True, changes=[FileChange("deleted")], local_time=15)),
        # Repo 11 has not been checked yet.
    }
    dash.build()
    expected = [6, 5, 3, 1, 10, 7, 9, 2, 4, 11, 8, 0]
    assert card_names(dash) == [f"Repo {i}" for i in expected]
    assert [p.id for p in dash.store.projects] == [str(i) for i in range(12)]
    dash.card_grid.controls[0].on_click(None)
    dash.on_open_project.assert_called_once_with("6")
    dash.store.save.assert_not_called()


def test_manual_refresh_sorts_and_scrolls_once_after_last_result(monkeypatch):
    async def scenario():
        dash = dashboard(3)
        slow = asyncio.Event()
        actions = [SuggestedAction.SYNCED, SuggestedAction.PULL, SuggestedAction.SYNCED]

        async def check(git, project, detail):
            i = int(project.id)
            if i == 0:
                await slow.wait()
            return ProjectStatus(project.id, is_repo=True, suggested_action=actions[i],
                                 local_time=i), []

        monkeypatch.setattr(refresh, "runCheck", check)
        slow.set()
        dash.refreshAll()  # Startup.
        await wait_for_checks(dash)
        assert card_names(dash) == ["Repo 1", "Repo 2", "Repo 0"]
        dash.page.run_task.assert_not_called()

        slow.clear()
        actions[2] = SuggestedAction.COMMIT
        dash.refresh_button.on_click(None)
        await dash.pending["2"]
        await asyncio.sleep(0)
        assert dash.statuses["2"].suggested_action == SuggestedAction.COMMIT
        assert card_names(dash) == ["Repo 1", "Repo 2", "Repo 0"]
        dash.page.run_task.assert_not_called()
        slow.set()
        await wait_for_checks(dash)
        assert card_names(dash) == ["Repo 2", "Repo 1", "Repo 0"]
        dash.page.run_task.assert_called_once_with(dash.card_grid.scroll_to, offset=0)
        dash.page.run_task.reset_mock()

        actions[2] = SuggestedAction.SYNCED
        dash.check(dash.store.projects[2])
        await wait_for_checks(dash)
        assert card_names(dash) == ["Repo 1", "Repo 2", "Repo 0"]
        actions[1] = SuggestedAction.SYNCED
        dash.refresh_button.on_click(None)
        await wait_for_checks(dash)
        assert card_names(dash) == ["Repo 2", "Repo 1", "Repo 0"]
        dash.page.run_task.assert_not_called()

    asyncio.run(scenario())


def test_live_cards_cancel_retry(monkeypatch):
    async def scenario():
        dash = dashboard()
        slow = asyncio.Event()

        async def check(git, project, detail):
            if project.id == "0":
                await slow.wait()
            action = SuggestedAction.PULL if project.id == "6" else SuggestedAction.SYNCED
            return ProjectStatus(project.id, is_repo=True, suggested_action=action), []

        monkeypatch.setattr(refresh, "runCheck", check)
        dash.refreshAll()
        await asyncio.gather(*(t for pid, t in dash.pending.items() if pid != "0"))
        await asyncio.sleep(0)
        assert len(dash.statuses) == 6
        assert "Waiting for Repo 0" in dash.status_text.value
        dash.cancel()
        await wait_for_checks(dash)
        assert dash.statuses["0"].unverified
        assert card_names(dash)[:2] == ["Repo 6", "Repo 0"]
        assert dash.refresh_button.visible
        slow.set()
        dash.check(dash.store.projects[0])
        await wait_for_checks(dash)
        assert not dash.statuses["0"].unverified
        dash.store.save.assert_not_called()

    asyncio.run(scenario())


@pytest.mark.parametrize("limit", ["SCAN_SECONDS", "PROJECT_SECONDS", "CLOSE_SECONDS"])
def test_deadlines_and_close_reuse(limit, monkeypatch):
    async def scenario():
        dash = dashboard(1)
        calls = []
        async def stuck(git, project, detail):
            calls.append(project.id)
            await asyncio.Event().wait()

        monkeypatch.setattr(refresh, limit, .04)
        monkeypatch.setattr(refresh, "runCheck", stuck)
        dash.refreshAll()
        done = Mock()
        if limit == "CLOSE_SECONDS":
            dash.refreshAll(on_finished=done)
        await wait_for_checks(dash)
        assert dash.statuses["0"].unverified
        assert calls == ["0"]
        if limit == "CLOSE_SECONDS":
            done.assert_called_once()
            dash.busy.hide.assert_called_once()

    asyncio.run(scenario())


def test_worker_cloud_dates_and_failed_fetch(tmp_path, monkeypatch):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)
    remote = tmp_path / "remote.git"
    git("init", "--bare", str(remote))
    git("init", "-b", "main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.com")
    git("remote", "add", "origin", str(remote))
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-01-01T00:00:00Z")
    git("commit", "--allow-empty", "-m", "cloud")
    git("push", "origin", "main")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-01-02T00:00:00Z")
    git("commit", "--allow-empty", "-m", "local")
    (tmp_path / "demo.txt").write_text("hello")
    project = ProjectConfig("1", "Demo", str(tmp_path), remote_url=str(remote))
    service = GitService()
    status, branches = asyncio.run(refresh.runCheck(service, project, True))
    assert status.cloud_checked and status.local_time - status.cloud_time == 86400
    assert status.local_commit != status.cloud_commit
    assert status.dirty and status.ahead == 1 and branches
    assert status.commitRows()[1][1] == "origin/main"
    monkeypatch.setattr(service, "_runWithAuth", Mock(return_value=GitResult(124, "", "timeout")))
    failed = service.getStatus(project, fetch=True)
    assert failed.unverified and not failed.cloud_checked
    assert failed.suggested_action == SuggestedAction.UNKNOWN
    assert service._runWithAuth.call_count == 1
    cached = refresh.incomplete("1", failed.error_message, status, failed)
    assert cached.commitRows()[1][0] == "Cloud (cached)"
    assert cached.cloud_checked == status.cloud_checked


def test_cancel_terminates_descendant_and_removes_askpass(tmp_path, monkeypatch):
    # Child deliberately inherits the worker's pipes, like a stalled Git helper.
    import sys

    ready = tmp_path / "ready"
    survived = tmp_path / "survived"
    helper = tmp_path / "askpass"
    helper.touch()
    child = (
        "from pathlib import Path; import time; "
        f"Path({str(ready)!r}).touch(); time.sleep(1); Path({str(survived)!r}).touch()"
    )
    worker = (
        "import sys, subprocess, time; sys.stdin.buffer.read(); "
        f"subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep(4)"
    )
    spawn = asyncio.create_subprocess_exec
    monkeypatch.setattr(asyncio, "create_subprocess_exec",
                        lambda *args, **kw: spawn(sys.executable, "-c", worker, **kw))
    service = GitService()
    monkeypatch.setattr(service, "_writeAskpassScript", lambda *args: helper)

    async def scenario():
        project = ProjectConfig("1", "demo", str(tmp_path), pat="dummy")
        task = asyncio.create_task(refresh.runCheck(service, project, False))
        async with asyncio.timeout(5):
            while not ready.exists() and not task.done():
                await asyncio.sleep(.02)
        assert ready.exists()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 1)
        assert not helper.exists()
        await asyncio.sleep(1.1)
        assert not survived.exists()

    asyncio.run(scenario())


def test_detail_recovers_from_cancel():
    from app.ui.project_detail import ProjectDetailView

    async def scenario():
        dash = dashboard(1)
        detail = ProjectDetailView(dash.page, dash.store, dash.git, dash.busy, "0", Mock(), dash)
        detail.build()
        detail.reloadAsync(silent=True)
        assert detail.cancel_button.visible and detail.actions.disabled
        detail.cancel_button.on_click(None)
        await wait_for_checks(dash)
        assert detail.status.unverified and not detail.actions.disabled
        assert "cancelled" in detail.header_status.controls[0].value
        assert not detail.cancel_button.visible

    asyncio.run(scenario())


def test_failed_check_does_not_look_like_non_repo():
    failure = refresh.incomplete("x", "Check timed out")
    assert failure.plainStatusLines() == ["Check timed out"]
    assert failure.cardSummary() == "Check timed out"


def test_cloud_comparison_uses_default_only_when_diverged():
    status = ProjectStatus("x", is_repo=True, branch="feature", remote_default_branch="main",
                           remote_url="demo", remote_empty=False, diverges_from_default=True,
                           local_commit="abc", cloud_commit="def", local_time=123, cloud_time=456)
    assert status.commitRows()[1][1:] == ("origin/main", status.formatTime(456))
    status.diverges_from_default = False
    assert status.commitRows()[1][1] == "origin/feature"
    status.remote_empty = True
    status.cloud_commit = ""
    assert status.commitRows()[1][2] == "No commits"
