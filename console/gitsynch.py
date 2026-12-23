#!/usr/bin/env python3
"""Interactive Git project manager."""
import argparse
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
from urllib.parse import urlsplit

ROOT = Path.home() / "projects"
REGISTRY = Path.home() / ".config/gitsynch/projects.json"


class Problem(Exception):
    pass


def github_options():
    directory = Path.home() / ".cache/gitsynch"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    socket = shlex.quote(str(directory / "credentials.sock"))
    helper = shlex.quote(str(Path(__file__).resolve().with_name("github_credentials.py")))
    return ["-c", "credential.helper=", "-c", f"credential.helper=!{helper}",
            "-c", f"credential.helper=cache --timeout=86400 --socket={socket}",
            "-c", "credential.useHttpPath=true"]


def github_url(url):
    return url.startswith("https://github.com/") and url.isprintable()


def forget(repo):
    urls = {git(repo, "remote", "get-url", *flags, "origin") for flags in ([], ["--push"])}
    for url in urls:
        if github_url(url):
            subprocess.run(["git", *github_options(), "credential", "reject"],
                           input=f"url={url}\n\n", text=True, check=True)
    print("Requested removal of the saved and cached GitHub login for this origin.")


def git(repo, *args, live=False, optional=False):
    env = {**os.environ, "GIT_LITERAL_PATHSPECS": "1"}
    url = ""
    if args[0] == "clone":
        url = args[-2]
    elif args[0] in ("push", "pull"):
        flags = ["--push"] if args[0] == "push" else []
        url = git(repo, "remote", "get-url", "--all", *flags, args[-2])
    options = []
    if github_url(url):
        options = github_options()
        env.update(GIT_ASKPASS=str(Path(__file__).resolve().with_name("github_prompt.py")),
                   GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    result = subprocess.run(
        ["git", "--no-optional-locks", "-C", repo, *options, *args],
        capture_output=not live, env=env)
    if result.returncode:
        if optional:
            return ""
        if options:
            print("If authentication failed, check the PAT expiration and repository access. "
                  "Pushing needs Contents read and write.", file=sys.stderr)
        detail = "" if live else os.fsdecode(result.stderr).strip()
        raise Problem(detail or f"Git {args[0]} failed. Check the output above.")
    return "" if live else os.fsdecode(result.stdout).removesuffix("\n")


def ask(prompt):
    answer = input(prompt + " > ").strip()
    if not answer:
        raise Problem("Cancelled.")
    return answer


def confirm(prompt):
    if input(prompt + " [y/N] ").strip().lower() not in ("y", "yes"):
        raise Problem("Cancelled.")


def registered():
    if not REGISTRY.exists():
        return []
    data = json.loads(REGISTRY.read_text())
    if not isinstance(data, list) or not all(isinstance(p, str) for p in data):
        raise Problem(f"Invalid project list in {REGISTRY}")
    return [Path(p) for p in data]


def projects():
    paths = sorted(p for p in ROOT.iterdir() if not p.name.startswith(".")
                   and (p / ".git").exists()) if ROOT.exists() else []
    result = {}
    for path in paths + registered():
        if path.name in result and result[path.name] != path:
            raise Problem(f"Duplicate project name {path.name}. Check {REGISTRY}")
        result[path.name] = path
    return result


def check_name(name):
    if not name or name.startswith((".", "-")) or Path(name).name != name or not name.isprintable():
        raise Problem("Use a visible folder name without slashes or a leading dash.")
    if name in projects():
        raise Problem(f"Project {name} already exists.")


def remote_url(value):
    if not value or value.startswith("-") or not value.isprintable():
        raise Problem("Invalid remote.")
    if "://" in value:
        url = urlsplit(value)
        if url.scheme not in ("https", "http", "ssh", "git", "file"):
            raise Problem("Use an HTTPS, SSH, Git or local repository URL.")
        if url.password is not None or (url.scheme in ("http", "https") and url.username is not None) or url.query or url.fragment:
            raise Problem("Use a clean repository URL without credentials or query parameters.")
    elif "::" in value:
        raise Problem("Unsupported remote helper.")
    elif ":" not in value:
        return str(Path(value).expanduser().resolve())
    return value


def configure(repo, initial=False):
    exists = "origin" in git(repo, "remote").splitlines()
    value = input("Origin URL" + (" (Enter to skip)" if initial else "") + " > ").strip()
    if initial and not value:
        return
    value = remote_url(value)
    if exists:
        confirm("Replace the existing origin URL?")
    git(repo, "remote", "set-url" if exists else "add", "origin", value)
    print("Origin configured.")


def setup(action, value=None, name=None):
    value = value or ask({"new": "Project name", "clone": "Repository URL",
                          "add": "Existing project folder"}[action])
    if action == "add":
        path = Path(value).expanduser().resolve(strict=True)
        if not path.is_dir():
            raise Problem("Choose a folder.")
        check_name(path.name)
        saved = registered()
        if not (path / ".git").exists():
            if git(path, "rev-parse", "--show-toplevel", optional=True):
                raise Problem("Choose the top-level folder of this repository.")
            confirm(f"Initialize Git in {path}?")
            git(path, "init", "-b", "main", live=True)
        if git(path, "rev-parse", "--show-toplevel") != str(path):
            raise Problem("Choose a Git working tree root.")
        REGISTRY.parent.mkdir(parents=True, exist_ok=True)
        tmp = REGISTRY.with_suffix(".tmp")
        tmp.write_text(json.dumps([str(p) for p in saved + [path]], indent=2) + "\n")
        tmp.replace(REGISTRY)
    else:
        if action == "clone":
            url = remote_url(value)
            name = name or url.rstrip("/").split("/")[-1].split(":")[-1].removesuffix(".git")
        else:
            name = value
        check_name(name)
        ROOT.mkdir(parents=True, exist_ok=True)
        path = ROOT / name
        if path.exists() or path.is_symlink():
            raise Problem(f"Folder already exists: {path}")
        if action == "clone":
            git(ROOT, "clone", "--", url, name, live=True)
        else:
            path.mkdir()
            git(path, "init", "-b", "main", live=True)
            configure(path, initial=True)
    print(f"Project ready at {path}")


def status(repo):
    if not (repo / ".git").exists():
        raise Problem(f"Repository unavailable at {repo}")
    rows = git(repo, "status", "--porcelain=v1", "-z", "--no-renames",
               "--untracked-files=all").split("\0")
    return [(row[:2], row[3:]) for row in rows if row]


def summary(repo):
    changes = status(repo)
    branch = git(repo, "status", "-sb", "-uno").splitlines()[0].removeprefix("## ")
    return f"{branch}   {str(len(changes)) + ' changed' if changes else 'clean'}"


def files(repo):
    changes = status(repo)
    for i, (code, path) in enumerate(changes, 1):
        print(f"  {i:3}  {code}  {path!r}")
    if not changes:
        print("Working tree clean.")
    return changes


def branch_name(repo):
    branch = git(repo, "symbolic-ref", "--quiet", "--short", "HEAD", optional=True)
    if not branch:
        raise Problem("Switch to a branch first.")
    for marker in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "sequencer"):
        if (repo / git(repo, "rev-parse", "--git-path", marker)).exists():
            raise Problem("Finish the pending Git operation in the project shell first.")
    return branch


def identity(repo):
    for key in ("name", "email"):
        if not git(repo, "config", "--get", "user." + key, optional=True):
            value = ask(f"Git {key} for this repository only")
            git(repo, "config", "--local", "user." + key, value)


RELEASE_HEADING = re.compile(
    r"^ {0,3}#{1,6}\s+(?:(?:release|version)\s+)?\[?v?"
    r"(\d+(?:\.\d+)+(?:-[\w.-]+)?(?:\+[\w.-]+)?)(?=\]|\s|$|:)",
    re.IGNORECASE,
)


def changelog_message(repo):
    """Read the first version heading in a newest-first changelog."""
    path = repo / "CHANGELOG.md"
    if not path.is_file() or path.is_symlink():
        return None
    try:
        with path.open(encoding="utf-8-sig") as changelog:
            for line in changelog:
                match = RELEASE_HEADING.match(line)
                if match:
                    return f"Release v{match[1]}"
    except (OSError, UnicodeError):
        pass
    return None


def commit(repo, changes):
    print("Selection includes the complete current contents of each chosen file.")
    print("For a rename, select both the deletion and the new file.")
    choice = ask("File numbers separated by spaces, 'all', or 'skip' to push existing commits").lower()
    if choice == "skip":
        return
    if choice == "all":
        selected = list(range(len(changes)))
    else:
        selected = sorted({int(n) - 1 for n in choice.replace(",", " ").split()})
        if not selected or selected[0] < 0 or selected[-1] >= len(changes):
            raise Problem("Invalid file selection.")
    paths = [changes[i][1] for i in selected]
    if len({path for _, path in changes}) != len(changes):
        raise Problem("A deleted file was recreated. Review it in the project shell first.")
    for i in selected:
        code, path = changes[i]
        if code[0] not in " ?" and code[1] != " ":
            raise Problem("Partially staged file. Review it in the project shell first.")
        print(f"  {code} {path!r}")
    message = changelog_message(repo) or ask("No release found in CHANGELOG.md. Commit message")
    confirm(f"Commit {len(paths)} file(s) with message {message!r}?")
    identity(repo)
    if status(repo) != changes:
        raise Problem("File list changed. Review again.")
    # commit --only reads tracked paths from the working tree, including deletions.
    new_files = [changes[i][1] for i in selected if changes[i][0] == "??"]
    if new_files:
        git(repo, "add", "--", *new_files, live=True)
    git(repo, "commit", "--only", "-m", message, "--", *paths, live=True)


def sync(repo, action):
    branch = branch_name(repo)
    remote = git(repo, "config", "--get", f"branch.{branch}.remote", optional=True) or "origin"
    target = git(repo, "config", "--get", f"branch.{branch}.merge", optional=True) or "refs/heads/" + branch
    if remote not in git(repo, "remote").splitlines() or not target.startswith("refs/heads/"):
        raise Problem("Configure a remote first using the project menu.")
    print(f"{repo.name}   {branch}   {action}   {remote}/{target[11:]}")
    if action == "pull":
        if status(repo):
            raise Problem("Commit or stash your local changes before pulling.")
        git(repo, "pull", "--ff-only", "--no-rebase", "--", remote, target, live=True)
    else:
        changes = files(repo)
        if changes:
            commit(repo, changes)
        if not git(repo, "rev-parse", "--verify", "HEAD", optional=True):
            raise Problem("Create a commit before pushing.")
        confirm(f"Push {branch} to {remote}/{target[11:]}?")
        git(repo, "push", "--set-upstream", "--", remote, f"refs/heads/{branch}:{target}", live=True)


def branches(repo):
    git(repo, "branch", "-avv", live=True)
    choice = input("[S] Switch   [N] New   [Enter] Back > ").strip().lower()
    if choice in ("s", "n"):
        if status(repo):
            raise Problem("Commit or stash changes before switching branches.")
        name = ask("Branch name")
        git(repo, "check-ref-format", "--branch", name)
        git(repo, "switch", "-c" if choice == "n" else "--", name, live=True)


def project_menu(repo):
    while True:
        print(f"\n  {repo.name}   {summary(repo)}\n  {repo}")
        print("  [1] Pull          [2] Commit and push   [3] Changed files")
        print("  [4] History       [5] Branches          [6] Configure origin")
        print("  [7] Open shell    [8] Forget GitHub PAT [B] Back")
        key = input("Choose > ").strip().lower()
        if key in ("b", ""):
            return
        if key in ("1", "2"):
            sync(repo, "pull" if key == "1" else "push")
        elif key == "3":
            files(repo)
        elif key == "4":
            git(repo, "log", "-20", "--oneline", "--decorate", live=True)
        elif key == "5":
            branches(repo)
        elif key == "6":
            configure(repo)
        elif key == "8":
            forget(repo)
        elif key == "7":
            print("Type exit to return to GitSynch.", flush=True)
            subprocess.run([os.environ.get("SHELL") or "/bin/sh", "-i"], cwd=repo)


def listing():
    print("\n  GIT SYNCH     ·     Projects\n")
    repos = list(projects().values())
    for i, repo in enumerate(repos, 1):
        try:
            info = summary(repo)
        except Problem as error:
            info = str(error)
        print(f"  [{i}] {repo.name:<20} {info}")
    if not repos:
        print("  No projects yet.")
    return repos


ERRORS = (Problem, OSError, ValueError, subprocess.CalledProcessError)


def main():
    if any(os.environ.get(k) for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")):
        raise Problem("Unset Git repository environment overrides before using GitSynch.")
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action")
    commands.add_parser("list")
    for action, arg in (("new", "name"), ("add", "folder"), ("clone", "url"),
                        ("forget", "project"), ("push", "project"), ("pull", "project"), ("status", "project")):
        sub = commands.add_parser(action)
        sub.add_argument("value", metavar=arg)
        if action == "clone":
            sub.add_argument("name", nargs="?")
    args = parser.parse_args()
    if args.action == "list":
        listing()
    elif args.action in ("new", "add", "clone"):
        setup(args.action, args.value, getattr(args, "name", None))
    elif args.action:
        repo = projects().get(args.value)
        if not repo:
            raise Problem("Unknown project. Run gitsynch list.")
        print(repo.name, summary(repo))
        if args.action == "forget":
            forget(repo)
        elif args.action == "status":
            files(repo)
        else:
            sync(repo, args.action)
    else:
        while True:
            repos = listing()
            print("\n  [N] New   [C] Clone   [A] Add existing   [R] Refresh   [Q] Quit")
            key = input("Choose > ").strip().lower()
            try:
                if key == "q":
                    return
                if key in ("n", "c", "a"):
                    setup({"n": "new", "c": "clone", "a": "add"}[key])
                elif key.isdecimal() and 1 <= int(key) <= len(repos):
                    project_menu(repos[int(key) - 1])
            except ERRORS as error:
                print(error, file=sys.stderr)


if __name__ == "__main__":
    try:
        main()
    except ERRORS as error:
        sys.exit(str(error))
    except (EOFError, KeyboardInterrupt):
        sys.exit("\nCancelled.")
