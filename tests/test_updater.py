from __future__ import annotations

import io
import os
import subprocess
import sys
import threading
import zipfile
from pathlib import Path
from unittest.mock import Mock

import pytest

import launcher
from app import __version__
from app.core import handoff, instance_lock, updater
from app.core.store import VaultStore
from app.core.vault_registry import VaultRegistry
from app.models.project import ProjectConfig
from launcher import Build, activate, installed


def commit(root, version, log_version=None):
    (root / "app/__init__.py").write_text(f'__version__ = "{version}"\n')
    (root / "CHANGELOG.md").write_text(
        f"## [{log_version or version}] - 2026-12-20\n\n### Added\n\n- New!\n\n## [0.1.0] - 2025-01-01\n"
    )
    subprocess.run(["git", "add", *updater._FILES], cwd=root, capture_output=True, check=True)
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "commit", "-qm", "local"], cwd=root, capture_output=True, check=True)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "Local app"
    subprocess.run(["git", "init", "-q", root], check=True)
    python = Build("a"*32, "", "", "").python(root)
    python.parent.mkdir(parents=True)
    python.touch()
    (root / "app").mkdir()
    (root / "assets").mkdir()
    for filename in ("app/main.py", "launcher.py", "assets/icon.png", "assets/icon.ico", "requirements.txt"):
        (root / filename).touch()
    commit(root, __version__)
    assert updater.installBaseline(root)
    return root


def test_local_only_numeric_and_no_execution(repo, monkeypatch):
    assert updater.checkLocal(repo) is None
    commit(repo, "1.100.0")
    git = Mock(wraps=updater._git)
    monkeypatch.setattr(updater, "_git", git)
    release = updater.checkLocal(repo, "1.99.0")
    assert release.version == "1.100.0"
    assert release.notes == "### Added\n\n- New!"
    assert all(call.args[1] in ("rev-parse", "show", "status") for call in git.call_args_list)
    assert not updater.checkLocal(repo, "2.0.0")
    assert installed(repo)[0].version == __version__


def test_uncommitted_changes_and_stale_approval(repo):
    commit(repo, "8.0.0")
    release = updater.checkLocal(repo)
    (repo / "app/main.py").write_text("edits")
    with pytest.raises(updater.UpdateError, match="edits"):
        updater.checkLocal(repo)
    commit(repo, "8.1.0")
    with pytest.raises(updater.UpdateError, match="changed"):
        updater.prepare(release, repo)
    commit(repo, "8.2.0", "8.1.0")
    with pytest.raises(updater.UpdateError, match="changelog"):
        updater.checkLocal(repo)


def test_new_environment_only_for_changed_dependencies(repo, monkeypatch):
    old, _ = installed(repo)
    calls = []

    def run(args, cwd, *_):
        calls.append(args)
        if "venv" in args:
            python = Build(cwd.name, cwd.name, "", "").python(repo)
            python.parent.mkdir(parents=True)
            python.touch()

    monkeypatch.setattr(updater, "_run", run)
    commit(repo, "7.0.0")
    new = updater.prepare(updater.checkLocal(repo), repo)
    assert len(calls) == 1 and "pip" not in calls[0]
    assert new.python(repo) == old.python(repo)
    assert (new.code(repo) / "app/main.py").exists()
    assert not (new.code(repo) / "data").exists()
    (repo / "requirements.txt").write_text("sample==1.2")
    commit(repo, "8.0.0")
    changed = updater.prepare(updater.checkLocal(repo), repo)
    assert "venv" in calls[1] and "pip" in calls[2]
    assert str(changed.python(repo)) == calls[2][0]
    assert changed.environment == changed.directory
    assert changed.python(repo) != old.python(repo)
    assert installed(repo) == (old, None)


def test_failed_build_cleanup_and_unsafe_archive(repo, monkeypatch):
    old, _ = installed(repo)
    commit(repo, "9.0.0")
    release = updater.checkLocal(repo)
    monkeypatch.setattr(updater, "_run", Mock(side_effect=updater.UpdateError("failed")))
    with pytest.raises(updater.UpdateError, match="failed"):
        updater.prepare(release, repo)
    assert installed(repo) == (old, None)
    assert len(list((repo / "data/builds").iterdir())) == 2
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("app/../../vault.enc", b"oops")
    monkeypatch.setattr(updater, "_git", Mock(return_value=data.getvalue()))
    with pytest.raises(updater.UpdateError, match="Unexpected"):
        updater._export(repo, release, repo / "unsafe")


def test_normal_launch_selects_working_snapshot(repo, monkeypatch):
    previous, _ = installed(repo)
    missing = Build("b"*32, "", "8.0.0", "missing")
    activate(repo, missing, previous)
    monkeypatch.setattr(launcher, "CODE", repo)
    monkeypatch.setattr(launcher, "ROOT", repo)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    launch = Mock(side_effect=SystemExit)
    if os.name == "nt":
        monkeypatch.setattr(subprocess, "Popen", launch)
    else:
        monkeypatch.setattr(os, "execv", launch)
    with pytest.raises(SystemExit):
        launcher.launch()
    args = launch.call_args.args[-1]
    assert args[-1] == "--installed" and args[3] == str(previous.code(repo) / "launcher.py")
    assert installed(repo) == (previous, None)


def test_session_authenticates_vault_and_preserves_cold_unlock(tmp_path):
    store = VaultStore(tmp_path / "test.enc")
    store.createVault("example")
    store.projects = [ProjectConfig("1", "one", "first")]
    store.save()
    resumed = VaultStore(store.vault_path)
    other = VaultStore(tmp_path / "other.enc")
    other.createVault("other")
    assert not resumed.resumeSession(other.crypto.sessionKey())
    assert resumed.crypto is None
    assert resumed.resumeSession(store.crypto.sessionKey())
    assert resumed.projects == store.projects
    resumed.save()
    resumed.lock()
    with pytest.raises(RuntimeError, match="locked"):
        resumed.crypto.sessionKey()
    assert not resumed.unlockVault("wrong")
    assert resumed.unlockVault("example")


def test_cleanup_preserves_both_environments_and_other_folders(tmp_path):
    shared = Build("a"*32, "", "1.0.0", "")
    old = Build("b"*32, shared.directory, "1.1.0", "")
    retained = Build("c"*32, shared.directory, "1.2.0", "")
    current = Build("d"*32, "d"*32, "1.3.0", "")
    for build in [shared, old, retained, current]:
        build.code(tmp_path).mkdir(parents=True)
        (build.code(tmp_path) / "launcher.py").touch()
    activate(tmp_path, current, retained)
    updater.discardUnused(old, tmp_path)
    updater.discardUnused(current, tmp_path)
    assert not old.code(tmp_path).exists()
    for build in [current, retained, shared]:
        assert build.code(tmp_path).exists()


def test_cancelled_build_never_starts_package_install(tmp_path, monkeypatch):
    cancel = threading.Event()
    cancel.set()
    popen = Mock()
    monkeypatch.setattr(subprocess, "Popen", popen)
    with pytest.raises(updater.UpdateError, match="cancelled"):
        updater._run(["pip"], tmp_path, 1, "failed", cancel)
    popen.assert_not_called()


# Run the actual receiver and vault decryption in another interpreter. Only its
# Flet viewer and Windows activation are simulated, so no real desktop is changed.
_RECEIVER = """
import asyncio, sys
from pathlib import Path
from unittest.mock import Mock, AsyncMock
sys.path.insert(0, sys.argv[1])
import launcher
launcher.CODE = Path.cwd()
launcher.ROOT = launcher.CODE.parents[2]
import app
app.__version__ = '9.0.0'
from app.core import handoff, windows_activation
from app.main import GitSyncherApp
windows_activation.WindowsActivation = Mock()
mode = sys.argv[2]
if mode == 'timeout':
    import time
    time.sleep(10)
def run(target, hidden):
    assert hidden
    async def exercise():
        page = Mock(width=800, height=416, web=False)
        page.pop_dialog.return_value = None
        page.window.wait_until_ready_to_show = AsyncMock()
        page.wait_until_visible = AsyncMock(side_effect=RuntimeError if mode == 'fail' else None)
        page.run_task.side_effect = lambda fn, *a, **kw: asyncio.create_task(fn(*a, **kw))
        await target(page)
        assert page.window.width == 800
        assert page.window.visible
        (launcher.ROOT / 'shown').touch()
        await asyncio.sleep(.2)
    asyncio.run(exercise())
handoff.receive(run, GitSyncherApp)
"""


@pytest.mark.parametrize("mode", ["success", "fail", "timeout", "cancel"])
def test_process_handoff(repo, monkeypatch, mode):
    old, _ = installed(repo)
    commit(repo, "9.0.0")
    release = updater.checkLocal(repo)
    monkeypatch.setattr(updater, "_run", Mock())
    build = updater.prepare(release, repo)
    lock = instance_lock.InstanceLock(repo / "data/git-syncher.lock")
    monkeypatch.setattr(instance_lock, "_APP_LOCK", lock)
    registry = VaultRegistry(repo / "data")
    entry = registry.add("Example")
    store = VaultStore(registry.pathFor(entry))
    store.createVault("temporary password")
    args = [sys.executable, "-I", "-B", "-c", _RECEIVER, str(launcher.ROOT), mode]
    monkeypatch.setattr(Build, "command", lambda *a, **kw: args)
    cancel = threading.Event()
    if mode == "cancel":
        cancel.set()
    if mode == "timeout":
        monkeypatch.setattr(handoff, "_TIMEOUT", 1)
    assert instance_lock.acquireAppLock()
    try:
        def apply():
            handoff.transfer(build, release, store, {"width": 800}, cancel, repo)
        if mode == "success":
            apply()
            assert not lock.isHeld()
            assert installed(repo) == (build, old)
        else:
            with pytest.raises(updater.UpdateError):
                apply()
            assert lock.isHeld()
            assert installed(repo) == (old, None)
            assert store.crypto.isUnlocked()
        state = (repo / "data/builds/active.json").read_text()
        for secret in (store.crypto.sessionKey().decode(), "temporary password"):
            assert secret not in state and secret not in str(args) and secret not in str(os.environ)
    finally:
        lock.release()
