"""Bounded status checks. Only a disposable worker runs Git and reads project files."""
from __future__ import annotations

import asyncio
import ctypes
import json
import os
import signal
import sys
from dataclasses import asdict, replace
from pathlib import Path

from app.core.commit_preview import CommitPreview, readPreview
from app.core.comparison import Comparison, compareFile
from app.core.git_service import BranchInfo, GitService
from app.models.project import (
    FileChange, FileChangeKind, ProjectConfig, ProjectStatus,
    SuggestedAction, VsGitFile, VsGitPresence,
)

PROJECT_SECONDS = 45
SCAN_SECONDS = 90
CLOSE_SECONDS = 10


def incomplete(project_id: str, reason: str, previous: ProjectStatus | None = None,
               current: ProjectStatus | None = None) -> ProjectStatus:
    status = current or ProjectStatus(project_id)
    if previous and (not current or (
        not current.cloud_checked and current.remote_url == previous.remote_url
        and previous.comparedGitBranch() == current.comparedGitBranch()
    )):
        status = replace(status, cloud_commit=previous.cloud_commit, cloud_time=previous.cloud_time,
                         cloud_checked=previous.cloud_checked, remote_url=previous.remote_url,
                         branch=status.branch or previous.branch,
                         remote_default_branch=previous.remote_default_branch,
                         diverges_from_default=previous.diverges_from_default)
    return replace(status, unverified=True, error_message=reason,
                   suggested_action=SuggestedAction.UNKNOWN)


def _worker() -> None:
    request = json.load(sys.stdin.buffer)
    project = ProjectConfig(**request["project"])
    git = GitService(request["git"])
    os.environ.update(LC_ALL="C", GCM_INTERACTIVE="never", GIT_TERMINAL_PROMPT="0",
                      GIT_OPTIONAL_LOCKS="0", SSH_ASKPASS_REQUIRE="never")
    if request["askpass"]:
        os.environ.update(GIT_ASKPASS=request["askpass"], GIT_CONFIG_COUNT="1",
                          GIT_CONFIG_KEY_0="credential.helper", GIT_CONFIG_VALUE_0="")
    else:
        os.environ["GIT_ASKPASS"] = ""
    if "review" in request:
        os.environ["GIT_NO_LAZY_FETCH"] = "1"
        options = request["review"]
        try:
            if "change" in options:
                change = FileChange.fromDict(options.pop("change"))
                result = asdict(compareFile(git, project.path, change, **options))
            else:
                result = asdict(readPreview(git, project.path, **options))
            json.dump({"result": result}, sys.stdout)
        except ValueError as exc:
            json.dump({"error": str(exc)}, sys.stdout)
        except OSError:
            json.dump({"error": "Could not read a local file. Check permissions and retry."}, sys.stdout)
        return
    if not git.isGitAvailable():
        status = incomplete(project.id, "Git unavailable")
    else:
        status = git.getStatus(project, fetch=True)
    branches = []
    if request["detail"] and status.is_repo and not status.unverified:
        branches = git.listBranches(project)
    json.dump([asdict(status), [asdict(b) for b in branches]], sys.stdout)


def _decode(data: bytes) -> tuple[ProjectStatus, list[BranchInfo]]:
    raw, branches = json.loads(data)
    raw["suggested_action"] = SuggestedAction(raw["suggested_action"])
    raw["changes"] = [FileChange.fromDict(c) for c in raw["changes"]]
    raw["vs_git_files"] = [
        VsGitFile(c["path"], VsGitPresence(c["presence"]), FileChangeKind(c["kind"]))
        for c in raw["vs_git_files"]
    ]
    return ProjectStatus(**raw), [BranchInfo(**b) for b in branches]


class _WindowsJob:
    """Assign the waiting worker before sending the request, so Git inherits the job."""
    def __init__(self, pid: int):
        from ctypes import wintypes as w
        k = self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateJobObjectW.restype = k.OpenProcess.restype = w.HANDLE
        k.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
        k.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
        k.TerminateJobObject.argtypes = [w.HANDLE, w.UINT]
        k.CloseHandle.argtypes = [w.HANDLE]
        self.job = k.CreateJobObjectW(None, None)
        if not self.job:
            raise ctypes.WinError(ctypes.get_last_error())
        process = k.OpenProcess(0x0101, False, pid)  # SET_QUOTA | TERMINATE
        try:
            if not process or not k.AssignProcessToJobObject(self.job, process):
                error = ctypes.WinError(ctypes.get_last_error())
                k.CloseHandle(self.job)
                raise error
        finally:
            if process:
                k.CloseHandle(process)

    def stop(self):
        self.kernel.TerminateJobObject(self.job, 1)
        self.kernel.CloseHandle(self.job)


async def runCheck(
    git: GitService, project: ProjectConfig, detail: bool
) -> tuple[ProjectStatus, list[BranchInfo]]:
    return _decode(await _runWorker(git, project, detail=detail))


async def runReview(git: GitService, path: str, **options) -> CommitPreview | Comparison:
    """Local scans and comparisons share the killable worker, without vault credentials."""
    async with asyncio.timeout(PROJECT_SECONDS):
        data = await _runWorker(git, ProjectConfig("", "", path), review=options)
    reply = json.loads(data)
    if "error" in reply:
        raise ValueError(reply["error"])
    result = reply["result"]
    return Comparison.fromDict(result) if "change" in options else CommitPreview.fromDict(result)


async def _runWorker(git: GitService, project: ProjectConfig, **options) -> bytes:
    # The parent owns askpass so killing a worker cannot leave its credentials on disk.
    helper = None
    proc = job = None
    try:
        if project.pat:
            helper = git._writeAskpassScript(project.username or "git", project.pat)
        request = json.dumps(dict(project=asdict(replace(project, pat="")),
                                  git=git.git_executable, askpass=str(helper or ""),
                                  **options)).encode()
        flags = git._hideConsoleKwargs() if os.name == "nt" else {"start_new_session": True}
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "app.core.refresh", cwd=Path(__file__).resolve().parents[2],
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, **flags,
        )
        if os.name == "nt":
            job = _WindowsJob(proc.pid)
        data, _ = await proc.communicate(request)
        if proc.returncode:
            raise RuntimeError("Check failed")
        return data
    finally:
        if proc:
            try:
                if job:
                    job.stop()
                elif os.name != "nt":
                    os.killpg(proc.pid, signal.SIGKILL)
                elif proc.returncode is None:
                    proc.kill()
            except ProcessLookupError:
                pass
        if helper:
            helper.unlink(missing_ok=True)
        if proc and proc.returncode is None:
            try:
                await asyncio.wait_for(proc.wait(), 0.5)
            except TimeoutError:
                pass


if __name__ == "__main__":
    _worker()
