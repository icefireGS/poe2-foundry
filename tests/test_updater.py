"""The fork can inspect upstream releases but cannot install them in place."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import updater
from tests.server_harness import HttpServerTestCase


class ReadOnlyUpdaterTest(HttpServerTestCase):
    def test_release_metadata_only(self):
        release = {
            "tag_name": "v999.0.0",
            "body": "Release notes",
            "assets": [{"name": "update.zip", "browser_download_url": "https://example.invalid/update.zip"}],
        }
        with patch("updater._branch", return_value={"sha": "a" * 40}) as branch, \
                patch("updater.urllib.request.urlopen") as fetch:
            fetch.return_value.__enter__.return_value.read.return_value = json.dumps(release).encode()
            code, _, body = self.request("/api/update_check")
            self.assertEqual({c.args[:2] for c in branch.call_args_list}, {
                ("icefireGS/poe2-foundry", "custom"), ("11wonder/poe2-foundry", "main")})
            fetch.assert_called_once()
            self.assertEqual(fetch.call_args.args[0].full_url, updater.LATEST_RELEASE_API)
        self.assertEqual(code, 200)
        data = json.loads(body)
        self.assertTrue(data["has_update"])
        self.assertFalse(data["can_apply"])
        self.assertEqual(data["release_notes"], release["body"])
        self.assertNotIn("download_url", data)

    def test_legacy_requests_rejected(self):
        with patch("updater.urllib.request.urlopen") as fetch:
            for payload in ({}, {"download_url": "https://example.invalid/update.zip",
                                 "preserve_user_files": False}):
                code, _, body = self.request("/api/update_apply", "POST", payload)
                self.assertEqual(code, 403)
                self.assertEqual(json.loads(body)["error"], updater.UPDATE_DISABLED)
                with self.assertRaises(PermissionError):
                    updater.apply_update(**payload)
            fetch.assert_not_called()
        code, _, body = self.request("/api/update_status")
        self.assertEqual(code, 200)
        state = json.loads(body)
        self.assertFalse(state["running"])
        self.assertFalse(state["can_apply"])

    def test_page_has_no_install_action(self):
        code, headers, body = self.request("/")
        self.assertEqual(code, 200)
        html = self.decode(headers, body)
        self.assertIn(b"/api/update_check", html)
        for marker in (b"/api/update_apply", b"applyAppUpdate", b"confirmUpdateNow", b"upd-apply-btn"):
            self.assertNotIn(marker, html)

class ForkStartupTest(unittest.TestCase):
    def git(self, cwd, *args):
        return subprocess.check_output(["git", "-c", "user.email=test@example.invalid",
                                        "-c", "user.name=Test", "-c", "commit.gpgsign=false",
                                        *args], cwd=cwd, stderr=subprocess.PIPE, text=True).strip()

    def commit(self, cwd, name, text):
        (cwd / name).write_text(text, encoding="utf8")
        self.git(cwd, "add", "-f", name)
        self.git(cwd, "commit", "-qm", text)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.local = Path(tmp.name).resolve() / "local"
        self.remote = self.local.parent / "fork"
        self.remote.mkdir()
        self.git(self.remote, "init", "-q", "-b", "custom")
        self.commit(self.remote, ".gitignore", "private.txt")
        self.git(self.remote.parent, "clone", "-q", str(self.remote), "local")
        self.commit(self.remote, "code.txt", "custom update")
        self.target = self.git(self.remote, "rev-parse", "HEAD")
        self.git(self.remote, "checkout", "-qb", "main")
        self.commit(self.remote, "code.txt", "unreviewed")
        old = os.environ.get("P2F_AUTO_UPDATE")
        if old is None:
            self.addCleanup(os.environ.pop, "P2F_AUTO_UPDATE", None)
        else:
            self.addCleanup(os.environ.__setitem__, "P2F_AUTO_UPDATE", old)
        os.environ["P2F_AUTO_UPDATE"] = "1"
        for context in (patch.object(updater, "ROOT", self.local),
                        patch.object(updater, "FORK_URL", self.git(self.local, "remote", "get-url", "origin"))):
            context.start()
            self.addCleanup(context.stop)

    def test_only_custom_fast_forwards(self):
        changed, message = updater.update_on_start()
        self.assertTrue(changed, message)
        self.assertEqual(self.git(self.local, "rev-parse", "HEAD"), self.target)
        self.assertFalse(updater.update_on_start()[0])

    def test_skip_disabled_dirty_wrong_branch_or_remote(self):
        os.environ["P2F_AUTO_UPDATE"] = "0"
        self.assertFalse(updater.update_on_start()[0])
        os.environ["P2F_AUTO_UPDATE"] = "1"
        self.git(self.local, "checkout", "-qb", "main")
        self.assertFalse(updater.update_on_start()[0])
        self.git(self.local, "checkout", "custom")
        (self.local / ".gitignore").write_text("modified")
        self.assertFalse(updater.update_on_start()[0])
        self.git(self.local, "remote", "set-url", "origin", "https://example.invalid/other.git")
        self.assertIn("origin", updater.update_on_start()[1])

    def test_diverged_history_stays_intact(self):
        self.commit(self.local, "mine.txt", "local change")
        before = self.git(self.local, "rev-parse", "HEAD")
        self.assertFalse(updater.update_on_start()[0])
        self.assertEqual(before, self.git(self.local, "rev-parse", "HEAD"))

    def test_ignored_file_collision(self):
        self.git(self.remote, "checkout", "custom")
        self.commit(self.remote, "private.txt", "remote")
        private = self.local / "private.txt"
        private.write_text("mine")
        self.assertFalse(updater.update_on_start()[0])
        self.assertEqual(private.read_text(), "mine")
