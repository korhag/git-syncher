# Git Syncher

A cross-platform desktop app to track many local Git projects from one place:
add folders, store per-project credentials in an encrypted vault, refresh all
statuses automatically or on demand, and resolve push/pull problems with guided choices
instead of raw Git error messages.

## Terminal version

On Linux servers, run `python3 console/gitsynch.py` from this checkout with Python 3.11+ and Git. The [console guide](console/README.md) explains how to install the `gitsynch` shortcut, select projects and push or pull. The console has its own local project list and encrypted GitHub sign-ins on supported Linux systems. It leaves the desktop vault untouched.

The instructions below cover the desktop app.

## Requirements

- Python 3.11+ (install will refuse 3.9/3.10 — those can only get Flet 0.28, which cannot start this app)
- [Git](https://git-scm.com/) installed and available on your `PATH`

On Raspberry Pi OS Bullseye / Debian 11 the system Python is 3.9. `./scripts/install.sh` will download a local Python 3.12 with [uv](https://docs.astral.sh/uv/) if needed, and install Flet from PyPI (not piwheels).

On Debian / Ubuntu / Raspberry Pi OS the installer also installs missing system packages with `sudo apt`: Git, GTK 3, and `at-spi2-core` (the accessibility bus). On Windows it uses `winget` to install Python 3.12 and Git when they are missing, then asks you to close the window and run the installer again so PATH is updated.

## Install (once)

**Windows** — double-click or from a terminal:

```bat
scripts\install.bat
```

**macOS / Linux:**

```bash
chmod +x run.sh scripts/install.sh   # once
./scripts/install.sh
```

This checks for Python and Git, creates `.venv`, upgrades pip, and installs dependencies. It also adds a **Git Syncher** icon to the Start Menu (Windows) or the application menu (Linux). The icon starts the app from this folder. Run the installer again if you move the folder. macOS does not get a menu icon.

### Raspberry Pi: `Atk-CRITICAL` on startup

If the terminal shows `atk_socket_embed: assertion 'plug_id != NULL' failed`, the accessibility bus is not running. Raspberry Pi OS sets `NO_AT_BRIDGE=1` at login when `at-spi2-core` is not installed, and the Flet window then prints that line. The app still works. `./scripts/install.sh` installs the package; **log out and back in (or reboot) once** afterwards so the warning stops. An already-open terminal keeps the old setting until you do.

## Run

**Windows:**

```bat
run.bat
```

**macOS / Linux:**

```bash
./run.sh
```

If `.venv` is missing or was created with Python 3.9 / old Flet, `run` will call the install script first.

On Windows and Linux you can also start it from the **Git Syncher** icon in the Start Menu or application menu after installing.

On Raspberry Pi OS, open **Applications → Programming → Git Syncher** or search for **Git Syncher**. The Linux installer registers the icon and menu entry for the current user. The app checks that entry on startup. If it goes missing, open `./run.sh` and choose **Settings → Repair app shortcut**. Reopen the menu and replace any old generic pin with the new entry.

On macOS, `./run.sh` opens the shared Flet viewer, so the Dock may show Flet's icon. A native macOS build uses the Git Syncher artwork from `assets/icon.png`. The source installer does not create a separate Mac application bundle.

On Windows, right-click **Git Syncher** in Start or right-click its running taskbar icon and choose **Pin to taskbar**. If you pinned an older version, unpin the old **Git Syncher** and **Flet description** buttons once. Open **Git Syncher** from Start so it can refresh the shortcut, then pin it again.

## Update

**Coming from v1.28.2 or earlier?** After getting this release, close the old app and start it once with `./run.sh` or `run.bat`. Unlock your vault as usual. On Linux, run `bash scripts/install.sh` first if you skipped an installer update.

1. Bring newer commits into the Git Syncher folder, for example with **Pull** on its project. The updater checks only this local folder. It checks on unlock, every minute while unlocked, after pulling the app project and when you click the dashboard footer.
2. Select **Update to v…** to review the version, local commit and release notes. Choose **Later** or **Update now**. Only approve code you trust with your unlocked vault. The app requires a newer committed version, a matching dated changelog entry and clean application files.
3. Git Syncher waits for project checks and builds a separate copy under `data/builds`. Changed requirements are installed in a separate environment and may need internet access to PyPI. If startup fails, keep using your current window and select **Retry update**.

The new desktop window opens on the dashboard with the same vault, window size and scroll position. The old window closes after the new one is ready. A private one-time pipe passes the unlocked vault key directly to the new process. The updater never saves the key or asks for the master password. Locking or opening the app normally still requires your password.

The launcher keeps the active and previous builds separate from the editable checkout and the vault files. Use the menu entry or run script on subsequent launches. Keep the original installation folder and its `.venv` in place.

## First launch

1. Create a **master password** — it encrypts that vault's PATs and project settings on this machine. You can keep more than one vault (each with its own password and projects) and create another from the opening screen. The app reopens the vault you used last.
2. Click **Add project**, pick a folder, and fill remote URL / username / email / PAT.
3. Use **Refresh** on the dashboard to check every project against Git.
4. Open a project for commit, pull, push, per-file compare, or discard.

### Checking projects

By default, Git Syncher checks local files and remotes when you unlock a vault
and every **5 minutes** while the dashboard is open, even when minimized.
Open the **Settings** gear on the dashboard, enter a whole number from **1 to
120** minutes, and click **Save**. The interval applies to all vaults on this
installation and persists across restarts.

Set **0** to skip both the unlock scan and periodic checks. You can still use
**Refresh** or open a project to check it. Git Syncher still checks for
unsynced work before closing.

The countdown starts over when a check finishes or you return to the dashboard.
Git Syncher skips scheduled checks during other Git operations and open dialogs.
Automatic checks fetch status without pulling or pushing changes.

Cards update as each check finishes and move only after all checks finish. Projects
with pending changes come first, followed by projects that need checking or setup,
then synced projects. Each group shows the newest file edit or commit first.
**Refresh** returns you to the top if any project needs syncing.

**Cancel** stops pending checks and keeps the results
already received. **Retry** checks just the affected project. Checks run for up to 45
seconds per project and 90 seconds for the dashboard. Closing allows up to 10 seconds
for checks after any active Git operation finishes. If a project is unsynced or could
not be verified, you can stay or close anyway.

**Local commit** and **Cloud commit** show the commit dates of your checkout and
the displayed remote branch in your computer's local time. When changes are pending,
**Uncommitted** shows the most recent file modification time. A copy or checkout
can also change this time. Deleted or unavailable files have no date and show a dash.
Open a project for commit IDs and the time of the last successful cloud check.
A cached cloud date comes from an earlier successful check during this session.

### Reviewing a commit

**Commit** opens a local preview with the newest changes first. **Compare** lets you
review individual files and return to your draft. The commit includes all changes,
including new files Git does not ignore and the latest versions of partially staged
files. If changes are detected when you confirm, review the updated list and confirm
again. Closing the preview leaves your files and staging area alone.

### Comparing versions

In Commit, **Compare** shows the last local commit alongside the file on disk.
On the project page, switch to **Cloud vs current file** to include commits waiting
to be pushed and differences fetched from the remote. The cloud date identifies
the commit and the check time tells you when the app verified it.

Each side has its own line numbers. **Added** lines appear only in the current
file. **Removed** lines appear only in the selected commit. **Modified** pairs
highlight the characters that changed. **Unchanged** lines provide context.

Use the arrows to jump between edits or expand the gaps beyond the three
surrounding lines. Closing Compare returns you to your draft.
On narrow screens each pair stacks vertically. Binary files and files over 1 MB
or 10,000 lines show an explanation. Long lines are shortened after 2,000
characters and large comparisons are paged.

### Working with projects

Pull makes this folder identical to Git, even if the local branch name is wrong (for example local `main` when Git only has `master`). It asks for confirmation only when local commits or files would be deleted. Push sends this computer to Git, and asks for confirmation only when that would overwrite commits already on Git. Discarding a file and other destructive actions still ask as well.

Open a project to see its branches as cards. The card for the branch this computer is on is highlighted. If Git has newer changes on that branch, the card says so and **Get update** makes this folder match it, asking only when local commits or files would be deleted. **Test on this computer** does the same for a branch you are not on. **Make winner** merges that branch into Git's default branch, keeps the winner's version where both changed the same lines, and updates Git. A checkbox (on by default) deletes the branch after it wins. **Discard branch** deletes a branch you no longer need on Git and on this computer, after you confirm. Git's default branch and the branch this computer is on cannot be discarded. In **Commit**, "Put this on a new branch" commits the change there and sends that branch to Git, for when you are not sure it belongs on the current branch yet.

## Security notes

- Vault files are gitignored. Never commit `data/vault.enc`, `data/vaults/`, or `data/vaults.json`.
- PATs are injected at HTTPS time via a temporary askpass helper — they are not written into `.git/config`.
- `user.name` / `user.email` are set with `git config --local` only for that repo.

## Changelog-aware commits

If a project has `CHANGELOG.md` / `Changelog.md` / `changelog.md`, the commit
dialog suggests a message from the newest version heading (Keep a Changelog or
simple `## v1.2.3` styles).

## Tests

```bash
pytest
```

## Uploading this app to Git

This repository is ready to push: source only, no secrets. Add it as a Syncher
project like any other folder once a remote exists.
