# Changelog

All notable changes to Git Syncher will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.32.0] - 2026-12-23

### Added

- GitSynch for Linux now remembers GitHub usernames and tokens across restarts using encrypted storage tied to your Linux account on supported systems.

### Changed

- Forget GitHub PAT clears both the encrypted login and the temporary cache for the selected origin.

## [1.31.0] - 2026-12-23

### Added

- Manage projects from a Linux terminal with GitSynch. Create, clone or register repositories, review files, switch branches and pull fast-forward updates.
- Preview commit messages from each project's changelog and confirm commits and pushes separately.
- Enter GitHub tokens at a hidden prompt and reuse them through a separate in-memory cache for up to 24 hours.

## [1.30.0] - 2026-12-22

### Added

- Browse project folders inside Git Syncher on Windows, macOS and Linux. Resize or expand the picker, filter folders, paste a path or create a new folder.
- Click once to select a folder or double-click to open it. Check the full path before confirming.

### Fixed

- Switching back to Git Syncher brings the picker back with it. Cancel or press Escape to return to the project form even while a slow drive loads.

## [1.29.0] - 2026-12-20

### Added

- Check the local Git Syncher folder for newer releases and review their notes from the dashboard.
- Prepare updates separately and switch windows with the current vault unlocked. If preparation or startup fails, keep working in the original window.
- Repair the application menu shortcut from Settings and find Git Syncher under Programming on Raspberry Pi OS.

### Changed

- The app updater no longer pulls from a remote. Use the usual project Pull action or update the folder yourself.

## [1.28.2] - 2026-12-20

### Fixed

- Raspberry Pi OS and Linux now associate the running window with the Git Syncher menu icon. Startup repairs outdated launchers automatically.
- Windows now has ten icon sizes for clearer taskbar and Start Menu icons at different display scales.
- The macOS installer now shows the correct launch instructions for the shared Flet viewer.

## [1.28.1] - 2026-12-20

### Fixed

- Project actions stay visible on small screens, with the recommended action highlighted. Local and cloud commits sit side by side when space allows.
- Pull and other destructive confirmations now fit short windows and keep their buttons visible while you scroll.

## [1.28.0] - 2026-12-19

### Added

- The dashboard now checks repository status every 5 minutes by default. Open **Settings** to choose 1–120 minutes for all vaults, or set 0 to skip automatic checks and the scan on unlock. The check before closing stays on.

## [1.27.0] - 2026-12-15

### Added

- Project cards now show pending work first and synced projects last, with the newest activity first in each group. Refresh brings you back to the top when there’s work to do.

## [1.26.0] - 2026-12-13

### Added

- Compare shows the committed and current file side by side, with highlighted edits, line numbers, change navigation and expandable context. Narrow windows show Before and After stacked.
- On the project page, switch between the local commit and the last verified cloud commit, including files that differ only in the cloud.

## [1.25.0] - 2026-12-13

### Added

- Cards and project details show the latest modification time of uncommitted files alongside the local and cloud commit dates.
- Review all pending files, their change types and dates before committing. Compare individual files without losing your message or branch choice.
- If files or the current branch change while you review them, Commit shows the updated list and asks you to confirm again.

## [1.24.0] - 2026-12-13

### Added

- Project cards update individually during refresh. Cancel outstanding checks or retry a single project.
- Local and Cloud show the latest commit dates. Open a project for commit IDs and the last successful cloud check.

### Fixed

- Slow Git checks time out and release the app. Closing waits up to ten seconds for status checks and warns about unverified projects.
- Failed cloud checks no longer show cached results as synced. Returning to the dashboard keeps completed checks.

## [1.23.2] - 2026-11-24

### Fixed

- On Windows, Git Syncher uses the same icon in Start, on the window, and on the taskbar. Pinning it opens Git Syncher again, and launching a second time restores the existing window.

## [1.23.1] - 2026-11-24

### Fixed

- Add project keeps the Initialize Git checkbox and Save feedback visible while the form scrolls.

## [1.23.0] - 2026-10-31

### Added

- Branch cards can discard a branch you no longer need. After you confirm, it is deleted on Git and on this computer. Git's default branch and the branch you are on cannot be discarded

## [1.22.0] - 2026-10-31

### Added

- Branches on the project page are cards. The branch this computer is on is highlighted
- When Git has newer changes on the branch you are testing, that card says so and offers **Get update**
- Commit can put the change on a new branch and send it to Git, for when you are not sure it should land on the current branch yet

## [1.21.0] - 2026-10-31

### Added

- The project page lists that repo's branches. **Test on this computer** makes this folder match a branch. **Make winner** merges that branch into Git's default branch — where both changed the same lines, the winner's version is used — then updates Git. You can delete the branch after it wins

## [1.20.0] - 2026-10-20

### Changed

- Pull makes this folder identical to Git, including when the local branch name does not exist on Git (for example local `main` and Git `master`). It asks once, and only when local commits or files would be deleted
- If Push is rejected because Git has commits this computer does not have, one confirmation overwrites Git with this computer

### Removed

- Stash-then-pull and discard-then-pull choices. Pull itself replaces this computer with Git when you confirm

## [1.19.0] - 2026-10-20

### Added

- The opening screen lets you pick a vault or create a new one. Each vault has its own password and its own projects
- The app remembers the last vault and asks for that password the next time it starts

### Changed

- An existing vault is kept and shown as a vault named Default

## [1.18.0] - 2026-10-19

### Added

- Project cards that are not synced with Git get a colored border (commit, push, pull, merge, missing, and the rest), so the ones that need attention stand out

### Changed

- The dashboard shows projects as a grid of cards that adds columns as the window gets wider, instead of one full-width row per project

## [1.17.0] - 2026-10-19

### Added

- Install adds a **Git Syncher** icon to the Start Menu on Windows and the application menu on Linux. It starts the app from this folder
- The dashboard restart button downloads the latest Git Syncher from Git, reinstalls dependencies when they changed, refreshes that icon, then starts the new version. If the download fails, you can restart the current version anyway

### Changed

- Restart no longer only relaunches the copy already on disk. It updates from Git first

## [1.16.0] - 2026-10-02

### Added

- The installer now installs missing system pieces: on Linux, Git, GTK, and the accessibility bus (`at-spi2-core`) via apt; on Windows, Python 3.12 and Git via winget when they are not already there

### Changed

- Install scripts live in `scripts/` (`./scripts/install.sh`, `scripts\install.bat`). `run.sh` / `run.bat` call them from there
- Python packages are pinned to the versions checked on Raspberry Pi OS (Flet 0.86.5, cryptography 50.0.1, pytest 9.1.1)

### Fixed

- Raspberry Pi no longer prints `Atk-CRITICAL ... atk_socket_embed` when the app starts, once `at-spi2-core` is installed and you log out and back in (or reboot) once

## [1.15.2] - 2026-09-14

### Fixed

- **Discard local then pull** (after the confirmation checkbox) now resets this folder to Git: local commits and unsaved files are thrown away, then the folder matches GitHub. Git online is not changed. A plain Pull uses `--ff-only` so Git no longer blocks with the pull.rebase hint

## [1.15.1] - 2026-09-14

### Fixed

- Copy all / Copy no longer crash with `'Page' object has no attribute 'set_clipboard'` on Flet 0.80+ (Raspberry Pi). Paths still appear in a selectable dialog if the clipboard is unavailable

## [1.15.0] - 2026-09-14

### Added

- **Copy all** on the project file list (and **Copy** per group) copies each path, one per line, so you can paste into a text file or `.gitignore`
- When this computer and Git differ, files are grouped as **Only on this computer**, **Only on Git**, or **On both, different** — including after Merge/Resolve when the working tree is clean

## [1.14.0] - 2026-09-07

### Added

- Closing the window runs one last Refresh, then warns if any repositories are still unsynced. **Stay and sync** cancels close so you can keep working; **Close anyway** exits

## [1.13.4] - 2026-09-06

### Fixed

- Project cards and the project screen no longer paint a huge grey box on small displays (wrapping rows cannot use `expand`)
- Card actions, path, and status stay visible; the project screen shows title, tools, and Commit/Pull/Push instead of a blank page

## [1.13.3] - 2026-09-06

### Fixed

- Add/Edit project **Folder path** can be typed by hand (`~/…` is expanded)
- Browse uses the system folder dialog (Zenity on Linux) so it works on Raspberry Pi / VNC, instead of Flet’s FilePicker which often never opens

## [1.13.2] - 2026-09-06

### Fixed

- Window and dialogs shrink to the monitor (and maximize on compact displays) so a Raspberry Pi or other small screen is no longer cropped
- Unlock, dashboard, and project screens scroll or wrap instead of clipping buttons and form fields

## [1.13.1] - 2026-09-06

### Fixed

- Starting the app no longer crashes with `module 'flet' has no attribute 'run'` when `.venv` was created with Python 3.9 (that Python can only install Flet 0.28)

### Changed

- Install requires Python 3.11+ and Flet 0.80+; Linux/macOS can fetch a local Python 3.12 with uv when the system interpreter is too old
- Flet is installed from PyPI so Raspberry Pi piwheels cannot substitute a broken `flet-web` package

## [1.13.0] - 2026-09-02

### Added

- Add project **From Git** tab clones a remote into an empty folder (account, URL, PAT, and branch), then adds the dashboard card

## [1.12.2] - 2026-09-02

### Fixed

- Empty Git remotes (no branches yet) suggest **Commit** then **Push**, instead of **Resolve**
- First Push uses `git push -u` and no longer deadlocks on `--force-with-lease` when Git has no branch to overwrite
- Pushing with no local commits asks you to commit first, instead of claiming the remote already has work
- New / empty remotes use **main** (not master) unless the folder already has a real local branch
- Add/Edit project dialog is taller and scrollable so the Initialize checkbox and status text stay reachable
- Account picker uses the Flet select event so Git username and email fill as soon as you pick an account

## [1.12.1] - 2026-08-18

### Changed

- Adding a folder that is already on the dashboard for that branch **updates** that card instead of blocking with an error

### Fixed

- Account picker fills Git username and email as soon as you select an account

## [1.12.0] - 2026-08-18

### Changed

- Add/Edit project dialog is larger, fields align in one column, and **Account picker** is at the top (fills Git username and email)

## [1.11.5] - 2026-08-18

### Fixed

- Saving a Git account closes the Add/Edit form (the success toast no longer keeps that dialog open)
- Refresh and other Git work no longer flash command-prompt windows on Windows

## [1.11.4] - 2026-08-18

### Fixed

- Unlock vault accepts typing and clicks again (version footer no longer covers the form)
- A second launch no longer starts another Flet window that froze the first Unlock screen

## [1.11.3] - 2026-08-18

### Fixed

- Unlock no longer freezes after Restart (new instance launches with pythonw, not CREATE_NO_WINDOW)
- Restart / run.bat no longer leave an empty command prompt open

## [1.11.2] - 2026-08-18

### Added

- Unlock screen footer shows the app version (e.g. v1.11.2)

### Fixed

- Restart no longer leaves the old window open or opens an extra command prompt

## [1.11.1] - 2026-08-18

### Fixed

- Restart closes the current window after launching the new instance (no leftover dialog or old process)

## [1.11.0] - 2026-08-18

### Added

- Saved **Git accounts** in the vault (label, username, email) — manage them from the dashboard **Accounts** button
- **Git account** picker in Add/Edit project autofills username and email from a saved identity

## [1.10.1] - 2026-08-18

### Added

- Dashboard footer shows the current app version (e.g. v1.10.1)

## [1.10.0] - 2026-08-17

### Added

- Empty Git remotes (no branches yet) can be added using **main** / **master** (or Git’s `init.defaultBranch`) for the first push

### Changed

- Refreshing branches on an empty remote offers default names instead of blocking with “No branches found”
- Saving a project no longer requires picking a branch first — it falls back to the local branch or **main**

### Fixed

- Checkout no longer fails when `origin/<branch>` does not exist yet — local branch is prepared so Push can create it

## [1.9.0] - 2026-08-17

### Added

- Dashboard cards have **Edit** and **Remove** so you can fix or drop a project without opening it
- Loading overlay with spinner while Refresh, Save, Pull, Push, and other Git work runs
- Vault uniqueness: the same folder + default branch cannot be added twice

### Changed

- Opening a project paints the detail screen first, then loads Git status in the background
- Unlock collapses existing duplicate folder+branch entries automatically (keeps the first)

### Fixed

- Extra clicks on Save could add the same project multiple times before Git finished

## [1.8.0] - 2026-08-17

### Changed

- Merge dialogs spell out **after merge** and **after push**: which branch keeps which Changelog version (`v…`), that GitHub `main` can stay old until you update it, and that the card’s Git line is the website default
- Confirm screens repeat the same After table so ① / ② / Match / Overwrite are not just direction labels

## [1.7.4] - 2026-08-17

### Added

- Only one Git Syncher window at a time — a second launch shows “Already running” and exits
- Restart releases the instance lock before starting a new process so the new window can open

## [1.7.3] - 2026-08-17

### Changed

- Merge dialogs spell out **Now** (this computer vs Git, branch + version), what merges into what, and the **After** result (which branch you stay on, what Git gets)
- Confirms repeat the same short After / Git online lines so the direction is clear before you run it

## [1.7.2] - 2026-08-17

### Added

- Unlock screen **Start over** when the vault is empty or damaged — removes the broken file and lets you create a new vault (keeps `vault.enc.bak` if present)
- Damaged vault is detected on open (before Unlock), so recovery buttons show immediately

## [1.7.1] - 2026-08-17

### Added

- Vault saves write to a temp file then replace atomically, and keep `data/vault.enc.bak`
- Unlock screen **Restore backup** when the vault is empty/damaged and a backup exists

### Fixed

- Empty or truncated `vault.enc` (e.g. after a crash mid-save) no longer shows a cryptic JSON error — clear recovery message instead

## [1.7.0] - 2026-08-17

### Added

- Dashboard cards show **This computer** vs **Git** on two lines when they differ (branch + Changelog version)
- **Merge** action with direction picker: bring Git into this computer, or send this computer into Git (real `git merge`, then push when sending)
- Merge conflicts open the existing file-by-file resolve path (no auto-resolve)

### Changed

- When histories diverge, the suggested chip is **Merge** instead of only Resolve; overwrite / match-Git remain as destructive options in the same dialog

## [1.6.0] - 2026-08-17

### Added

- Saving a Default branch in Edit project **checks out** that branch (from `origin/<name>`) so picking **main** actually switches this computer off **master**

### Changed

- Overwrite remote (force push) also updates Git’s **default** branch when it differs from the current branch (so the website matches this computer)
- Resolve / overwrite confirmations name **master** vs **main** when those differ

### Fixed

- Refresh no longer overwrites the saved Default branch with whatever branch the folder happens to be on

## [1.5.0] - 2026-08-17

### Added

- Add/Edit project: **Refresh** next to Default branch loads real branch names from the Git remote (using the URL and PAT you entered) so you can pick instead of guessing `main`

### Changed

- New projects no longer prefill Default branch as `main`; click refresh to load branches from Git

## [1.4.0] - 2026-08-17

### Changed

- Status compares this computer to Git’s **default branch** (`origin/HEAD`), not only `origin/<current branch>`
- Globe opens the remote at `/tree/<branch>` so the browser matches the branch on the card
- **Make this computer match Git** resets to the remote **default** branch first (e.g. `origin/main`)

### Fixed

- No longer reports **Synced** when on `master` matching `origin/master` while GitHub’s default (`main`) has different commits
- Missing `origin/<current branch>` no longer looks like a clean sync (suggests Resolve instead)

## [1.3.0] - 2026-08-17

### Added

- Project detail shows **This computer** Changelog version, **Git (latest commit)** Changelog version, and **Git tag** side by side
- Globe icon next to the folder icon to open the Git remote in the browser
- Changelog rule: every change ships as a dated version (no Unreleased holding pen)

### Fixed

- Git command output is decoded as UTF-8 on Windows (no more crash when Changelog has special characters)

## [1.2.0] - 2026-08-17

### Added

- Cursor rule requiring Changelog updates with every meaningful change
- Open project folder in Explorer / Finder from the dashboard card and project detail
- Restart button on the dashboard (relaunches via `run.bat` / `run.sh`, then exits)

### Changed

- Dashboard project rows are denser (two-line layout: name/branch/actions, then path/status)

## [1.1.0] - 2026-08-17

### Added

- Plain-English status lines (this computer vs Git) instead of arrows / “ahead of tag”
- Pull uses the branch you are on; missing remote-ref dialog with a **Pull current branch** next step
- When there is no Changelog version: suggest next version from the latest Git tag on Commit and Push
- Push dialog option to **Push and tag** with an editable suggested version
- **Make this computer match Git** — fetch + hard-reset to origin + clean (remote unchanged)
- `install.bat` / `install.sh` and `run.bat` / `run.sh` for setup and launch

### Changed

- Unrelated-histories and Resolve dialogs lead with match-Git, not force-push only
- Destructive actions still require an explicit confirmation checkbox

### Fixed

- Pull no longer prefers a stale stored `main` when the current branch is `master`
- Missing remote ref is no longer a generic Retry / Cancel dead end

## [1.0.0] - 2026-08-17

### Added

- Encrypted vault for projects and PATs (master password)
- Add / edit projects with remote, identity, and PAT
- Dashboard Refresh for all projects
- Guided push / pull / commit with choice dialogs instead of raw Git errors
- Per-file compare and discard
- Changelog.md version suggestion on commit
