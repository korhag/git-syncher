from unittest.mock import Mock

import flet as ft
import pytest

from app.core.git_service import PullPreview
from app.models.project import FileChange, ProjectConfig, ProjectStatus, SuggestedAction
from app.ui.project_detail import ProjectDetailView


@pytest.fixture
def detail():
    page = Mock(width=800, height=416)
    store = Mock()
    store.getProject.return_value = ProjectConfig("p", "Project " * 30, "demo")
    return ProjectDetailView(page, store, Mock(), Mock(), "p", Mock(), Mock())


def render(view, action, **kwargs):
    view.status = ProjectStatus("p", suggested_action=action, **kwargs)
    view._renderBody()


def test_toolbar_stays_outside_scrolling_status_and_commit_history(detail):
    root = detail.build()
    branch = "feature/" + "a" * 150
    render(detail, SuggestedAction.PULL, is_repo=True, branch=branch, behind=1,
           remote_url="https://example.com/demo.git",
           local_commit="1234567", cloud_commit="abcdef0", cloud_checked=1234)
    toolbar, actions, body = root.content.controls
    assert toolbar.controls[1].tooltip == detail.project.name
    assert toolbar.controls[1].overflow == ft.TextOverflow.ELLIPSIS
    assert detail.settings in toolbar.controls
    assert actions is detail.actions and isinstance(actions, ft.ResponsiveRow)
    assert [b.content for b in actions.controls] == ["Refresh", "Commit", "Pull", "Push"]
    assert all(b.col == {"xs": 6, "sm": 3} for b in actions.controls)
    assert body.expand and body.scroll == ft.ScrollMode.ADAPTIVE
    assert body.controls[0] is detail.header_status
    assert branch in detail.header_status.controls[0].value
    assert "1 new commit" in detail.header_status.controls[0].value
    commits, = (row for row in body.controls if isinstance(row, ft.ResponsiveRow))
    assert [c.col for c in commits.controls] == [{"xs": 12, "sm": 6}] * 2
    assert [c.content.controls[1].value for c in commits.controls] == [
        f"{branch} · 1234567", f"origin/{branch} · abcdef0",
    ]


@pytest.mark.parametrize("action,label,handler", [
    (SuggestedAction.PULL, "Pull", "doPull"),
    (SuggestedAction.PUSH, "Push", "doPush"),
    (SuggestedAction.COMMIT, "Commit", "doCommit"),
    (SuggestedAction.MERGE, "Merge", "_openMergeHelp"),
    (SuggestedAction.RESOLVE, "Resolve", "_openResolveHelp"),
    (SuggestedAction.NOT_A_REPO, "Init Git", "_editSettings"),
])
def test_one_recommendation_routes_to_existing_handler(detail, action, label, handler):
    callback = Mock()
    setattr(detail, handler, callback)
    detail.build()
    render(detail, action, is_repo=action != SuggestedAction.NOT_A_REPO)
    controls = detail.actions.controls + detail.header_status.controls
    primary, = (b for b in controls if isinstance(b, ft.FilledButton))
    assert primary.content == label
    assert sum(getattr(c, "content", None) == label for c in controls) == 1
    primary.on_click(None)
    callback.assert_called_once_with()

    render(detail, SuggestedAction.SYNCED, is_repo=True)
    assert not any(isinstance(c, ft.FilledButton)
                   for c in detail.actions.controls + detail.header_status.controls)


def test_failed_refresh_promotes_retry_and_keeps_cached_details(detail):
    detail.reloadAsync = Mock()
    detail.build()
    render(detail, SuggestedAction.PULL, is_repo=True, unverified=True,
           error_message="Offline", cloud_commit="abcdef0", changes=[FileChange("demo")])
    retry, = (b for b in detail.actions.controls if isinstance(b, ft.FilledButton))
    assert retry.content == "Retry"
    assert detail.header_status.controls[0].value == "Offline"
    assert any(isinstance(c, ft.ResponsiveRow) for c in detail.body.controls)
    retry.on_click(None)
    detail.reloadAsync.assert_called_once_with()


def test_clean_pull_runs_after_preview_without_confirmation(detail):
    detail.git.previewPull.return_value = PullPreview(would_lose_local=False)
    detail.busy.runOrSnack.side_effect = lambda _, work, on_done: on_done(work(), None)
    detail._runPull = Mock()
    detail.build()
    render(detail, SuggestedAction.PULL, is_repo=True, behind=2)
    detail.actions.controls[2].on_click(None)
    detail.git.previewPull.assert_called_once_with(detail.project)
    detail.page.show_dialog.assert_not_called()
    detail._runPull.assert_called_once_with()


@pytest.mark.parametrize("size", [(360, 400), (800, 416)])
def test_pull_keeps_confirmation_actions_outside_scrolling_warning(detail, size):
    detail.page.width, detail.page.height = size
    detail.git.previewPull.return_value = PullPreview(would_lose_local=True)
    detail.busy.runOrSnack.side_effect = lambda _, work, on_done: on_done(work(), None)
    detail._runPull = Mock()
    detail.build()
    render(detail, SuggestedAction.PULL, is_repo=True, behind=1)
    detail.actions.controls[2].on_click(None)
    detail.git.previewPull.assert_called_once_with(detail.project)
    dialog = detail.page.show_dialog.call_args.args[0]
    assert dialog.scrollable and not dialog.content.scroll
    assert dialog.content.height is None and dialog.content.width < size[0]
    cancel, pull = dialog.actions
    assert (cancel.content, pull.content) == ("Cancel", "Pull")
    _, checkbox, error = dialog.content.controls
    assert not error.visible
    pull.on_click(None)
    assert error.visible
    detail._runPull.assert_not_called()
    detail.page.pop_dialog.assert_not_called()
    checkbox.value = True
    pull.on_click(None)
    detail._runPull.assert_called_once_with()
    detail.page.pop_dialog.assert_called_once_with()
