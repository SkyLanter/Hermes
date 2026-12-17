#!/usr/bin/env python3
"""B3 tests: credential-bearing backup is out of C:\\AI\\shared, ACL-restricted, not in
git, and the rollback scheme never copies secrets into tuning backups."""
import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import protected_backup as pb  # noqa: E402

REAL_PROTECTED = Path(r"C:\Users\skyla\HermesProtectedBackups\config-20261216-235515\config.yaml")
OLD_POINTER_DIR = Path(r"C:\AI\shared\hermes-tuning\b\backups\config-20261216-235515")
TUNING_BACKUPS = Path(r"C:\AI\shared\hermes-tuning\b\backups")

FAKE_CONFIG = ("model: x\r\n"
               "mcp:\r\n  - name: gh\r\n    headers:\r\n      Authorization: Bearer superSecretToken12345\r\n"
               "api_key: sk-FAKEsecret000000000000\r\n"
               "dashboard:\r\n  password_hash: $2b$12$abcdefghijklmnopqrstuv\r\n  secret: anotherSecretValue\r\n"
               "max_turns: 400\r\n")


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class ProtectedBackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="b3-prot-"))
        self.cfg = self.tmp / "config.yaml"
        self.cfg.write_text(FAKE_CONFIG, encoding="utf-8", newline="")
        self.prot = self.tmp / "protected"
        self.tune = self.tmp / "tuning-backups"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_redacted_copy_has_no_secret_and_protected_is_byte_exact(self):
        res = pb.backup_profile_config(self.cfg, "config-test", protected_root=self.prot,
                                       tuning_backups=self.tune)
        prot_file = Path(res["protected_path"])
        self.assertEqual(sha(prot_file), sha(self.cfg), "protected copy must be byte-exact")
        red = Path(res["redacted_path"]).read_text(encoding="utf-8")
        for secret in ("superSecretToken12345", "sk-FAKEsecret000000000000", "$2b$12$abcdefghijklmnopqrstuv",
                       "anotherSecretValue"):
            self.assertNotIn(secret, red)
            self.assertNotIn(secret, Path(res["pointer_path"]).read_text(encoding="utf-8"))
            self.assertNotIn(secret, Path(res["tuning_dir"], "manifest.json").read_text(encoding="utf-8"))
        self.assertIn(pb.REDACTED, red)
        self.assertIn("max_turns: 400", red)
        man = json.loads(Path(res["tuning_dir"], "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(man["protected_path"], str(prot_file))
        self.assertEqual(man["protected_sha256"], sha(prot_file))
        self.assertNotIn("superSecret", json.dumps(res))

    def test_acl_restricted_to_user_and_system(self):
        res = pb.backup_profile_config(self.cfg, "config-acl", protected_root=self.prot,
                                       tuning_backups=self.tune)
        if os.name != "nt":
            self.skipTest("icacls only on Windows")
        ok_dir, lines_dir = pb.acl_ok(self.prot / "config-acl")
        ok_file, lines_file = pb.acl_ok(res["protected_path"])
        self.assertTrue(ok_dir, lines_dir)
        self.assertTrue(ok_file, lines_file)
        low = "\n".join(lines_dir + lines_file).lower()
        self.assertNotIn("everyone", low)
        self.assertNotIn("builtin\\users", low)
        self.assertIn("system", low)
        self.assertIn("skyla", low)

    def test_restore_roundtrip_and_refuses_redacted_copy(self):
        res = pb.backup_profile_config(self.cfg, "config-restore", protected_root=self.prot,
                                       tuning_backups=self.tune)
        out = pb.restore_profile_config(self.cfg, res["protected_path"])
        self.assertTrue(out["sha256_match"])
        self.assertEqual(sha(self.cfg), res["protected_sha256"])
        with self.assertRaises(ValueError):
            pb.restore_profile_config(self.cfg, res["redacted_path"])

    def test_bad_label_refused(self):
        for bad in ("../escape", "a b", "", "x/y"):
            with self.assertRaises(ValueError, msg=bad):
                pb.backup_profile_config(self.cfg, bad, protected_root=self.prot, tuning_backups=self.tune)


class LiveB3StateTests(unittest.TestCase):
    """State of this machine after B3: old path is a pointer only, protected copy exists,
    ACL restricted, and no tuning backup holds the same bytes as the protected original."""

    @unittest.skipUnless(REAL_PROTECTED.exists(), "protected backup not present on this machine")
    def test_old_path_gone_pointer_only(self):
        self.assertFalse((OLD_POINTER_DIR / "config.yaml").exists(), "credential copy still at old path")
        self.assertFalse((OLD_POINTER_DIR / "config.redacted.yaml").exists())
        ptr = OLD_POINTER_DIR / "README.md"
        self.assertTrue(ptr.is_file(), "README pointer missing at old path")
        text = ptr.read_text(encoding="utf-8")
        self.assertIn(str(REAL_PROTECTED), text)
        self.assertNotIn("sk-", text)

    @unittest.skipUnless(REAL_PROTECTED.exists(), "protected backup not present on this machine")
    def test_protected_path_exists_with_restricted_acl(self):
        self.assertTrue(REAL_PROTECTED.is_file())
        if os.name == "nt":
            ok, lines = pb.acl_ok(REAL_PROTECTED.parent)
            self.assertTrue(ok, lines)
            ok2, lines2 = pb.acl_ok(REAL_PROTECTED)
            self.assertTrue(ok2, lines2)
            joined = "\n".join(lines + lines2).lower()
            self.assertNotIn("everyone", joined)
            self.assertNotIn("builtin\\users", joined)
            self.assertIn("system", joined)

    @unittest.skipUnless(REAL_PROTECTED.exists(), "protected backup not present on this machine")
    def test_no_tuning_backup_duplicates_the_protected_bytes(self):
        want = sha(REAL_PROTECTED)
        hits = []
        if TUNING_BACKUPS.is_dir():
            for p in TUNING_BACKUPS.rglob("*"):
                if p.is_file() and p.stat().st_size == REAL_PROTECTED.stat().st_size:
                    try:
                        if sha(p) == want:
                            hits.append(str(p))
                    except OSError:
                        pass
        self.assertEqual(hits, [], f"protected config duplicated inside tuning backups: {hits}")
        self.assertTrue((TUNING_BACKUPS / "config-20261216-235515" / "README.md").is_file())


if __name__ == "__main__":
    unittest.main(verbosity=2)
