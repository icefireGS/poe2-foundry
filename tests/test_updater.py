"""The fork can inspect upstream releases but cannot install them in place."""
import json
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
        with patch("updater.urllib.request.urlopen") as fetch:
            fetch.return_value.__enter__.return_value.read.return_value = json.dumps(release).encode()
            code, _, body = self.request("/api/update_check")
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
