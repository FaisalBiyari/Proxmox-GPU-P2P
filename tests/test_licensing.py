# SPDX-License-Identifier: MIT
"""Regression checks for project licensing boundaries; not legal clearance."""
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


audit = load("notice_inventory", "scripts/audit-firmware-notices.py")
profile = load("firmware_profile", "scripts/compile-rom-profile.py")


def git_blob_sha(data):
    return hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()


class LicensingTests(unittest.TestCase):
    def test_verbatim_upstream_license_documents(self):
        # Exact upstream Git blob IDs at the pinned SeaBIOS commit;
        # GPLv2 text from SPDX license-list-data v3.26.0.
        for name, sha in (
            ("GPL-3.0-only.txt", "94a9ed024d3859793618152ea559a168bbcbb5e2"),
            ("LGPL-3.0-only.txt", "fc8a5de7edf437cdc98a216370faf7c757279bcb"),
            ("GPL-2.0-only.txt", "17cb286430a4d8094e473d06bd7f50f40438ddba"),
        ):
            with self.subTest(name=name):
                self.assertEqual(git_blob_sha((ROOT / "LICENSES" / name).read_bytes()), sha)

    def test_mit_scope_and_notices(self):
        mit = (ROOT / "LICENSES/MIT.txt").read_text()
        self.assertEqual((ROOT / "LICENSE").read_text().split("\nScope:")[0].strip(), mit.strip())
        for path in ("LICENSING.md", "THIRD_PARTY_NOTICES.md"):
            self.assertIn(audit.BASE, (ROOT / path).read_text())

    def test_patch_and_generated_profile_license(self):
        patch_text = (ROOT / "patches/seabios/0001-pciinit-P2P-identity-BAR-placement.patch").read_text()
        self.assertIn("SPDX-License-Identifier: LGPL-3.0-only", patch_text)
        self.assertIn("Copyright (C) 2008  Kevin O'Connor", patch_text)
        self.assertIn("Copyright (C) 2006 Fabrice Bellard", patch_text)
        self.assertIn("Modified by Proxmox-GPU-P2P", patch_text)
        fixture = json.loads((ROOT / "tests/fixtures/synthetic-rom-profile.json").read_text())
        self.assertIn("SPDX-License-Identifier: LGPL-3.0-only", profile.render(fixture))
        self.assertIn("SPDX-License-Identifier: MIT", (ROOT / "scripts/compile-rom-profile.py").read_text())

    def test_binary_upload_requires_successful_private_run(self):
        workflow = (ROOT / ".github/workflows/build-rom.yml").read_text()
        self.assertIn("success() && github.event.repository.private == true", workflow)
        self.assertNotIn("if: always()", workflow)
        for variant in ("disabled", "synthetic"):
            self.assertIn(f"package-rom-source.sh seabios p2p {variant} artifacts", workflow)
            self.assertIn(f"seabios-p2p-{variant}-source.tar.gz", workflow)
        self.assertIn("sha256sum -c SHA256SUMS", workflow)

    def test_notice_inventory_does_not_guess_license(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.c").write_text("/* Copyright someone */\n/* licensed separately */\n")
            (root / "b.c").write_text("int example;\n")
            (root / "binary").write_bytes(b"\xff\xfe")
            def git(command, **kwargs):
                return audit.BASE + "\n" if command[-1] == "HEAD" else b"a.c\0b.c\0binary\0"
            with patch.object(audit.subprocess, "check_output", side_effect=git):
                result = audit.inventory(root)
            self.assertEqual(result["tracked_files"], 3)
            self.assertTrue(result["review_required"])
            self.assertEqual(len(result["files"][0]["notice_matches"]), 2)
            self.assertEqual(result["files"][1]["notice_matches"], [])
            self.assertFalse(result["files"][2]["text"])

    def test_notice_inventory_rejects_wrong_revision(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(audit.subprocess, "check_output", return_value="wrong\n"):
                with self.assertRaisesRegex(ValueError, "unexpected upstream"):
                    audit.inventory(Path(tmp))


if __name__ == "__main__":
    unittest.main()
