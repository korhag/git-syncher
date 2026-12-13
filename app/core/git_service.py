from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from app.core.actions import ActionChoice, ActionId, ActionMapper, ActionOutcome
from app.core.changelog import CHANGELOG_FILENAMES, ChangelogParser
from app.models.project import (
    FileChange,
    FileChangeKind,
    ProjectConfig,
    ProjectStatus,
    SuggestedAction,
    VsGitFile,
    VsGitPresence,
)

# Hide git.cmd / console windows on Windows (refresh otherwise flashes cmd).
_CREATE_NO_WINDOW = 0x08000000


# ------------------------------------------------------------
# Class: GitResult


# ------------------------------------------------------------
# Class: GitResult
# Purpose: Raw result of a single git subprocess invocation.
# ------------------------------------------------------------
@dataclass
class GitResult:
    returncode: int
    stdout: str
    stderr: str

    # --------------------------------------------------------
    # Method: ok
    # Purpose: Whether the command exited successfully.
    # --------------------------------------------------------
    @property
    def ok(self) -> bool:
        return self.returncode == 0


# ------------------------------------------------------------
# Class: PullPreview
# Purpose: What Pull would do, before it deletes anything.
#          outcome is set when Pull cannot run (fetch failed, or
#          Git has no branches). would_lose_local is true when
#          local commits or files would be deleted.
# ------------------------------------------------------------
@dataclass
class PullPreview:
    outcome: Optional[ActionOutcome] = None
    remote_ref: str = ""
    would_lose_local: bool = False


# ------------------------------------------------------------
# Class: BranchInfo
# Purpose: One card in the project Branches list.
#          on_git is false only for the branch checked out on
#          this computer when Git does not have that name yet.
#          ahead_of_default is commits on this branch that main
#          (Git's default) does not have.
#          git_newer / local_unsent are filled only for the branch
#          checked out on this computer, and only when Git has it.
# ------------------------------------------------------------
@dataclass
class BranchInfo:
    name: str
    on_git: bool = True
    is_current: bool = False
    is_default: bool = False
    updated: str = ""
    ahead_of_default: int = 0
    git_newer: int = 0
    local_unsent: int = 0


# ------------------------------------------------------------
# Class: GitService
# Purpose: Cross-platform Git CLI wrapper with status, commit,
#          pull, push, discard, and credential injection.
# ------------------------------------------------------------
class GitService:
    # --------------------------------------------------------
    # Method: __init__
    # Purpose: Optionally override the git executable path.
    # --------------------------------------------------------
    def __init__(self, git_executable: Optional[str] = None) -> None:
        self.git_executable = git_executable or self.resolveGitExecutable()

    # --------------------------------------------------------
    # Method: resolveGitExecutable
    # Purpose: Prefer git.exe over git.cmd so Windows does not flash a console.
    # --------------------------------------------------------
    @staticmethod
    def resolveGitExecutable() -> str:
        found = shutil.which("git")
        if not found:
            return "git"
        path = Path(found)
        if path.suffix.lower() == ".cmd":
            exe = path.with_suffix(".exe")
            if exe.is_file():
                return str(exe)
        return found

    # --------------------------------------------------------
    # Method: _hideConsoleKwargs
    # Purpose: Windows flags so git subprocesses create no visible console.
    # --------------------------------------------------------
    @staticmethod
    def _hideConsoleKwargs() -> dict:
        if os.name != "nt":
            return {}
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0
        return {
            "creationflags": _CREATE_NO_WINDOW,
            "startupinfo": startupinfo,
        }

    # --------------------------------------------------------
    # Method: isGitAvailable
    # Purpose: Check that the system git binary works.
    # --------------------------------------------------------
    def isGitAvailable(self) -> bool:
        try:
            version = subprocess.run(
                [self.git_executable, "--version"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
                **self._hideConsoleKwargs(),
            )
            return version.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    # --------------------------------------------------------
    # Method: gitVersion
    # Purpose: Return `git --version` output or empty string.
    # --------------------------------------------------------
    def gitVersion(self) -> str:
        try:
            version = subprocess.run(
                [self.git_executable, "--version"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
                **self._hideConsoleKwargs(),
            )
            return version.stdout.strip() if version.returncode == 0 else ""
        except (OSError, subprocess.SubprocessError):
            return ""

    # --------------------------------------------------------
    # Method: isRepo
    # Purpose: True if path is inside a Git working tree.
    # --------------------------------------------------------
    def isRepo(self, path: str | Path) -> bool:
        root = Path(path)
        if not root.is_dir():
            return False
        result = self._run(["rev-parse", "--is-inside-work-tree"], cwd=root)
        return result.ok and result.stdout.strip() == "true"

    # --------------------------------------------------------
    # Method: initRepo
    # Purpose: Initialize a new Git repository at path.
    # --------------------------------------------------------
    def initRepo(self, path: str | Path, branch: str = "") -> ActionOutcome:
        root = Path(path)
        root.mkdir(parents=True, exist_ok=True)
        name = (branch or "").strip()
        args = ["init", "-b", name] if name else ["init"]
        result = self._run(args, cwd=root)
        if not result.ok and name:
            fallback = self._run(["init"], cwd=root)
            if fallback.ok:
                self._run(["checkout", "-B", name], cwd=root)
                return ActionMapper.success("Repository initialized", name)
            result = fallback
        if result.ok:
            return ActionMapper.success(
                "Repository initialized",
                name or result.stdout.strip(),
            )
        return ActionMapper.mapError("init", result.stderr, result.stdout, result.returncode)

    # --------------------------------------------------------
    # Method: setRemote
    # Purpose: Add or update the `origin` remote URL.
    # --------------------------------------------------------
    def setRemote(self, path: str | Path, remote_url: str) -> ActionOutcome:
        root = Path(path)
        existing = self._run(["remote", "get-url", "origin"], cwd=root)
        if existing.ok:
            result = self._run(["remote", "set-url", "origin", remote_url], cwd=root)
        else:
            result = self._run(["remote", "add", "origin", remote_url], cwd=root)
        if result.ok:
            return ActionMapper.success("Remote saved", remote_url)
        return ActionMapper.mapError("remote", result.stderr, result.stdout, result.returncode)

    # --------------------------------------------------------
    # Method: applyLocalIdentity
    # Purpose: Set local (repo-only) user.name / user.email.
    # --------------------------------------------------------
    def applyLocalIdentity(self, path: str | Path, username: str, email: str) -> None:
        root = Path(path)
        if username:
            self._run(["config", "--local", "user.name", username], cwd=root)
        if email:
            self._run(["config", "--local", "user.email", email], cwd=root)

    # --------------------------------------------------------
    # Method: detectRemoteUrl
    # Purpose: Read origin URL if present.
    # --------------------------------------------------------
    def detectRemoteUrl(self, path: str | Path) -> str:
        result = self._run(["remote", "get-url", "origin"], cwd=Path(path))
        return result.stdout.strip() if result.ok else ""

    # --------------------------------------------------------
    # Method: detectBranch
    # Purpose: Current branch name, or empty if detached.
    # --------------------------------------------------------
    def detectBranch(self, path: str | Path) -> str:
        result = self._run(["branch", "--show-current"], cwd=Path(path))
        return result.stdout.strip() if result.ok else ""

    # --------------------------------------------------------
    # Method: detectInitDefaultBranch
    # Purpose: Git’s init.defaultBranch (usually main), else main.
    # --------------------------------------------------------
    def detectInitDefaultBranch(self, path: str | Path | None = None) -> str:
        cwd = Path(path) if path else None
        result = self._run(["config", "--get", "init.defaultBranch"], cwd=cwd)
        name = result.stdout.strip() if result.ok else ""
        return name or "main"

    # --------------------------------------------------------
    # Method: listLocalBranches
    # Purpose: Real local branch refs (empty on an unborn HEAD).
    # --------------------------------------------------------
    def listLocalBranches(self, path: str | Path) -> list[str]:
        root = Path(path)
        if not root.is_dir():
            return []
        result = self._run(
            ["for-each-ref", "--format=%(refname:short)", "refs/heads"],
            cwd=root,
        )
        if not result.ok:
            return []
        names: list[str] = []
        for line in result.stdout.splitlines():
            name = line.strip()
            if name and name not in names:
                names.append(name)
        return names

    # --------------------------------------------------------
    # Method: relativeUpdated
    # Purpose: "Updated 2 hours ago" style label from a unix time.
    # Input: unix_ts (int); now (int) — override for tests
    # Output: str — empty when the timestamp is missing
    # --------------------------------------------------------
    @staticmethod
    def relativeUpdated(unix_ts: int, now: Optional[int] = None) -> str:
        if unix_ts <= 0:
            return ""
        current = int(time.time()) if now is None else now
        delta = max(0, current - unix_ts)
        minutes = delta // 60
        hours = delta // 3600
        days = delta // 86400
        if minutes < 1:
            return "Updated just now"
        if minutes < 60:
            unit = "minute" if minutes == 1 else "minutes"
            return f"Updated {minutes} {unit} ago"
        if hours < 24:
            unit = "hour" if hours == 1 else "hours"
            return f"Updated {hours} {unit} ago"
        if days < 2:
            return "Updated yesterday"
        if days < 14:
            return f"Updated {days} days ago"
        weeks = days // 7
        if weeks < 8:
            unit = "week" if weeks == 1 else "weeks"
            return f"Updated {weeks} {unit} ago"
        months = days // 30
        if months < 12:
            unit = "month" if months == 1 else "months"
            return f"Updated {max(1, months)} {unit} ago"
        years = max(1, days // 365)
        unit = "year" if years == 1 else "years"
        return f"Updated {years} {unit} ago"

    # --------------------------------------------------------
    # Method: listBranches
    # Purpose: Branches to show on the project page. Git branches
    #          plus the current branch when it exists only here.
    #          Read-only; call after a fetch so origin/* is fresh.
    # Output: list[BranchInfo] — default first, then this computer's
    #         branch, then the rest newest first
    # --------------------------------------------------------
    def listBranches(self, project: ProjectConfig) -> list[BranchInfo]:
        root = Path(project.path)
        if not root.is_dir() or not self.isRepo(root):
            return []

        current = self.detectBranch(root)
        default = self.detectRemoteDefaultBranch(root)
        listed = self._run(
            [
                "for-each-ref",
                "--format=%(refname)%09%(committerdate:unix)",
                "refs/remotes/origin",
                "refs/heads",
            ],
            cwd=root,
        )
        if not listed.ok:
            return []

        remote_ts: dict[str, int] = {}
        local_ts: dict[str, int] = {}
        for line in listed.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            refname = parts[0].strip()
            try:
                stamp = int(parts[1].strip() or "0")
            except ValueError:
                stamp = 0
            if refname == "refs/remotes/origin/HEAD" or refname == "refs/remotes/origin":
                continue
            if refname.startswith("refs/remotes/origin/"):
                name = refname[len("refs/remotes/origin/") :]
                if name:
                    remote_ts[name] = stamp
            elif refname.startswith("refs/heads/"):
                name = refname[len("refs/heads/") :]
                if name:
                    local_ts[name] = stamp

        names = list(remote_ts.keys())
        if current and current not in remote_ts and current in local_ts:
            names.append(current)

        infos: list[BranchInfo] = []
        for name in names:
            on_git = name in remote_ts
            is_current = bool(current) and name == current
            ahead = 0
            if default and name != default:
                if on_git:
                    ahead = self._revListCount(root, f"origin/{default}..origin/{name}")
                else:
                    ahead = self._revListCount(root, f"origin/{default}..{name}")
            git_newer = 0
            local_unsent = 0
            if is_current and on_git:
                git_newer = self._revListCount(root, f"refs/heads/{name}..origin/{name}")
                local_unsent = self._revListCount(root, f"origin/{name}..refs/heads/{name}")
            stamp = remote_ts.get(name, local_ts.get(name, 0))
            infos.append(
                BranchInfo(
                    name=name,
                    on_git=on_git,
                    is_current=is_current,
                    is_default=bool(default) and name == default,
                    updated=self.relativeUpdated(stamp),
                    ahead_of_default=ahead,
                    git_newer=git_newer,
                    local_unsent=local_unsent,
                )
            )

        def sort_key(info: BranchInfo) -> tuple[int, int, str]:
            if info.is_default:
                rank = 0
            elif info.is_current:
                rank = 1
            else:
                rank = 2
            stamp = remote_ts.get(info.name, local_ts.get(info.name, 0))
            return (rank, -stamp, info.name)

        infos.sort(key=sort_key)
        return infos

    # --------------------------------------------------------
    # Method: _revListCount
    # Purpose: git rev-list --count for a range, or 0 when it fails.
    # --------------------------------------------------------
    def _revListCount(self, root: Path, revision_range: str) -> int:
        result = self._run(["rev-list", "--count", revision_range], cwd=root)
        if not result.ok:
            return 0
        try:
            return int(result.stdout.strip() or "0")
        except ValueError:
            return 0

    # --------------------------------------------------------
    # Method: suggestBranchNames
    # Purpose: Branch names to offer for a first push / new project.
    # Output: Real local refs when they exist; otherwise only main.
    # --------------------------------------------------------
    def suggestBranchNames(self, path: str | Path = "") -> list[str]:
        if path and self.isRepo(path):
            local_refs = self.listLocalBranches(path)
            if local_refs:
                ordered: list[str] = []
                current = self.detectBranch(path)
                if current and current in local_refs:
                    ordered.append(current)
                for name in local_refs:
                    if name not in ordered:
                        ordered.append(name)
                return ordered
        return ["main"]

    # --------------------------------------------------------
    # Method: resolveBranchForSave
    # Purpose: Branch to store when the user left Default branch blank.
    # --------------------------------------------------------
    def resolveBranchForSave(self, path: str | Path, preferred: str = "") -> str:
        preferred = (preferred or "").strip()
        if preferred:
            return preferred
        suggestions = self.suggestBranchNames(path)
        return suggestions[0] if suggestions else "main"

    # --------------------------------------------------------
    # Method: detectLocalUser
    # Purpose: Read local or global user.name / user.email.
    # --------------------------------------------------------
    def detectLocalUser(self, path: str | Path) -> tuple[str, str]:
        root = Path(path)
        name = self._run(["config", "--get", "user.name"], cwd=root)
        email = self._run(["config", "--get", "user.email"], cwd=root)
        return (
            name.stdout.strip() if name.ok else "",
            email.stdout.strip() if email.ok else "",
        )

    # --------------------------------------------------------
    # Method: displayNameFromRemoteUrl
    # Purpose: Repo name from a remote URL (MyCad.git → MyCad).
    # --------------------------------------------------------
    @staticmethod
    def displayNameFromRemoteUrl(url: str) -> str:
        cleaned = (url or "").strip().rstrip("/")
        if cleaned.lower().endswith(".git"):
            cleaned = cleaned[:-4]
        cleaned = cleaned.replace("\\", "/")
        if ":" in cleaned and "://" not in cleaned:
            cleaned = cleaned.rsplit(":", 1)[-1]
        name = cleaned.rsplit("/", 1)[-1].strip()
        return name

    # --------------------------------------------------------
    # Method: isEmptyDirectory
    # Purpose: True when path exists and contains no files or folders.
    # --------------------------------------------------------
    @staticmethod
    def isEmptyDirectory(path: str | Path) -> bool:
        root = Path(path)
        if not root.is_dir():
            return False
        try:
            next(root.iterdir())
        except StopIteration:
            return True
        return False

    # --------------------------------------------------------
    # Method: cloneRepo
    # Purpose: Clone a remote into an empty local folder.
    # --------------------------------------------------------
    def cloneRepo(
        self,
        project: ProjectConfig,
        dest: str | Path,
        branch: str = "",
    ) -> ActionOutcome:
        dest_path = Path(dest)
        remote_url = (project.remote_url or "").strip()
        if not remote_url:
            return ActionOutcome(
                title="No remote URL",
                message="Enter a remote URL first.",
            )
        dest_path.mkdir(parents=True, exist_ok=True)
        if self.isRepo(dest_path):
            return ActionOutcome(
                title="Already a Git repository",
                message=(
                    "This folder is already a Git repo. "
                    "Use the This computer tab instead."
                ),
            )
        if not self.isEmptyDirectory(dest_path):
            return ActionOutcome(
                title="Folder is not empty",
                message="Choose an empty folder to clone into.",
            )

        args = ["clone"]
        name = (branch or "").strip()
        if name:
            args.extend(["-b", name])
        args.extend([remote_url, str(dest_path)])
        result = self._runWithAuth(
            args,
            cwd=dest_path.parent,
            project=project,
            timeout=180,
        )
        if not result.ok:
            return ActionMapper.mapError(
                "clone",
                result.stderr,
                result.stdout,
                result.returncode,
                requested_branch=name,
            )

        self.applyLocalIdentity(dest_path, project.username, project.email)
        checked_out = self.detectBranch(dest_path) or name
        return ActionMapper.success(
            "Cloned from Git",
            checked_out or remote_url,
        )

    # --------------------------------------------------------
    # Method: listRemoteBranches
    # Purpose: Read-only list of branch names on the Git remote.
    # Output: (branches, default_branch, error_message)
    # --------------------------------------------------------
    def listRemoteBranches(
        self,
        project: ProjectConfig,
    ) -> tuple[list[str], str, str]:
        root = Path(project.path) if (project.path or "").strip() else None
        remote_url = (project.remote_url or "").strip()
        if not remote_url:
            return [], "", "Enter a remote URL first."

        temp_cwd: Optional[Path] = None
        if root is None or not root.is_dir():
            temp_cwd = Path(tempfile.mkdtemp(prefix="gs_lsremote_"))
            root = temp_cwd

        try:
            heads = self._runWithAuth(
                ["ls-remote", "--heads", remote_url],
                cwd=root,
                project=project,
                timeout=60,
            )
            if not heads.ok:
                message = (heads.stderr or heads.stdout or "Could not list remote branches").strip()
                return [], "", message

            branches = self.parseLsRemoteHeads(heads.stdout)
            default_branch = self._detectDefaultFromLsRemote(root, project, remote_url)
            if default_branch and default_branch not in branches:
                default_branch = ""
            if not default_branch and branches:
                for name in ("main", "master"):
                    if name in branches:
                        default_branch = name
                        break
            return branches, default_branch, ""
        finally:
            if temp_cwd is not None:
                shutil.rmtree(temp_cwd, ignore_errors=True)

    # --------------------------------------------------------
    # Method: parseLsRemoteHeads
    # Purpose: Extract branch names from `git ls-remote --heads` stdout.
    # --------------------------------------------------------
    @staticmethod
    def parseLsRemoteHeads(stdout: str) -> list[str]:
        branches: list[str] = []
        seen: set[str] = set()
        prefix = "refs/heads/"
        for line in (stdout or "").splitlines():
            line = line.strip()
            if not line:
                continue
            # Format: <sha>\trefs/heads/<name>  (or spaces)
            parts = line.split()
            if len(parts) < 2:
                continue
            ref = parts[-1]
            if not ref.startswith(prefix):
                continue
            name = ref[len(prefix) :]
            if not name or name in seen:
                continue
            seen.add(name)
            branches.append(name)
        return branches

    # --------------------------------------------------------
    # Method: _detectDefaultFromLsRemote
    # Purpose: Resolve remote default branch via ls-remote --symref HEAD.
    # --------------------------------------------------------
    def _detectDefaultFromLsRemote(
        self,
        root: Path,
        project: ProjectConfig,
        target: str,
    ) -> str:
        result = self._runWithAuth(
            ["ls-remote", "--symref", target, "HEAD"],
            cwd=root,
            project=project,
            timeout=60,
        )
        if not result.ok:
            return ""
        for line in result.stdout.splitlines():
            # ref: refs/heads/main\tHEAD
            stripped = line.strip()
            if not stripped.lower().startswith("ref:"):
                continue
            # ref: refs/heads/main HEAD
            rest = stripped[4:].strip()
            ref = rest.split()[0] if rest else ""
            prefix = "refs/heads/"
            if ref.startswith(prefix):
                return ref[len(prefix) :]
        return ""

    # --------------------------------------------------------
    # Method: getStatus
    # Purpose: Build a full ProjectStatus for one project.
    # --------------------------------------------------------
    def getStatus(self, project: ProjectConfig, fetch: bool = False) -> ProjectStatus:
        status = ProjectStatus(project_id=project.id)
        root = Path(project.path)
        if not root.is_dir():
            status.path_exists = False
            status.suggested_action = SuggestedAction.MISSING_PATH
            status.error_message = "Folder does not exist"
            return status

        status.path_exists = True
        probe = self._run(["rev-parse", "--is-inside-work-tree"], cwd=root)
        if not probe.ok and "not a git repository" not in probe.stderr.lower():
            status.unverified = True
            status.error_message = "Could not check local repository"
            return status
        if not probe.ok or probe.stdout.strip() != "true":
            status.is_repo = False
            status.suggested_action = SuggestedAction.NOT_A_REPO
            return status

        status.is_repo = True
        current = self.detectBranch(root)
        status.detached = not current
        status.branch = current or project.default_branch
        status.remote_url = self.detectRemoteUrl(root) or project.remote_url
        # Do not overwrite project.default_branch from the checkout — that setting
        # is chosen in Edit project and drives checkoutSavedBranch on Save.

        if fetch and (project.remote_url or status.remote_url):
            fetch_result = self._runWithAuth(
                ["fetch", "--prune", "origin"],
                cwd=root,
                project=project,
                timeout=60,
            )
            if fetch_result.ok:
                status.remote_empty = not self._hasAnyOriginRefs(root)
                status.cloud_checked = time.time()
            elif (fetch_result.returncode != 124 and project.remote_url
                  and project.remote_url != status.remote_url
                  and self._confirmedEmpty(project, root)):
                status.remote_empty = True
                status.cloud_checked = time.time()
            else:
                status.unverified = True
                reason = ActionMapper.mapError("fetch", fetch_result.stderr).title
                status.error_message = (
                    "Cloud check timed out" if fetch_result.returncode == 124
                    else reason if reason in ("Authentication failed", "Network problem")
                    else "Could not check cloud"
                )
        else:
            status.remote_empty = not self._hasAnyOriginRefs(root)

        result = self._workingStatus(root)
        if not result.ok:
            status.unverified = True
            status.error_message = "Could not check local files"
        status.changes = self._parseChanges(result, self.worktreeRoot(root)) if result.stdout else []
        status.dirty = len(status.changes) > 0
        status.local_commit, status.local_time = self._commitTip(root, "HEAD")
        status.has_local_commits = bool(status.local_commit) or self._hasLocalCommits(root)
        if status.has_local_commits and not status.local_commit:
            status.unverified = True
            status.error_message = "Could not read local commit"
        ahead, behind, upstream_ok = self._aheadBehind(root, status.branch)
        status.ahead = ahead
        status.behind = behind
        status.upstream_missing = bool(status.branch) and not upstream_ok

        status.remote_default_branch = self.detectRemoteDefaultBranch(root)
        if (
            status.branch
            and status.remote_default_branch
            and status.branch != status.remote_default_branch
        ):
            status.diverges_from_default = self._refsDiffer(
                root,
                "HEAD",
                f"origin/{status.remote_default_branch}",
            )

        status.last_tag = self._latestTag(root)
        status.changelog_version = ChangelogParser.readVersion(root)
        compared = status.comparedGitBranch()
        if compared and not status.remote_empty and not status.unverified:
            status.cloud_commit, status.cloud_time = self._commitTip(
                root, f"refs/remotes/origin/{compared}"
            )
            if not status.cloud_commit and (upstream_ok or status.diverges_from_default):
                status.unverified = True
                status.error_message = "Could not read cloud commit"
            status.git_changelog_version = self.readRemoteChangelogVersion(root, compared)
            status.vs_git_files = self.listVsGitFiles(
                root,
                compared,
                status.changes,
            )
        if not status.unverified:
            status.suggested_action = self._suggestAction(status)
        return status

    # --------------------------------------------------------
    # Method: readRemoteChangelogVersion
    # Purpose: Parse Changelog version from origin/<branch> (Git's tip).
    # --------------------------------------------------------
    def readRemoteChangelogVersion(
        self,
        path: str | Path,
        branch: str,
    ) -> Optional[str]:
        root = Path(path)
        if not branch:
            return None
        for name in CHANGELOG_FILENAMES:
            spec = f"origin/{branch}:{name}"
            result = self._run(["show", spec], cwd=root, timeout=30)
            if not result.ok:
                continue
            version = ChangelogParser.parseVersionFromText(result.stdout)
            if version:
                return version
        return None

    def _commitTip(self, root: Path, ref: str) -> tuple[str, int | None]:
        result = self._run(["show", "-s", "--no-show-signature", "--format=%h %ct", ref, "--"], cwd=root)
        if result.ok:
            fields = result.stdout.split()
            if len(fields) >= 2 and fields[1].isdigit():
                return fields[0], int(fields[1])
        return "", None

    # --------------------------------------------------------
    # Method: listChanges
    # Purpose: Parse porcelain status into FileChange list.
    # --------------------------------------------------------
    def listChanges(self, path: str | Path) -> list[FileChange]:
        root = Path(path)
        return self._parseChanges(self._workingStatus(root))

    def worktreeRoot(self, root: Path) -> Path:
        # Git porcelain always reports paths relative to the repository root.
        result = self._run(["rev-parse", "--show-toplevel"], cwd=root)
        if not result.ok or not result.stdout:
            raise ValueError("Could not find the Git working folder.")
        return Path(result.stdout.rstrip("\n"))

    def _workingStatus(self, root: Path) -> GitResult:
        return self._run(
            ["--no-optional-locks", "status", "--porcelain=v1", "-z", "--untracked-files=all"],
            cwd=root,
        )

    def _parseChanges(self, result: GitResult, root: Path | None = None) -> list[FileChange]:
        """Porcelain -z gives unquoted paths, with the destination first for renames."""
        if not result.ok:
            return []
        changes: list[FileChange] = []
        records = iter(result.stdout.split("\0"))
        for record in records:
            if not record:
                continue
            xy, path = record[:2], record[3:]
            old = next(records, "") if "R" in xy or "C" in xy else ""
            change = FileChange(path, self._classifyPorcelain(xy), xy[0] not in (" ", "?"),
                                old_path=old)
            if root is not None and change.kind != FileChangeKind.DELETED:
                try:
                    change.modified_ns = (root / path).lstat().st_mtime_ns
                except OSError:
                    pass  # The path may have vanished since Git listed it.
            changes.append(change)
        return changes

    # --------------------------------------------------------
    # Method: listVsGitFiles
    # Purpose: Classify paths vs origin/<branch>: only local, only Git,
    #          or both with different content. Untracked files are local-only.
    # --------------------------------------------------------
    def listVsGitFiles(
        self,
        path: str | Path,
        remote_branch: str,
        changes: Optional[list[FileChange]] = None,
    ) -> list[VsGitFile]:
        root = Path(path)
        if not remote_branch:
            return []
        remote_ref = f"origin/{remote_branch}"
        check = self._run(["rev-parse", "--verify", remote_ref], cwd=root)
        if not check.ok:
            return []
        result = self._run(
            ["diff", "--name-status", "-z", "--no-renames", remote_ref, "--"],
            cwd=root,
        )
        # git diff returns 1 when files differ; 0/1 are both usable output.
        if result.returncode not in (0, 1):
            return []

        working = {item.path: item.kind for item in (changes or [])}
        seen: set[str] = set()
        files: list[VsGitFile] = []
        for letter, file_path in self.parseNameStatusLines(result.stdout):
            presence = self.presenceFromNameStatus(letter)
            if not presence or not file_path or file_path in seen:
                continue
            seen.add(file_path)
            kind = working.get(file_path, FileChangeKind.UNKNOWN)
            files.append(VsGitFile(path=file_path, presence=presence, kind=kind))

        for change in changes or []:
            if change.kind != FileChangeKind.UNTRACKED:
                continue
            if change.path in seen:
                continue
            seen.add(change.path)
            files.append(
                VsGitFile(
                    path=change.path,
                    presence=VsGitPresence.ONLY_LOCAL,
                    kind=FileChangeKind.UNTRACKED,
                )
            )
        return files

    # --------------------------------------------------------
    # Method: parseNameStatusLines
    # Purpose: Parse `git diff --name-status` output into (letter, path).
    # --------------------------------------------------------
    @staticmethod
    def parseNameStatusLines(text: str) -> list[tuple[str, str]]:
        if "\0" in text:
            fields = iter(text.rstrip("\0").split("\0"))
            return list(zip(fields, fields))
        rows: list[tuple[str, str]] = []
        for raw in text.splitlines():
            line = raw.strip()
            if not line:
                continue
            if "\t" in line:
                status, file_path = line.split("\t", 1)
            else:
                parts = line.split(None, 1)
                if len(parts) != 2:
                    continue
                status, file_path = parts
            letter = status[0] if status else ""
            file_path = file_path.strip()
            if letter and file_path:
                rows.append((letter, file_path))
        return rows

    # --------------------------------------------------------
    # Method: presenceFromNameStatus
    # Purpose: Map a name-status letter to local / Git / both.
    # --------------------------------------------------------
    @staticmethod
    def presenceFromNameStatus(letter: str) -> Optional[VsGitPresence]:
        if not letter:
            return None
        code = letter.upper()
        if code == "A":
            return VsGitPresence.ONLY_LOCAL
        if code == "D":
            return VsGitPresence.ONLY_GIT
        if code in ("M", "T", "U", "C", "X", "B"):
            return VsGitPresence.BOTH_DIFFER
        return VsGitPresence.BOTH_DIFFER

    # --------------------------------------------------------
    # Method: stageAll
    # Purpose: Stage all changes including untracked.
    # --------------------------------------------------------
    def stageAll(self, path: str | Path) -> ActionOutcome:
        result = self._run(["add", "-A"], cwd=Path(path))
        if result.ok:
            return ActionMapper.success("Changes staged")
        return ActionMapper.mapError("add", result.stderr, result.stdout, result.returncode)

    # --------------------------------------------------------
    # Method: validateNewBranchName
    # Purpose: Empty string when this name can be created here and on Git.
    #          Otherwise a plain-language reason it cannot.
    # Input: path — repo folder; name — the branch the user typed
    # Output: str
    # --------------------------------------------------------
    def validateNewBranchName(self, path: str | Path, name: str) -> str:
        cleaned = (name or "").strip()
        if not cleaned:
            return "Branch name cannot be empty."
        root = Path(path)
        cwd = root if root.is_dir() else None
        check = self._run(["check-ref-format", "--branch", cleaned], cwd=cwd)
        canonical = check.stdout.strip() if check.ok else ""
        if canonical != cleaned:
            return f"{cleaned} is not a valid branch name."
        if not self.isRepo(root):
            return ""
        local = self._run(
            ["show-ref", "--verify", "--quiet", f"refs/heads/{cleaned}"],
            cwd=root,
        )
        if local.ok:
            return f"{cleaned} already exists on this computer."
        remote = self._run(
            ["show-ref", "--verify", "--quiet", f"refs/remotes/origin/{cleaned}"],
            cwd=root,
        )
        if remote.ok:
            return f"{cleaned} already exists on Git."
        return ""

    # --------------------------------------------------------
    # Method: commit
    # Purpose: Stage all and create a commit with the message.
    # --------------------------------------------------------
    def commit(self, project: ProjectConfig, message: str) -> ActionOutcome:
        root = Path(project.path)
        self.applyLocalIdentity(root, project.username, project.email)
        staged = self.stageAll(root)
        if not staged.success:
            return staged
        result = self._run(["commit", "-m", message], cwd=root)
        if result.ok:
            return ActionMapper.success("Committed", message)
        # Nothing to commit is not a hard failure for UX.
        if "nothing to commit" in (result.stdout + result.stderr).lower():
            return ActionMapper.success("Nothing to commit", "Working tree clean")
        return ActionMapper.mapError("commit", result.stderr, result.stdout, result.returncode)

    # --------------------------------------------------------
    # Method: commitToNewBranch
    # Purpose: Put unsaved files on a new branch, commit them, and
    #          send that branch to Git. If there is nothing to commit
    #          (or the commit fails), switch back and delete the branch.
    #          A failed push leaves the commit on the new branch.
    # Input: project, message, branch — the new branch name
    # Output: ActionOutcome
    # --------------------------------------------------------
    def commitToNewBranch(
        self,
        project: ProjectConfig,
        message: str,
        branch: str,
    ) -> ActionOutcome:
        root = Path(project.path)
        name = (branch or "").strip()
        problem = self.validateNewBranchName(root, name)
        if problem:
            return ActionOutcome(title="Branch name", message=problem)

        was_on = self.detectBranch(root)
        if not was_on:
            return ActionOutcome(
                title="Detached HEAD",
                message="Check out a branch on this computer first, then try again.",
            )

        created = self._run(["checkout", "-b", name], cwd=root)
        if not created.ok:
            return ActionMapper.mapError(
                "checkout",
                created.stderr,
                created.stdout,
                created.returncode,
                local_branch=was_on,
                requested_branch=name,
            )

        outcome = self.commit(project, message)
        if not outcome.success or outcome.title == "Nothing to commit":
            self._run(["checkout", was_on], cwd=root)
            self._run(["branch", "-D", name], cwd=root)
            return outcome

        project.default_branch = name
        pushed = self.push(project, set_upstream=True)
        if not pushed.success:
            return pushed
        return ActionMapper.success(
            f"Committed to {name} and sent to Git",
            message,
        )

    # --------------------------------------------------------
    # Method: checkoutSavedBranch
    # Purpose: Switch this folder to project.default_branch (origin tip).
    #          Empty remotes: rename/create the local branch for first push.
    # --------------------------------------------------------
    def checkoutSavedBranch(self, project: ProjectConfig) -> ActionOutcome:
        root = Path(project.path)
        target = (project.default_branch or "").strip()
        if not target:
            return ActionMapper.success("No branch selected", "")

        current = self.detectBranch(root)
        fetch = self._runWithAuth(
            ["fetch", "--prune", "origin"],
            cwd=root,
            project=project,
            timeout=60,
        )
        remote_ref = f"origin/{target}"
        remote_ok = self._run(["rev-parse", "--verify", remote_ref], cwd=root)
        changes = self.listChanges(root)
        tracked_dirty = any(
            change.kind != FileChangeKind.UNTRACKED for change in changes
        )

        if current != target:
            # Switching onto an existing remote branch needs a clean tree.
            # First-push rename (no origin/<target>) is safe with untracked files,
            # including an unborn master → main before the first commit.
            if remote_ok.ok and changes:
                return ActionOutcome(
                    title="Cannot switch branch",
                    message=(
                        f"Cannot switch to {target} while this computer has unsaved files. "
                        "Commit or discard them first, then save again."
                    ),
                    choices=[],
                    details="",
                )
            if not remote_ok.ok and tracked_dirty:
                return ActionOutcome(
                    title="Cannot switch branch",
                    message=(
                        f"Cannot switch to {target} while this computer has unsaved tracked files. "
                        "Commit or discard them first, then save again."
                    ),
                    choices=[],
                    details="",
                )

        if current == target:
            if remote_ok.ok:
                return ActionMapper.success("Already on branch", target)
            return ActionMapper.success(
                "Ready for first push",
                f"Remote has no {target} yet — Push will create it.",
            )

        if not remote_ok.ok:
            # No origin/<target> — empty repo or branch not pushed yet.
            rename = self._run(["branch", "-M", target], cwd=root)
            if not rename.ok:
                created = self._run(["checkout", "-B", target], cwd=root)
                if not created.ok:
                    if not fetch.ok:
                        return ActionMapper.mapError(
                            "fetch",
                            fetch.stderr,
                            fetch.stdout,
                            fetch.returncode,
                        )
                    return ActionMapper.mapError(
                        "checkout",
                        created.stderr or rename.stderr,
                        created.stdout,
                        created.returncode,
                    )
            return ActionMapper.success(
                "Ready for first push",
                f"Remote has no {target} yet — local branch is {target}; Push will create it.",
            )

        local_ok = self._run(
            ["show-ref", "--verify", "--quiet", f"refs/heads/{target}"],
            cwd=root,
        )
        if local_ok.ok:
            result = self._run(["checkout", target], cwd=root)
        else:
            result = self._run(
                ["checkout", "-b", target, "--track", remote_ref],
                cwd=root,
            )
            if not result.ok:
                # Fallback when --track is unavailable for this ref shape.
                result = self._run(["checkout", "-B", target, remote_ref], cwd=root)

        if not result.ok:
            return ActionMapper.mapError(
                "checkout",
                result.stderr,
                result.stdout,
                result.returncode,
            )
        return ActionMapper.success(f"Switched to {target}", remote_ref)

    # --------------------------------------------------------
    # Method: pull
    # Purpose: Make this folder identical to Git. Fetches, checks out
    #          the remote branch (the current name if Git has it,
    #          otherwise the remote default), then hard-resets and
    #          cleans. Local commits and files are deleted.
    # Input: project (ProjectConfig)
    # Output: ActionOutcome
    # --------------------------------------------------------
    def pull(self, project: ProjectConfig) -> ActionOutcome:
        return self.resetToRemote(project, prefer_current=True)

    # --------------------------------------------------------
    # Method: previewPull
    # Purpose: Fetch and report whether Pull would delete local work,
    #          without changing the folder. The UI confirms only then.
    # Input: project (ProjectConfig); branch — when set, preview
    #        matching that Git branch instead of the usual Pull target
    # Output: PullPreview
    # --------------------------------------------------------
    def previewPull(self, project: ProjectConfig, branch: str = "") -> PullPreview:
        root = Path(project.path)
        fetch = self._runWithAuth(
            ["fetch", "--prune", "origin"],
            cwd=root,
            project=project,
            timeout=120,
        )
        if not fetch.ok:
            return PullPreview(
                outcome=ActionMapper.mapError(
                    "fetch",
                    fetch.stderr,
                    fetch.stdout,
                    fetch.returncode,
                    local_branch=self.detectBranch(root),
                )
            )
        remote_ref = self._resolveOriginBranch(
            root,
            project,
            prefer_current=True,
            branch=branch,
        )
        if not remote_ref:
            requested = (branch or "").strip()
            if requested:
                return PullPreview(
                    outcome=ActionOutcome(
                        title="Branch not on Git",
                        message=f"Git does not have a branch named {requested}.",
                        details=(fetch.stdout + "\n" + fetch.stderr).strip(),
                    )
                )
            return PullPreview(
                outcome=self._noOriginBranchOutcome(
                    root,
                    fetch.stdout + "\n" + fetch.stderr,
                )
            )
        return PullPreview(
            remote_ref=remote_ref,
            would_lose_local=self._pullWouldLoseLocal(root, remote_ref),
        )

    # --------------------------------------------------------
    # Method: _pullWouldLoseLocal
    # Purpose: True when Pull would delete commits or files.
    #          Unrelated histories count as local commits, because
    #          none of them exist on the remote ref.
    # Input: root (Path), remote_ref (str) such as origin/master
    # Output: bool
    # --------------------------------------------------------
    def _pullWouldLoseLocal(self, root: Path, remote_ref: str) -> bool:
        if self.listChanges(root):
            return True
        if not self._hasLocalCommits(root):
            return False
        ahead = self._run(
            ["rev-list", "--count", f"{remote_ref}..HEAD"],
            cwd=root,
        )
        if not ahead.ok:
            return True
        try:
            return int(ahead.stdout.strip() or "0") > 0
        except ValueError:
            return True

    # --------------------------------------------------------
    # Method: push
    # Purpose: Push current branch; optional force with lease.
    #          Force also updates remote default when it differs.
    # --------------------------------------------------------
    def push(
        self,
        project: ProjectConfig,
        force: bool = False,
        set_upstream: bool = False,
    ) -> ActionOutcome:
        root = Path(project.path)
        branch = self.detectBranch(root) or project.default_branch or "main"
        if force:
            # Refresh origin/<branch> so --force-with-lease sees the real
            # tip, not a stale tracking ref from an earlier fetch.
            fetched = self._runWithAuth(
                ["fetch", "origin"],
                cwd=root,
                project=project,
                timeout=120,
            )
            if not fetched.ok:
                return ActionMapper.mapError(
                    "fetch",
                    fetched.stderr,
                    fetched.stdout,
                    fetched.returncode,
                    local_branch=branch,
                )
        remote_ref_ok = self._run(
            ["rev-parse", "--verify", f"origin/{branch}"],
            cwd=root,
        ).ok
        # --force-with-lease fails when there is no remote-tracking ref
        # (empty Git remotes). First publish is a normal -u push.
        use_force = force and remote_ref_ok
        use_upstream = set_upstream or not remote_ref_ok
        args = ["push"]
        if use_force:
            args.append("--force-with-lease")
        if use_upstream:
            args.extend(["-u", "origin", branch])
        else:
            args.extend(["origin", branch])
        result = self._runWithAuth(args, cwd=root, project=project, timeout=120)
        if not result.ok:
            return ActionMapper.mapError(
                "push",
                result.stderr,
                result.stdout,
                result.returncode,
                local_branch=branch,
            )

        updated = [branch]
        if force:
            remote_default = self.detectRemoteDefaultBranch(root)
            if remote_default and remote_default != branch:
                second = self._runWithAuth(
                    ["push", "--force-with-lease", "origin", f"HEAD:{remote_default}"],
                    cwd=root,
                    project=project,
                    timeout=120,
                )
                if not second.ok:
                    return ActionMapper.mapError(
                        "push",
                        second.stderr,
                        second.stdout,
                        second.returncode,
                    )
                updated.append(remote_default)

        label = "Force push complete" if force else "Push complete"
        return ActionMapper.success(label, " and ".join(updated))

    # --------------------------------------------------------
    # Method: mergeBringRemote
    # Purpose: Merge origin/<remote_branch> into the current checkout.
    # --------------------------------------------------------
    def mergeBringRemote(
        self,
        project: ProjectConfig,
        remote_branch: str,
    ) -> ActionOutcome:
        root = Path(project.path)
        target = (remote_branch or "").strip()
        if not target:
            return ActionOutcome(
                title="No remote branch",
                message="Could not tell which Git branch to merge from.",
            )
        if self.listChanges(root):
            return ActionOutcome(
                title="Unsaved files",
                message=(
                    "Commit or discard unsaved files on this computer before merging."
                ),
            )

        fetch = self._runWithAuth(
            ["fetch", "--prune", "origin"],
            cwd=root,
            project=project,
            timeout=60,
        )
        if not fetch.ok:
            return ActionMapper.mapError(
                "fetch",
                fetch.stderr,
                fetch.stdout,
                fetch.returncode,
            )

        remote_ref = f"origin/{target}"
        check = self._run(["rev-parse", "--verify", remote_ref], cwd=root)
        if not check.ok:
            return ActionOutcome(
                title="Remote branch not found",
                message=f"Git does not have {remote_ref} to merge from.",
                details=check.stderr,
            )

        current = self.detectBranch(root) or "this branch"
        result = self._run(
            ["merge", "--no-edit", remote_ref],
            cwd=root,
            timeout=120,
        )
        if result.ok:
            return ActionMapper.success(
                "Merge complete",
                f"Merged {remote_ref} into {current}",
            )
        return ActionMapper.mapError(
            "merge",
            result.stderr,
            result.stdout,
            result.returncode,
            local_branch=current,
            requested_branch=target,
        )

    # --------------------------------------------------------
    # Method: mergeSendToRemote
    # Purpose: Merge current checkout into origin/<remote_branch>, then push.
    #          Returns to the branch this computer was on when the merge works.
    # --------------------------------------------------------
    def mergeSendToRemote(
        self,
        project: ProjectConfig,
        remote_branch: str,
    ) -> ActionOutcome:
        root = Path(project.path)
        target = (remote_branch or "").strip()
        was_on = self.detectBranch(root)
        if not was_on:
            return ActionOutcome(
                title="Detached HEAD",
                message="Check out a branch on this computer first, then try again.",
            )
        if not target:
            return ActionOutcome(
                title="No remote branch",
                message="Could not tell which Git branch to merge into.",
            )

        outcome = self._mergeIntoAndPush(
            project,
            source_ref=was_on,
            target=target,
            prefer_source=False,
        )
        if outcome.success and was_on != target:
            self._run(["checkout", was_on], cwd=root)
        return outcome

    # --------------------------------------------------------
    # Method: mergeWinner
    # Purpose: Merge origin/<winner> into Git's default branch.
    #          Same-line conflicts keep the winner. Then push.
    #          This computer stays on the default branch.
    # Input: winner (str), delete_after (bool) — delete the branch
    #        on Git and on this computer after a successful merge
    # Output: ActionOutcome
    # --------------------------------------------------------
    def mergeWinner(
        self,
        project: ProjectConfig,
        winner: str,
        delete_after: bool = False,
    ) -> ActionOutcome:
        root = Path(project.path)
        name = (winner or "").strip()
        if not name:
            return ActionOutcome(
                title="No branch",
                message="Choose a branch to merge.",
            )
        if self.listChanges(root):
            return ActionOutcome(
                title="Unsaved files",
                message=(
                    "Commit or discard unsaved files on this computer before merging."
                ),
            )

        fetch = self._runWithAuth(
            ["fetch", "--prune", "origin"],
            cwd=root,
            project=project,
            timeout=60,
        )
        if not fetch.ok:
            return ActionMapper.mapError(
                "fetch",
                fetch.stderr,
                fetch.stdout,
                fetch.returncode,
            )

        default = self.detectRemoteDefaultBranch(root)
        if not default:
            return ActionOutcome(
                title="No default branch",
                message="Git has no default branch to merge into.",
            )
        if name == default:
            return ActionOutcome(
                title="Already the default",
                message=f"{name} is already Git's default branch.",
            )

        remote_winner = f"origin/{name}"
        if not self._run(["rev-parse", "--verify", remote_winner], cwd=root).ok:
            return ActionOutcome(
                title="Branch not on Git",
                message=f"Git does not have a branch named {name}.",
            )

        # Local commits that were never pushed would be left out of the merge.
        unpushed = self._commitsNotOnRef(root, name, remote_winner)
        if unpushed:
            noun = "commit" if unpushed == 1 else "commits"
            return ActionOutcome(
                title="Push this branch first",
                message=(
                    f"This computer's {name} has {unpushed} {noun} that are not on Git yet. "
                    "Push them first so the merge includes your latest work."
                ),
            )

        outcome = self._mergeIntoAndPush(
            project,
            source_ref=remote_winner,
            target=default,
            prefer_source=True,
        )
        if not outcome.success:
            return outcome

        if project.default_branch != default:
            project.default_branch = default

        message = f"{name} is now part of {default}."
        if delete_after:
            problems = self._deleteBranchEverywhere(project, root, name)
            if not problems:
                message += f" {name} was deleted."
            else:
                where = " and ".join(problems)
                message += f" {name} could not be deleted on {where}."
        return ActionMapper.success(f"Merged into {default}", message)

    # --------------------------------------------------------
    # Method: discardBranch
    # Purpose: Delete a branch on Git and on this computer.
    #          Refuses Git's default branch and the branch this
    #          computer is on, so the folder is never switched
    #          out from under the user.
    # Input: name (str) — branch to delete
    # Output: ActionOutcome
    # --------------------------------------------------------
    def discardBranch(self, project: ProjectConfig, name: str) -> ActionOutcome:
        root = Path(project.path)
        branch = (name or "").strip()
        if not branch:
            return ActionOutcome(
                title="No branch",
                message="Choose a branch to discard.",
            )

        default = self.detectRemoteDefaultBranch(root)
        if default and branch == default:
            return ActionOutcome(
                title="Cannot discard the default",
                message=f"{branch} is Git's default branch, so it stays.",
            )

        current = self.detectBranch(root)
        if current and branch == current:
            return ActionOutcome(
                title="Switch branches first",
                message=(
                    f"This computer is on {branch}. "
                    "Switch to another branch, then discard it."
                ),
            )

        fetch = self._runWithAuth(
            ["fetch", "--prune", "origin"],
            cwd=root,
            project=project,
            timeout=60,
        )
        if not fetch.ok:
            return ActionMapper.mapError(
                "fetch",
                fetch.stderr,
                fetch.stdout,
                fetch.returncode,
            )

        # origin/HEAD can move during fetch. Do not delete the default.
        default = self.detectRemoteDefaultBranch(root)
        if default and branch == default:
            return ActionOutcome(
                title="Cannot discard the default",
                message=f"{branch} is Git's default branch, so it stays.",
            )

        problems = self._deleteBranchEverywhere(project, root, branch)
        if problems:
            where = " and ".join(problems)
            return ActionOutcome(
                title="Could not discard",
                message=f"{branch} could not be deleted on {where}.",
            )

        if project.default_branch == branch and default:
            project.default_branch = default
        return ActionMapper.success(
            "Branch discarded",
            f"{branch} was deleted on Git and on this computer.",
        )

    # --------------------------------------------------------
    # Method: _mergeIntoAndPush
    # Purpose: Check out origin/<target>, merge source_ref into it, push.
    #          prefer_source uses the incoming side for conflicts and
    #          finishes any leftover conflicts without asking.
    #          Refuses when this computer's target has unpushed commits,
    #          because checkout would drop them.
    # --------------------------------------------------------
    def _mergeIntoAndPush(
        self,
        project: ProjectConfig,
        source_ref: str,
        target: str,
        prefer_source: bool,
    ) -> ActionOutcome:
        root = Path(project.path)
        target = (target or "").strip()
        source_ref = (source_ref or "").strip()
        if not target:
            return ActionOutcome(
                title="No remote branch",
                message="Could not tell which Git branch to merge into.",
            )
        if not source_ref:
            return ActionOutcome(
                title="No branch",
                message="Could not tell which branch to merge.",
            )
        if self.listChanges(root):
            return ActionOutcome(
                title="Unsaved files",
                message=(
                    "Commit or discard unsaved files on this computer before merging."
                ),
            )

        self.applyLocalIdentity(root, project.username, project.email)

        fetch = self._runWithAuth(
            ["fetch", "--prune", "origin"],
            cwd=root,
            project=project,
            timeout=60,
        )
        if not fetch.ok:
            return ActionMapper.mapError(
                "fetch",
                fetch.stderr,
                fetch.stdout,
                fetch.returncode,
            )

        remote_ref = f"origin/{target}"
        check = self._run(["rev-parse", "--verify", remote_ref], cwd=root)
        if not check.ok:
            return ActionOutcome(
                title="Remote branch not found",
                message=f"Git does not have {remote_ref} to merge into.",
                details=check.stderr,
            )
        source_ok = self._run(["rev-parse", "--verify", source_ref], cwd=root)
        if not source_ok.ok:
            return ActionOutcome(
                title="Branch not found",
                message=f"Could not find {source_ref} to merge.",
                details=source_ok.stderr,
            )

        unpushed = self._commitsNotOnRef(root, target, remote_ref)
        if unpushed:
            noun = "commit" if unpushed == 1 else "commits"
            return ActionOutcome(
                title="Unpushed commits",
                message=(
                    f"This computer's {target} has {unpushed} {noun} that are not on Git yet. "
                    "Push them first, or they would be lost."
                ),
            )

        checkout = self._run(["checkout", "-B", target, remote_ref], cwd=root)
        if not checkout.ok:
            return ActionMapper.mapError(
                "checkout",
                checkout.stderr,
                checkout.stdout,
                checkout.returncode,
            )

        merge_args = ["merge", "--no-edit"]
        if prefer_source:
            merge_args.extend(["-X", "theirs"])
        merge_args.append(source_ref)
        merge = self._run(merge_args, cwd=root, timeout=120)
        merged = merge.ok
        if not merged and prefer_source:
            merged = self._resolveConflictsTakeTheirs(root)
        if not merged:
            if prefer_source:
                self._run(["merge", "--abort"], cwd=root)
            return ActionMapper.mapError(
                "merge",
                merge.stderr,
                merge.stdout,
                merge.returncode,
                local_branch=source_ref,
                requested_branch=target,
            )

        push = self._runWithAuth(
            ["push", "origin", target],
            cwd=root,
            project=project,
            timeout=120,
        )
        if not push.ok:
            return ActionMapper.mapError(
                "push",
                push.stderr,
                push.stdout,
                push.returncode,
            )

        label = source_ref.removeprefix("origin/")
        return ActionMapper.success(
            "Merge and push complete",
            f"Merged {label} into {target} and pushed",
        )

    # --------------------------------------------------------
    # Method: _resolveConflictsTakeTheirs
    # Purpose: Finish a conflicted merge by keeping the branch that
    #          was merged in (the winner). Deleted-by-winner files
    #          are removed. Commits the merge when every path is resolved.
    # Output: bool — True when the merge commit was created
    # --------------------------------------------------------
    def _resolveConflictsTakeTheirs(self, root: Path) -> bool:
        paths = self._unmergedPaths(root)
        if not paths:
            return False
        for file_path in paths:
            taken = self._run(["checkout", "--theirs", "--", file_path], cwd=root)
            if taken.ok:
                added = self._run(["add", "--", file_path], cwd=root)
                if not added.ok:
                    return False
                continue
            removed = self._run(["rm", "-f", "--", file_path], cwd=root)
            if not removed.ok:
                return False
        if self._unmergedPaths(root):
            return False
        commit = self._run(["commit", "--no-edit"], cwd=root)
        return commit.ok

    # --------------------------------------------------------
    # Method: _unmergedPaths
    # Purpose: Paths still conflicted in the index.
    # --------------------------------------------------------
    def _unmergedPaths(self, root: Path) -> list[str]:
        result = self._run(["ls-files", "-u"], cwd=root)
        if not result.ok and not result.stdout.strip():
            return []
        paths: list[str] = []
        for line in result.stdout.splitlines():
            if "\t" not in line:
                continue
            file_path = line.split("\t", 1)[1].strip()
            if file_path and file_path not in paths:
                paths.append(file_path)
        return paths

    # --------------------------------------------------------
    # Method: _commitsNotOnRef
    # Purpose: Commits on the local branch that base_ref does not have.
    #          0 when the local branch does not exist.
    # --------------------------------------------------------
    def _commitsNotOnRef(self, root: Path, branch: str, base_ref: str) -> int:
        local = self._run(
            ["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"],
            cwd=root,
        )
        if not local.ok:
            return 0
        if not self._run(["rev-parse", "--verify", base_ref], cwd=root).ok:
            return 0
        return self._revListCount(root, f"{base_ref}..refs/heads/{branch}")

    # --------------------------------------------------------
    # Method: _deleteBranchEverywhere
    # Purpose: Remove a branch on Git and on this computer.
    #          A branch that is already gone counts as deleted.
    # Output: list[str] — where the delete failed ("Git",
    #          "this computer"), empty when both are gone
    # --------------------------------------------------------
    def _deleteBranchEverywhere(
        self,
        project: ProjectConfig,
        root: Path,
        branch: str,
    ) -> list[str]:
        remote = self._runWithAuth(
            ["push", "origin", "--delete", branch],
            cwd=root,
            project=project,
            timeout=120,
        )
        local = self._run(["branch", "-D", branch], cwd=root)
        remote_text = f"{remote.stderr}\n{remote.stdout}".lower()
        local_text = f"{local.stderr}\n{local.stdout}".lower()
        remote_missing = "remote ref does not exist" in remote_text
        local_missing = "not found" in local_text
        problems: list[str] = []
        if not remote.ok and not remote_missing:
            problems.append("Git")
        if not local.ok and not local_missing:
            problems.append("this computer")
        return problems

    # --------------------------------------------------------
    # Method: createTag
    # Purpose: Create an annotated (or lightweight) version tag locally.
    # --------------------------------------------------------
    def createTag(
        self,
        path: str | Path,
        version: str,
        message: str = "",
    ) -> ActionOutcome:
        root = Path(path)
        tag_name = version if version.lower().startswith("v") else f"v{version}"
        tag_message = message or f"Release {tag_name}"
        result = self._run(["tag", "-a", tag_name, "-m", tag_message], cwd=root)
        if result.ok:
            return ActionMapper.success("Tag created", tag_name)
        # Fall back to lightweight tag if annotated fails (e.g. no identity).
        light = self._run(["tag", tag_name], cwd=root)
        if light.ok:
            return ActionMapper.success("Tag created", tag_name)
        return ActionMapper.mapError(
            "tag",
            result.stderr or light.stderr,
            result.stdout or light.stdout,
            result.returncode or light.returncode,
        )

    # --------------------------------------------------------
    # Method: pushTag
    # Purpose: Push one tag to origin.
    # --------------------------------------------------------
    def pushTag(self, project: ProjectConfig, version: str) -> ActionOutcome:
        root = Path(project.path)
        tag_name = version if version.lower().startswith("v") else f"v{version}"
        result = self._runWithAuth(
            ["push", "origin", tag_name],
            cwd=root,
            project=project,
            timeout=120,
        )
        if result.ok:
            return ActionMapper.success("Tag pushed", tag_name)
        return ActionMapper.mapError("push", result.stderr, result.stdout, result.returncode)

    # --------------------------------------------------------
    # Method: discardFile
    # Purpose: Discard local changes for one file (tracked or untracked).
    # --------------------------------------------------------
    def discardFile(self, path: str | Path, file_path: str) -> ActionOutcome:
        root = Path(path)
        tracked = self._run(["ls-files", "--error-unmatch", "--", file_path], cwd=root)
        if tracked.ok:
            result = self._run(["checkout", "--", file_path], cwd=root)
            # Also unstage if staged
            self._run(["reset", "HEAD", "--", file_path], cwd=root)
            if result.ok:
                return ActionMapper.success("Discarded", file_path)
            return ActionMapper.mapError("discard", result.stderr, result.stdout, result.returncode)
        # Untracked — remove the file / directory
        target = root / file_path
        try:
            if target.is_dir():
                shutil.rmtree(target)
            elif target.exists():
                target.unlink()
            return ActionMapper.success("Removed untracked", file_path)
        except OSError as exc:
            return ActionMapper.mapError("discard", str(exc), "", 1)

    # --------------------------------------------------------
    # Method: discardAll
    # Purpose: Hard reset + clean untracked (destructive).
    # --------------------------------------------------------
    def discardAll(self, path: str | Path) -> ActionOutcome:
        root = Path(path)
        reset = self._run(["reset", "--hard", "HEAD"], cwd=root)
        clean = self._run(["clean", "-fd"], cwd=root)
        if reset.ok and clean.ok:
            return ActionMapper.success("All local changes discarded")
        return ActionMapper.mapError(
            "discard",
            reset.stderr or clean.stderr,
            reset.stdout or clean.stdout,
            reset.returncode or clean.returncode,
        )

    # --------------------------------------------------------
    # Method: resetToRemote
    # Purpose: Make this computer identical to origin (Git unchanged).
    #          Fetch, hard-reset to origin/<branch>, then clean.
    # Input: project (ProjectConfig); prefer_current — try the branch
    #        this computer is on before the remote default (Pull).
    #        branch — when set, match origin/<branch> only.
    # Output: ActionOutcome
    # --------------------------------------------------------
    def resetToRemote(
        self,
        project: ProjectConfig,
        prefer_current: bool = False,
        branch: str = "",
    ) -> ActionOutcome:
        root = Path(project.path)
        fetch = self._runWithAuth(
            ["fetch", "--prune", "origin"],
            cwd=root,
            project=project,
            timeout=120,
        )
        if not fetch.ok:
            return ActionMapper.mapError(
                "fetch",
                fetch.stderr,
                fetch.stdout,
                fetch.returncode,
                local_branch=self.detectBranch(root),
            )

        remote_ref = self._resolveOriginBranch(
            root,
            project,
            prefer_current=prefer_current,
            branch=branch,
        )
        if not remote_ref:
            requested = (branch or "").strip()
            if requested:
                return ActionOutcome(
                    title="Branch not on Git",
                    message=f"Git does not have a branch named {requested}.",
                    details=(fetch.stdout + "\n" + fetch.stderr).strip(),
                )
            return self._noOriginBranchOutcome(
                root,
                fetch.stdout + "\n" + fetch.stderr,
            )

        # Untracked files block checkout when Git already has those paths.
        # Pull is allowed to delete them; do it before switching branches.
        preclean = self._run(["clean", "-fd"], cwd=root)
        if not preclean.ok:
            return ActionMapper.mapError(
                "clean",
                preclean.stderr,
                preclean.stdout,
                preclean.returncode,
            )
        if self._hasLocalCommits(root):
            wiped = self._run(["reset", "--hard", "HEAD"], cwd=root)
            if not wiped.ok:
                return ActionMapper.mapError(
                    "reset",
                    wiped.stderr,
                    wiped.stdout,
                    wiped.returncode,
                )

        # Point local branch at the remote tip (does not change Git online).
        branch_name = remote_ref.removeprefix("origin/")
        checkout = self._run(["checkout", "-B", branch_name, remote_ref], cwd=root)
        if not checkout.ok:
            # Fallback: reset hard if already on a branch that can track the ref.
            reset = self._run(["reset", "--hard", remote_ref], cwd=root)
            if not reset.ok:
                return ActionMapper.mapError(
                    "reset",
                    reset.stderr or checkout.stderr,
                    reset.stdout or checkout.stdout,
                    reset.returncode or checkout.returncode,
                )
            if self.detectBranch(root) != branch_name:
                renamed = self._run(["branch", "-M", branch_name], cwd=root)
                if not renamed.ok:
                    return ActionMapper.mapError(
                        "branch",
                        renamed.stderr or checkout.stderr,
                        renamed.stdout,
                        renamed.returncode,
                    )
        else:
            reset = self._run(["reset", "--hard", remote_ref], cwd=root)
            if not reset.ok:
                return ActionMapper.mapError(
                    "reset",
                    reset.stderr,
                    reset.stdout,
                    reset.returncode,
                )

        clean = self._run(["clean", "-fd"], cwd=root)
        if not clean.ok:
            return ActionMapper.mapError(
                "clean",
                clean.stderr,
                clean.stdout,
                clean.returncode,
            )

        if project.default_branch != branch_name:
            project.default_branch = branch_name

        # Remember origin/<branch> as this branch's upstream.
        self._run(
            ["branch", "--set-upstream-to", remote_ref, branch_name],
            cwd=root,
        )

        return ActionMapper.success(
            "This computer now matches Git",
            f"Reset to {remote_ref}",
        )

    # --------------------------------------------------------
    # Method: _noOriginBranchOutcome
    # Purpose: Dialog when Git has no branch to match (empty remote).
    # Input: root (Path), details (str) — fetch output
    # Output: ActionOutcome
    # --------------------------------------------------------
    def _noOriginBranchOutcome(self, root: Path, details: str = "") -> ActionOutcome:
        branch = self.detectBranch(root) or "this branch"
        return ActionOutcome(
            title="Remote branch not found",
            message=(
                "Git has no branches yet — there is nothing to match. "
                "Commit if needed, then send this branch to Git (first push)."
            ),
            choices=[
                ActionChoice(
                    ActionId.FIRST_PUSH,
                    "Send this branch to Git",
                    description=f"Create {branch} on the remote (first push).",
                ),
                ActionChoice(ActionId.OPEN_SETTINGS, "Open project settings"),
                ActionChoice(ActionId.CANCEL, "Cancel"),
            ],
            details=details,
        )

    # --------------------------------------------------------
    # Method: _hasAnyOriginRefs
    # Purpose: True when fetch stored at least one origin remote-tracking ref.
    # --------------------------------------------------------
    def _hasAnyOriginRefs(self, root: Path) -> bool:
        result = self._run(
            ["for-each-ref", "--format=%(refname)", "refs/remotes/origin"],
            cwd=root,
        )
        if not result.ok:
            return False
        return any(line.strip() for line in result.stdout.splitlines())

    # --------------------------------------------------------
    def _confirmedEmpty(self, project: ProjectConfig, root: Path) -> bool:
        heads = self._runWithAuth(
            ["ls-remote", "--heads", project.remote_url], root, project, timeout=5
        )
        return heads.ok and not heads.stdout.strip()

    # --------------------------------------------------------
    # Method: _hasLocalCommits
    # Purpose: True when HEAD exists (not an unborn branch).
    # --------------------------------------------------------
    def _hasLocalCommits(self, root: Path) -> bool:
        result = self._run(["rev-parse", "--verify", "HEAD"], cwd=root)
        return result.ok

    # --------------------------------------------------------
    # Method: detectRemoteDefaultBranch
    # Purpose: Branch name pointed at by origin/HEAD (GitHub default).
    # --------------------------------------------------------
    def detectRemoteDefaultBranch(self, path: str | Path) -> str:
        root = Path(path)
        head = self._run(
            ["symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"],
            cwd=root,
        )
        if head.ok:
            ref_path = head.stdout.strip()
            prefix = "refs/remotes/origin/"
            if ref_path.startswith(prefix):
                return ref_path[len(prefix) :]
        for name in ("main", "master"):
            check = self._run(["rev-parse", "--verify", f"origin/{name}"], cwd=root)
            if check.ok:
                return name
        return ""

    # --------------------------------------------------------
    # Method: _refsDiffer
    # Purpose: True when two refs resolve to different commits.
    # --------------------------------------------------------
    def _refsDiffer(self, root: Path, ref_a: str, ref_b: str) -> bool:
        a = self._run(["rev-parse", "--verify", ref_a], cwd=root)
        b = self._run(["rev-parse", "--verify", ref_b], cwd=root)
        if not a.ok or not b.ok:
            return False
        return a.stdout.strip() != b.stdout.strip()

    # --------------------------------------------------------
    # Method: _resolveOriginBranch
    # Purpose: Pick origin/<branch> for hard reset.
    #          Match-Git prefers the remote default. Pull prefers the
    #          branch this computer is already on, when Git has it.
    #          A requested branch is the only candidate.
    # Input: prefer_current (bool) — current branch first when True
    #        branch (str) — explicit origin/<branch> to match
    # Output: str — "origin/<name>", or "" when none exist
    # --------------------------------------------------------
    def _resolveOriginBranch(
        self,
        root: Path,
        project: ProjectConfig,
        prefer_current: bool = False,
        branch: str = "",
    ) -> str:
        requested = (branch or "").strip()
        if requested:
            ref = f"origin/{requested}"
            check = self._run(["rev-parse", "--verify", ref], cwd=root)
            return ref if check.ok else ""

        candidates: list[str] = []
        current = self.detectBranch(root)
        if prefer_current and current:
            candidates.append(current)
        remote_default = self.detectRemoteDefaultBranch(root)
        if remote_default and remote_default not in candidates:
            candidates.append(remote_default)
        if project.default_branch and project.default_branch not in candidates:
            candidates.append(project.default_branch)
        for name in ("main", "master"):
            if name not in candidates:
                candidates.append(name)
        if current and current not in candidates:
            candidates.append(current)

        for name in candidates:
            ref = f"origin/{name}"
            check = self._run(["rev-parse", "--verify", ref], cwd=root)
            if check.ok:
                return ref
        return ""

    # --------------------------------------------------------
    # Method: resolveFileKeepLocal
    # Purpose: During conflict, keep our (local) version.
    # --------------------------------------------------------
    def resolveFileKeepLocal(self, path: str | Path, file_path: str) -> ActionOutcome:
        root = Path(path)
        result = self._run(["checkout", "--ours", "--", file_path], cwd=root)
        if result.ok:
            self._run(["add", "--", file_path], cwd=root)
            return ActionMapper.success("Kept local", file_path)
        return ActionMapper.mapError("resolve", result.stderr, result.stdout, result.returncode)

    # --------------------------------------------------------
    # Method: resolveFileTakeRemote
    # Purpose: During conflict, take their (remote) version.
    # --------------------------------------------------------
    def resolveFileTakeRemote(self, path: str | Path, file_path: str) -> ActionOutcome:
        root = Path(path)
        result = self._run(["checkout", "--theirs", "--", file_path], cwd=root)
        if result.ok:
            self._run(["add", "--", file_path], cwd=root)
            return ActionMapper.success("Took remote", file_path)
        return ActionMapper.mapError("resolve", result.stderr, result.stdout, result.returncode)

    # --------------------------------------------------------
    # Method: _suggestAction
    # Purpose: Map status fields to SuggestedAction.
    # --------------------------------------------------------
    @staticmethod
    def _suggestAction(status: ProjectStatus) -> SuggestedAction:
        if not status.path_exists:
            return SuggestedAction.MISSING_PATH
        if not status.is_repo:
            return SuggestedAction.NOT_A_REPO
        if any(change.kind == FileChangeKind.CONFLICT for change in status.changes):
            return SuggestedAction.RESOLVE
        if status.diverges_from_default:
            return SuggestedAction.MERGE
        if status.remote_empty:
            if status.dirty or not status.has_local_commits:
                return SuggestedAction.COMMIT
            return SuggestedAction.PUSH
        if status.upstream_missing and not status.has_local_commits:
            return SuggestedAction.COMMIT
        if status.upstream_missing:
            return SuggestedAction.RESOLVE
        if status.dirty:
            return SuggestedAction.COMMIT
        if status.ahead and status.behind:
            return SuggestedAction.MERGE
        if status.behind:
            return SuggestedAction.PULL
        if status.ahead:
            return SuggestedAction.PUSH
        if ChangelogParser.isChangelogNewerThanTag(status.changelog_version, status.last_tag):
            # Changelog bumped but nothing committed yet was handled by dirty;
            # if clean and ahead tags lag, still suggest push if ahead else synced.
            pass
        return SuggestedAction.SYNCED

    # --------------------------------------------------------
    # Method: _aheadBehind
    # Purpose: Count commits ahead/behind origin/<branch>.
    # Output: (ahead, behind, upstream_ok)
    # --------------------------------------------------------
    def _aheadBehind(self, root: Path, branch: str) -> tuple[int, int, bool]:
        if not branch:
            return 0, 0, False
        upstream = f"origin/{branch}"
        # Verify upstream exists
        check = self._run(["rev-parse", "--verify", upstream], cwd=root)
        if not check.ok:
            return 0, 0, False
        result = self._run(
            ["rev-list", "--left-right", "--count", f"{upstream}...HEAD"],
            cwd=root,
        )
        if not result.ok:
            return 0, 0, False
        parts = result.stdout.strip().split()
        if len(parts) != 2:
            return 0, 0, False
        try:
            behind = int(parts[0])
            ahead = int(parts[1])
            return ahead, behind, True
        except ValueError:
            return 0, 0, False

    # --------------------------------------------------------
    # Method: latestTag
    # Purpose: Public accessor for the newest tag in a repo.
    # --------------------------------------------------------
    def latestTag(self, path: str | Path) -> str:
        return self._latestTag(Path(path))

    # --------------------------------------------------------
    # Method: _latestTag
    # Purpose: Most recent tag by creatordate, or empty.
    # --------------------------------------------------------
    def _latestTag(self, root: Path) -> str:
        result = self._run(
            ["tag", "-l", "--sort=-creatordate"],
            cwd=root,
        )
        if not result.ok or not result.stdout.strip():
            return ""
        return result.stdout.strip().splitlines()[0].strip()

    # --------------------------------------------------------
    # Method: _classifyPorcelain
    # Purpose: Map porcelain XY codes to FileChangeKind.
    # --------------------------------------------------------
    @staticmethod
    def _classifyPorcelain(xy: str) -> FileChangeKind:
        if "U" in xy or xy in ("AA", "DD"):
            return FileChangeKind.CONFLICT
        if xy == "??":
            return FileChangeKind.UNTRACKED
        if xy == "AD":
            return FileChangeKind.DELETED
        if xy[0] == "A" or xy[1] == "A":
            return FileChangeKind.ADDED
        if xy[0] == "D" or xy[1] == "D":
            return FileChangeKind.DELETED
        if xy[0] == "R" or xy[1] == "R":
            return FileChangeKind.RENAMED
        if "M" in xy or "T" in xy:
            return FileChangeKind.MODIFIED
        return FileChangeKind.UNKNOWN

    # --------------------------------------------------------
    # Method: _run
    # Purpose: Run git with args in cwd; no auth injection.
    # --------------------------------------------------------
    def _run(
        self,
        args: list[str],
        cwd: Optional[Path],
        timeout: int = 60,
        env: Optional[dict[str, str]] = None,
    ) -> GitResult:
        command = [self.git_executable, *args]
        run_env = os.environ.copy()
        # Never prompt interactively — map to ActionOutcome instead.
        run_env["GIT_TERMINAL_PROMPT"] = "0"
        # Prefer UTF-8 for changelog / commit text on Windows (default is often cp1252).
        run_env.setdefault("PYTHONUTF8", "1")
        run_env.setdefault("LANG", "C.UTF-8")
        if env:
            run_env.update(env)
        try:
            completed = subprocess.run(
                command,
                cwd=str(cwd) if cwd else None,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                env=run_env,
                check=False,
                **self._hideConsoleKwargs(),
            )
            return GitResult(
                returncode=completed.returncode,
                stdout=completed.stdout or "",
                stderr=completed.stderr or "",
            )
        except subprocess.TimeoutExpired as exc:
            stdout = ""
            if isinstance(exc.stdout, str):
                stdout = exc.stdout
            elif isinstance(exc.stdout, (bytes, bytearray)):
                stdout = bytes(exc.stdout).decode("utf-8", errors="replace")
            return GitResult(
                returncode=124,
                stdout=stdout,
                stderr="Git command timed out",
            )
        except OSError as exc:
            return GitResult(returncode=127, stdout="", stderr=str(exc))
        except UnicodeDecodeError as exc:
            return GitResult(
                returncode=1,
                stdout="",
                stderr=f"Could not decode Git output as UTF-8: {exc}",
            )
    # --------------------------------------------------------
    # Method: _runWithAuth
    # Purpose: Inject PAT via temporary askpass helper for HTTPS.
    # --------------------------------------------------------
    def _runWithAuth(
        self,
        args: list[str],
        cwd: Path,
        project: ProjectConfig,
        timeout: int = 120,
    ) -> GitResult:
        if not project.pat:
            return self._run(args, cwd=cwd, timeout=timeout)

        username = project.username or "git"
        password = project.pat
        askpass_path: Optional[Path] = None
        try:
            askpass_path = self._writeAskpassScript(username, password)
            env = {
                "GIT_ASKPASS": str(askpass_path),
                "SSH_ASKPASS": str(askpass_path),
                "GIT_TERMINAL_PROMPT": "0",
                "GCM_INTERACTIVE": "never",
            }
            # Prefer askpass over stored credentials for this process.
            extra_args = ["-c", "credential.helper=", *args]
            return self._run(extra_args, cwd=cwd, timeout=timeout, env=env)
        finally:
            if askpass_path is not None:
                try:
                    askpass_path.unlink(missing_ok=True)
                except OSError:
                    pass

    # --------------------------------------------------------
    # Method: _writeAskpassScript
    # Purpose: Create a short-lived executable that prints creds.
    # --------------------------------------------------------
    def _writeAskpassScript(self, username: str, password: str) -> Path:
        # Escape for embedding in generated scripts.
        safe_user = username.replace("\\", "\\\\").replace('"', '\\"')
        safe_pass = password.replace("\\", "\\\\").replace('"', '\\"')
        if os.name == "nt":
            # Windows batch askpass — Git invokes with a prompt argument.
            fd, name = tempfile.mkstemp(suffix=".cmd", prefix="gs_askpass_")
            os.close(fd)
            path = Path(name)
            script = (
                "@echo off\r\n"
                "set \"PROMPT=%~1\"\r\n"
                "echo.%PROMPT% | findstr /I \"Username\" >nul\r\n"
                "if %ERRORLEVEL%==0 (\r\n"
                f"  echo {safe_user}\r\n"
                "  exit /b 0\r\n"
                ")\r\n"
                f"echo {safe_pass}\r\n"
            )
            path.write_text(script, encoding="utf-8")
            return path

        fd, name = tempfile.mkstemp(suffix=".sh", prefix="gs_askpass_")
        os.close(fd)
        path = Path(name)
        script = (
            "#!/bin/sh\n"
            "case \"$1\" in\n"
            f'  *Username*) echo "{safe_user}" ;;\n'
            f'  *) echo "{safe_pass}" ;;\n'
            "esac\n"
        )
        path.write_text(script, encoding="utf-8")
        path.chmod(0o700)
        return path
