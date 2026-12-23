# GitSynch

Run `gitsynch` in a terminal. Select a project by number, then choose **1** to pull or **2** to review changes, commit and push. Use **7** for a shell in the project folder and type `exit` to return.

## Shortcuts

```sh
gitsynch list
gitsynch status mynote
gitsynch pull mynote
gitsynch push mynote
gitsynch new demo
gitsynch clone https://github.com/OWNER/REPO.git
gitsynch add ~/other-project
```

GitSynch discovers Git repositories directly under `~/projects` and saves extra folder paths in `~/.config/gitsynch/projects.json`. Choose distinct folder names. Clone accepts an optional destination name after the URL. Add can initialize an existing folder after confirmation.

## First push

For a new GitHub project, create an empty repository on GitHub and paste its URL during setup or use project option **6** later. For a repository that already has commits, use Clone. For HTTPS URLs starting with `https://github.com/`, enter your GitHub username and paste a personal access token at the hidden PAT prompt. GitHub account passwords do not work. For a fine-grained token, grant the target repository Contents read and write permission. Git remembers the repository URL in the remote configuration.

After successful GitHub HTTPS authentication, GitSynch saves your username and PAT per repository using user-scoped `systemd-creds` encryption under `~/.local/share/gitsynch/credentials/`. This works across restarts on the same machine and Linux account. Anyone able to run commands as that account can use the saved login. The desktop vault stays separate. On hosts without working `systemd-creds --user`, GitSynch warns and uses only the 24-hour memory cache.

Use option **8** or `gitsynch forget mynote` to clear both copies for origin before switching accounts. This leaves the repository URL intact. GitHub may require a new token when the old one expires or is revoked. Other hosts and SSH use your usual Git authentication. Keep credentials out of URLs. If Git has no configured name or email, GitSynch asks before committing and saves your answers in the selected repository.

GitSynch creates the commit message from the first version heading in the selected project’s root `CHANGELOG.md`. Keep releases newest first. For example, `## 1.1.0` becomes `Release v1.1.0`. It skips Unreleased, shows the message for confirmation and asks for a manual message only when it cannot find a version. It does not bump the version.

Choose file numbers separated by spaces, `all`, or `skip` to push existing commits. Review untracked files for secrets before selecting them. A rename appears as a deletion and an addition. Select both. Use the project shell for partial staging or conflict resolution. Commit and push have separate confirmations. Cancelling the push or failing authentication leaves the local commit in place.

Pull requires a clean working tree and a fast-forward. Push uses the current branch's upstream or the same branch name on origin. The branch comparison in the menu reflects the last fetched state. No background sync runs.

## Installation and tests

Requires Linux, Python 3.11+ and Git. The desktop dependencies are optional. From this folder, install once with the following commands if the launcher is missing.

```sh
mkdir -p ~/.local/bin
ln -s "$PWD/gitsynch.py" ~/.local/bin/gitsynch
python3 -B -m unittest -v
```
