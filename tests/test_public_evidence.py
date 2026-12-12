# SPDX-License-Identifier: MIT
"""Archive helper tests use a synthetic API and never contact GitHub."""
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "archive_evidence", ROOT / "scripts/archive-historical-evidence.py")
archive = importlib.util.module_from_spec(spec)
spec.loader.exec_module(archive)


def item(ident, payload=b"mock archive", *, expires="2027-01-01T00:00:00Z", expired=False):
    return {"id": ident, "name": "../../not-a-path", "expired": expired,
            "expires_at": expires, "size_in_bytes": len(payload),
            "size": len(payload), "digest": "sha256:" + hashlib.sha256(payload).hexdigest()}


class PublicEvidenceTests(unittest.TestCase):
    def test_inventory_prioritizes_expiry_and_excludes_expired(self):
        a = item(1, expires="2027-01-01T00:00:00Z")
        b = item(2, expires="2026-12-14T00:00:00Z")
        c = item(3, expired=True)
        self.assertEqual(archive.entries([{"total_count": 3, "artifacts": [a]},
                                         {"total_count": 3, "artifacts": [b, c]}]), [b, a])

    def test_inventory_refuses_duplicate_and_incomplete_pages(self):
        for page in ({"total_count": 2, "artifacts": [item(1), item(1)]},
                     {"total_count": 2, "artifacts": [item(1)]}):
            with self.subTest(page=page), self.assertRaises(ValueError):
                archive.entries([page])

    def test_archive_verifies_bytes_without_using_untrusted_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def api(endpoint, *, output, binary):
                self.assertEqual(endpoint, archive.BASE + "/actions/artifacts/7/zip")
                self.assertTrue(binary)
                output.write(b"mock archive")
            record = archive.save_item(root, item(7), "artifact", api)
            self.assertTrue(record["verified"])
            self.assertEqual(list(root.iterdir()), [root / "artifact-7.zip"])
            self.assertEqual((root / "artifact-7.zip").read_bytes(), b"mock archive")

    def test_archive_never_marks_mismatch_or_missing_digest_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def api(endpoint, *, output, binary):
                output.write(b"mock archivE")
            wrong = item(7)
            missing = item(8)
            missing["digest"] = None
            for entry in (wrong, missing):
                record = archive.save_item(root, entry, "artifact", api)
                self.assertFalse(record["verified"])
                self.assertFalse((root / f"artifact-{entry['id']}.zip").exists())
                self.assertTrue((root / record["unverified_file"]).exists())

    def test_archive_preserves_existing_verified_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            final = root / "artifact-7.zip"
            final.write_bytes(b"previous")
            with self.assertRaises(ValueError):
                archive.save_item(root, item(7), "artifact", lambda *a, **k: None)
            self.assertEqual(final.read_bytes(), b"previous")

    def test_complete_archive_records_tag_and_all_verified_items(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            calls = []
            def api(endpoint, *, output=None, paginate=False, binary=False):
                calls.append(endpoint)
                if output is not None:
                    self.assertTrue(binary)
                    output.write(b"mock archive")
                    return None
                if "/actions/artifacts?" in endpoint:
                    self.assertTrue(paginate)
                    value = [{"total_count": 1, "artifacts": [item(7)]}]
                elif "/releases/tags/" in endpoint:
                    value = {"id": archive.RELEASE_ID, "tag_name": archive.TAG,
                             "assets": [item(801513247), item(801513216)]}
                else:
                    value = {"object": {"type": "commit", "sha": archive.TAG_SHA}}
                return json.dumps(value).encode()
            self.assertTrue(archive.archive(root, api))
            receipt = json.loads((root / "receipt.json").read_text())
            self.assertTrue(receipt["complete"])
            self.assertEqual(len(receipt["records"]), 3)
            self.assertEqual(calls[1], archive.BASE + "/actions/artifacts/7/zip")

    def test_changed_tag_blocks_release_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def api(endpoint, **kwargs):
                if "/actions/artifacts?" in endpoint:
                    value = [{"total_count": 0, "artifacts": []}]
                elif "/releases/tags/" in endpoint:
                    value = {"id": archive.RELEASE_ID, "tag_name": archive.TAG, "assets": []}
                else:
                    value = {"object": {"type": "commit", "sha": "wrong"}}
                return json.dumps(value).encode()
            with self.assertRaisesRegex(ValueError, "identity changed"):
                archive.archive(root, api)
            self.assertFalse((root / "receipt.json").exists())

    def test_api_only_uses_get_and_explicit_github_host(self):
        with patch.object(archive.subprocess, "run") as run:
            archive.api("repos/example/example/actions/artifacts", paginate=True)
            argv = run.call_args.args[0]
            self.assertEqual(argv[:6], ["gh", "api", "--hostname", "github.com", "--method", "GET"])
            self.assertEqual(argv[-2:], ["--paginate", "--slurp"])
            self.assertTrue(run.call_args.kwargs["check"])

    def test_destination_refuses_root_and_nonprivate_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp)
            with patch.object(archive.os, "geteuid", return_value=0):
                with self.assertRaisesRegex(ValueError, "unprivileged"):
                    archive.destination(parent / "root-refused")
            parent.chmod(0o755)
            with patch.object(archive.os, "geteuid", return_value=12345):
                with self.assertRaisesRegex(ValueError, "0700"):
                    archive.destination(parent / "unsafe")
            self.assertFalse((parent / "unsafe").exists())
