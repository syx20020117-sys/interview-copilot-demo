"""Self-voice persistence checks using synthetic features in disposable directories."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from interview_copilot import speakers, storage, voiceprint


class VoiceprintTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "voiceprint.dpapi"
        self.vector = [0.6, 0.8]

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI")
    def test_windows_round_trip_replace_and_delete(self):
        self.assertIsNone(voiceprint.load(self.root))
        self.assertFalse(voiceprint.exists(self.root))
        voiceprint.save(self.root, self.vector)
        self.assertTrue(voiceprint.exists(self.root))
        self.assertEqual(voiceprint.load(self.root), self.vector)
        data = self.path.read_bytes()
        self.assertNotIn(speakers.MODEL_SHA256.encode(), data)
        self.assertNotIn(json.dumps(self.vector).encode(), data)
        voiceprint.save(self.root, [1.0, 0.0])
        self.assertEqual(voiceprint.load(self.root), [1.0, 0.0])
        self.assertEqual(list(self.root.iterdir()), [self.path])
        voiceprint.delete(self.root)
        voiceprint.delete(self.root)
        self.assertFalse(voiceprint.exists(self.root))
        self.assertIsNone(voiceprint.load(self.root))

    def test_invalid_vectors_rejected_before_writing_and_after_decryption(self):
        self.path.write_bytes(b"saved")
        with patch.object(storage, "_dpapi") as crypt:
            for bad in ([], [1], [1.0] + [0.0] * 4096, [0, 0], [1, 1],
                        [1, float("inf")], [float("nan"), 0], [True, 0], [1, "0"]):
                with self.subTest(value=str(bad)[:32]):
                    crypt.reset_mock()
                    with self.assertRaises(ValueError):
                        voiceprint.save(self.root, bad)
                    crypt.assert_not_called()
                    crypt.return_value = json.dumps({"model": speakers.MODEL_SHA256, "vector": bad}).encode()
                    with self.assertRaises(ValueError):
                        voiceprint.load(self.root)
                    crypt.assert_called_once_with(b"saved", decrypt=True)
        self.assertEqual(self.path.read_bytes(), b"saved")

    def test_corrupt_or_incompatible_file_is_not_replaced(self):
        self.path.write_bytes(b"saved")
        for record in (b"invalid", b"{}", b'{"model":"old","vector":[0.6,0.8]}'):
            with patch.object(storage, "_dpapi", return_value=record):
                with self.assertRaises(ValueError):
                    voiceprint.load(self.root)
        self.assertEqual(self.path.read_bytes(), b"saved")

    def test_encryption_or_replace_failure_preserves_old_record_and_cleans_temp(self):
        self.path.write_bytes(b"saved")
        with patch.object(storage, "_dpapi", side_effect=RuntimeError("private information")):
            for action, args in [(voiceprint.save, [self.vector]), (voiceprint.load, [])]:
                with self.assertRaises(ValueError) as failed:
                    action(self.root, *args)
                self.assertNotIn("private", str(failed.exception))
        with patch.object(storage, "_dpapi", return_value=b"encrypted"), \
                patch.object(Path, "replace", side_effect=PermissionError("private path")):
            with self.assertRaises(ValueError) as failed:
                voiceprint.save(self.root, self.vector)
            self.assertNotIn("private", str(failed.exception))
        self.assertEqual(self.path.read_bytes(), b"saved")
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_delete_only_removes_voiceprint(self):
        unrelated = self.root / "secrets.dpapi"
        unrelated.write_bytes(b"untouched")
        self.path.write_bytes(b"voice")
        voiceprint.delete(self.root)
        self.assertEqual(list(self.root.iterdir()), [unrelated])
