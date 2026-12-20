"""One-use desktop update channel. The password never enters this protocol."""
from __future__ import annotations

import asyncio
import json
import os
import stat
import subprocess
import threading
from pathlib import Path

from app import __version__
from app.core.git_service import GitService
from app.core.instance_lock import getAppLock, releaseAppLock, transferGate
from app.core.store import VaultStore
from app.core.updater import Release, UpdateError, checkLocal, discardUnused
from app.core.vault_registry import VaultRegistry
from launcher import Build, CODE, ROOT, activate, installed

_TIMEOUT = 90
_FAILED = "The new window could not start. Your current build is still open."


def _send(stream, value):
    stream.write(json.dumps(value, separators=(",", ":")).encode("ascii") + b"\n")
    stream.flush()


def _read(stream):
    line = stream.readline(4096)
    if not line.endswith(b"\n"):
        raise UpdateError(_FAILED)
    return json.loads(line)


def transfer(build: Build, release: Release, store: VaultStore, window: dict,
             cancel: threading.Event, root: Path = ROOT) -> None:
    """Run off the UI thread. Only the new interpreter inherits the private pipes."""
    current, previous = installed(root)
    lock = getAppLock()
    gate = transferGate()
    registry = VaultRegistry(root / "data")
    entry = registry.last()
    crypto = store.crypto

    def guard():
        if (cancel.is_set() or crypto is None or store.crypto is not crypto
                or not crypto.isUnlocked() or not entry or store.vault_path != registry.pathFor(entry)):
            raise UpdateError("Update cancelled. The vault session changed.")

    guard()
    if (not lock.isHeld() or build.version != release.version or build.commit != release.commit
            or checkLocal(root) != release):
        raise UpdateError("The local build changed. Check again before updating.")
    process = subprocess.Popen(
        build.command(root, resume=True), cwd=build.code(root), close_fds=True,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        **GitService._hideConsoleKwargs(),
    )
    # Killing a stalled receiver also unblocks a pending pipe read on Windows.
    finished = threading.Event()

    def watchdog():
        for _ in range(_TIMEOUT * 10):
            if finished.wait(0.1):
                return
            if cancel.is_set():
                break
        if process.poll() is None:
            process.kill()

    monitor = threading.Thread(target=watchdog, daemon=True)
    monitor.start()
    promoted = False
    try:
        def expect(message):
            if _read(process.stdout) != message:
                raise UpdateError(_FAILED)
            guard()

        expect(["hello", build.version, build.directory])
        _send(process.stdin, [entry.id, crypto.sessionKey().decode("ascii"), window])
        expect("ready")
        if not gate.tryAcquire():
            raise UpdateError("Another launch is in progress. Try again.")
        releaseAppLock()
        _send(process.stdin, "take")
        expect("locked")
        activate(root, build, current)
        promoted = True
        _send(process.stdin, "show")
        expect("shown")
        finished.set()
        monitor.join()
        if process.poll() is not None:
            raise UpdateError(_FAILED)
    except BaseException:
        finished.set()
        if process.poll() is None:
            process.kill()
        process.wait()
        if gate.isHeld() and not lock.tryAcquire():
            raise UpdateError("Could not restore the application lock. Close this window.")
        if promoted:
            if current:
                activate(root, current, previous)
            else:
                (root / "data/builds/active.json").unlink(missing_ok=True)
        raise
    finally:
        gate.release()
        process.stdout.close()
        process.stdin.close()
    discardUnused(previous, root)


def receive(runApp, appClass) -> None:
    """Start hidden, restoring only the vault already selected in this installation."""
    from app.core.windows_activation import WindowsActivation

    if CODE == ROOT or not all(stat.S_ISFIFO(os.fstat(fd).st_mode) for fd in (0, 1)):
        raise SystemExit("Session transfer requires a running parent.")
    source = os.fdopen(os.dup(0), "rb")
    sink = os.fdopen(os.dup(1), "wb")
    # Flet and any commands launched later must not inherit the session channel.
    with open(os.devnull, "r+b") as null:
        for fd in (0, 1):
            os.dup2(null.fileno(), fd, inheritable=False)
    activation = WindowsActivation(getAppLock().lock_path)
    timeout = threading.Timer(_TIMEOUT, os._exit, args=(1,))
    timeout.daemon = True
    timeout.start()

    async def resume(page):
        try:
            if page.web:
                raise UpdateError(_FAILED)
            _send(sink, ["hello", __version__, CODE.name])
            vault_id, key, window = await asyncio.to_thread(_read, source)
            app = appClass(page, restoring=True)
            entry = app.registry.last()
            if not entry or entry.id != vault_id or not app.store.resumeSession(key.encode("ascii")):
                raise UpdateError(_FAILED)
            del key
            for name in ("width", "height", "maximized"):
                if window.get(name) is not None:
                    setattr(page.window, name, window[name])
            app.showDashboard(defer=True)
            await page.window.wait_until_ready_to_show()
            _send(sink, "ready")
            if await asyncio.to_thread(_read, source) != "take" or not getAppLock().tryAcquire():
                raise UpdateError(_FAILED)
            _send(sink, "locked")
            if await asyncio.to_thread(_read, source) != "show":
                raise UpdateError(_FAILED)
            page.window.visible = True
            page.update()
            await page.wait_until_visible()
            app.resumeDashboard(window.get("scroll", 0))
            _send(sink, "shown")
            timeout.cancel()
        except BaseException:
            # This is the uncommitted child only. Do not log the received message.
            os._exit(1)
        finally:
            source.close()
            sink.close()
        activation.start()
        activation.attach(page)

    try:
        runApp(lambda page: page.run_task(resume, page), hidden=True)
    finally:
        timeout.cancel()
        activation.close()
        releaseAppLock()
