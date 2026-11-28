import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from facelock_core import EMPTY, OWNER, STRANGER, Config, Guard, classify_check, classify_frame  # noqa: E402


class ClassifyTests(unittest.TestCase):
    def test_frame(self):
        self.assertEqual(classify_frame([], 0.38), EMPTY)
        self.assertEqual(classify_frame([0.1], 0.38), STRANGER)
        self.assertEqual(classify_frame([0.6], 0.38), OWNER)
        # You and someone else together count as you.
        self.assertEqual(classify_frame([0.1, 0.6], 0.38), OWNER)
        self.assertEqual(classify_frame([0.38], 0.38), OWNER)

    def test_check_leans_towards_owner(self):
        self.assertEqual(classify_check([STRANGER, STRANGER, OWNER]), OWNER)
        self.assertEqual(classify_check([STRANGER, STRANGER, EMPTY]), STRANGER)
        self.assertEqual(classify_check([STRANGER, EMPTY, EMPTY]), EMPTY)
        self.assertEqual(classify_check([STRANGER, EMPTY, STRANGER, EMPTY]), STRANGER)
        self.assertEqual(classify_check([]), EMPTY)


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.cfg = Config(stranger_checks_to_lock=2, owner_grace_seconds=15)
        self.guard = Guard(self.cfg, now=0)

    def test_stranger_after_you_left_locks(self):
        self.assertFalse(self.guard.observe(OWNER, 0))
        self.assertFalse(self.guard.observe(EMPTY, 10))
        self.assertFalse(self.guard.observe(STRANGER, 20))
        self.assertTrue(self.guard.observe(STRANGER, 23))
        self.assertIn("someone else", self.guard.reason)

    def test_one_stranger_glimpse_is_not_enough(self):
        self.guard.observe(STRANGER, 30)
        self.guard.observe(EMPTY, 33)
        self.assertFalse(self.guard.observe(STRANGER, 36))

    def test_grace_after_you_were_seen(self):
        self.guard.observe(OWNER, 100)
        self.assertFalse(self.guard.observe(STRANGER, 103))
        self.assertFalse(self.guard.observe(STRANGER, 106))
        self.assertFalse(self.guard.observe(STRANGER, 112))
        self.assertTrue(self.guard.observe(STRANGER, 115))

    def test_you_with_someone_never_locks(self):
        for t in range(0, 600, 3):
            self.assertFalse(self.guard.observe(OWNER if t % 2 == 0 else STRANGER, t))

    def test_empty_lock_off_by_default(self):
        for t in range(0, 3600, 3):
            self.assertFalse(self.guard.observe(EMPTY, t))

    def test_empty_lock_when_enabled(self):
        guard = Guard(Config(lock_when_empty_minutes=2), now=0)
        self.assertFalse(guard.observe(EMPTY, 60))
        self.assertFalse(guard.observe(EMPTY, 170))
        self.assertTrue(guard.observe(EMPTY, 181))

    def test_reset_clears_streak(self):
        self.guard.observe(STRANGER, 50)
        self.guard.reset(51)
        self.assertFalse(self.guard.observe(STRANGER, 70))


class ConfigTests(unittest.TestCase):
    def test_load_clamps_and_ignores_bad_types(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c" / "config.json"
            self.assertEqual(Config.load(path), Config())
            Config(match_threshold=0.45).save(path)
            self.assertEqual(Config.load(path).match_threshold, 0.45)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            path.write_text(json.dumps({"match_threshold": 5, "interval_seconds": "fast",
                                        "save_intruder_photo": 1, "stranger_checks_to_lock": 3}))
            cfg = Config.load(path)
            self.assertEqual(cfg.match_threshold, 0.9)
            self.assertEqual(cfg.interval_seconds, 3.0)
            self.assertFalse(cfg.save_intruder_photo)
            self.assertEqual(cfg.stranger_checks_to_lock, 3)


if __name__ == "__main__":
    unittest.main()
