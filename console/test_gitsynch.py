import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

APP = Path(__file__).resolve().with_name("gitsynch.py")


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux console integration tests")
class Console(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.env = dict(os.environ, HOME=temp.name, GIT_CONFIG_NOSYSTEM="1",
                        GIT_TERMINAL_PROMPT="0", XDG_CONFIG_HOME=temp.name)
        self.remote = self.home / "remote.git"
        self.git(self.home, "init", "--bare", "-b", "main", self.remote)
        self.repo = self.home / "projects/demo"
        self.cli("new", "demo", answers=f"{self.remote}\n")
        (self.repo / "one").write_text("1")
        self.cli("push", "demo", answers="all\nfirst\ny\nTester\ntest@example.org\ny\n")

    def git(self, cwd, *args):
        return subprocess.check_output(["git", *args], cwd=cwd, env=self.env, text=True,
                                       stderr=subprocess.STDOUT).strip()

    def cli(self, *args, answers="", fail=False):
        result = subprocess.run([APP, *args], cwd=self.home, env=self.env, input=answers,
                                text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.assertEqual(result.returncode != 0, fail, result.stdout)
        return result.stdout

    def test_changelog_commit(self):
        changelog = self.repo / "CHANGELOG.md"
        changelog.write_text("# Changelog\n## 1.1.0\n### Added\n- Example\n## 1.0.6\n")
        output = self.cli("push", "demo", answers="all\ny\ny\n")
        self.assertIn("Release v1.1.0", output)
        self.assertEqual(self.git(self.remote, "log", "-1", "--format=%s"), "Release v1.1.0")
        changelog.write_text("## [Unreleased]\n## [v2.0.0-rc.1] - 2026-12-23\n## 1.1.0\n")
        self.cli(answers="1\n2\nall\ny\ny\nb\nq\n")
        self.assertEqual(self.git(self.remote, "log", "-1", "--format=%s"), "Release v2.0.0-rc.1")

    def test_unreleased_fallback(self):
        (self.repo / "CHANGELOG.md").write_text("# Changelog\n## Unreleased\n")
        self.cli("push", "demo", answers="all\nManual message\ny\ny\n")
        self.assertEqual(self.git(self.remote, "log", "-1", "--format=%s"), "Manual message")

    def test_sync(self):
        self.cli("clone", self.remote, "other")
        other = self.repo.parent / "other"
        (other / "two").write_text("2")
        self.cli("push", "other", answers="all\nsecond\ny\nTester\na@b.c\ny\n")
        self.cli("pull", "demo")
        self.assertEqual((self.repo / "two").read_text(), "2")
        self.assertIn("clean", self.cli("status", "demo"))
        (self.repo / "two").write_text("edited")
        self.assertIn("stash", self.cli("pull", "demo", fail=True))
        self.cli("push", "demo", answers="all\nedit\nn\n", fail=True)
        self.assertEqual(self.git(self.repo, "log", "-1", "--format=%s"), "second")

    def test_selected(self):
        (self.repo / "one").write_text("modified")
        self.git(self.repo, "add", "one")
        (self.repo / "two file").write_text("2")
        self.cli("push", "demo", answers="2\nselected\ny\ny\n")
        self.assertEqual(self.git(self.repo, "diff", "--cached", "--name-only"), "one")
        self.assertEqual(self.git(self.remote, "show", "main:one"), "1")
        self.git(self.repo, "rm", "two file")
        self.cli("push", "demo", answers="2\ndelete\ny\ny\n")
        self.assertEqual(self.git(self.remote, "ls-tree", "--name-only", "main"), "one")

    def test_registration(self):
        extra = self.home / "outside"
        extra.mkdir()
        self.cli("add", extra, answers="y\n")
        self.assertIn("outside", self.cli("list"))
        self.cli("new", "../bad", fail=True)
        self.cli("clone", "https://user:secret@example.org/foo", fail=True)
        self.cli("pull", "outside", fail=True)
        self.cli("clone", self.home / "missing", fail=True)

    def test_branch(self):
        self.cli(answers="1\n5\nn\nfeature\nb\nq\n")
        self.assertEqual(self.git(self.repo, "branch", "--show-current"), "feature")

    def test_divergence(self):
        self.cli("clone", self.remote, "other")
        other = self.repo.parent / "other"
        (other / "two").write_text("2")
        self.cli("push", "other", answers="all\nsecond\ny\nTester\na@b.c\ny\n")
        (self.repo / "three").write_text("3")
        self.cli("push", "demo", answers="all\nthird\ny\ny\n", fail=True)
        before = self.git(self.repo, "rev-parse", "HEAD")
        self.cli("pull", "demo", fail=True)
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), before)
        self.assertFalse((self.repo / "two").exists())

    def test_pat_cache(self):
        from unittest.mock import patch
        with patch.object(sys, "path", [str(APP.parent), *sys.path]):
            import gitsynch
        with patch.dict(os.environ, self.env):
            git = ["git", *gitsynch.github_options(), "credential"]
        env = dict(self.env, GIT_TERMINAL_PROMPT="0")
        url = "https://github.com/example/demo.git"
        self.git(self.repo, "remote", "set-url", "origin", url)
        def credential(action, fields="", target=url):
            return subprocess.run([*git, action], cwd=self.repo, env=env, text=True,
                                  input=f"url={target}\n{fields}\n", capture_output=True)
        try:
            credential("approve", "username=example\npassword=fake-test-value\n").check_returncode()
            self.assertIn("password=fake-test-value", credential("fill").stdout)
            self.assertNotEqual(credential("fill", target=url+"other").returncode, 0)
            vault = self.home / ".local/share/gitsynch/credentials"
            if vault.exists():
                saved, = vault.iterdir()
                self.assertEqual(saved.stat().st_mode & 0o777, 0o600)
                self.assertNotIn(b"fake-test-value", saved.read_bytes())
                subprocess.run(["git", "credential-cache", "--socket=" +
                                str(self.home / ".cache/gitsynch/credentials.sock"), "exit"],
                               env=env, check=True)
                self.assertIn("password=fake-test-value", credential("fill").stdout)
                self.assertNotEqual(credential("fill", target=url+"other").returncode, 0)
            self.cli("forget", "demo")
            self.assertFalse(vault.exists() and list(vault.iterdir()))
            self.assertNotEqual(credential("fill").returncode, 0)
        finally:
            subprocess.run(["git", "credential-cache", "--socket=" +
                            str(self.home / ".cache/gitsynch/credentials.sock"), "exit"], env=env)
