import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from datetime import datetime  # noqa: E402

from facelock_core import (  # noqa: E402
    EMPTY,
    OWNER,
    STRANGER,
    Config,
    Guard,
    classify_check,
    classify_frame,
    in_schedule,
    next_schedule_change,
    parse_schedule,
)

# 2026-11-30 is a Monday.
def at(day: int, hh: int, mm: int = 0) -> datetime:
    return datetime(2026, 11, 30 + day, hh, mm) if day < 1 else datetime(2026, 12, day, hh, mm)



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


class ScheduleTests(unittest.TestCase):
    def test_empty_means_always(self):
        self.assertEqual(parse_schedule(""), [])
        self.assertTrue(in_schedule([], at(0, 3)))
        self.assertIsNone(next_schedule_change([], at(0, 3)))

    def test_weekday_office_hours(self):
        rules = parse_schedule("mon-fri 09:00-18:00")
        self.assertTrue(in_schedule(rules, at(0, 9)))       # Monday 09:00
        self.assertTrue(in_schedule(rules, at(0, 17, 59)))
        self.assertFalse(in_schedule(rules, at(0, 18)))     # end is exclusive
        self.assertFalse(in_schedule(rules, at(0, 8, 59)))
        self.assertTrue(in_schedule(rules, at(4, 12)))      # Friday
        self.assertFalse(in_schedule(rules, at(5, 12)))     # Saturday

    def test_aliases_lists_and_several_windows(self):
        rules = parse_schedule("Weekdays 09:00-13:00; weekdays 14:00-18:00; sat,sun 10:00-12:00")
        self.assertTrue(in_schedule(rules, at(1, 10)))
        self.assertFalse(in_schedule(rules, at(1, 13, 30)))  # lunch
        self.assertTrue(in_schedule(rules, at(6, 11)))       # Sunday
        self.assertTrue(in_schedule(parse_schedule("daily 08:00-09:00"), at(6, 8, 30)))
        self.assertTrue(in_schedule(parse_schedule("08:00-09:00"), at(3, 8, 30)))

    def test_past_midnight(self):
        rules = parse_schedule("fri 22:00-02:00")
        self.assertTrue(in_schedule(rules, at(4, 23)))   # Friday night
        self.assertTrue(in_schedule(rules, at(5, 1)))    # early Saturday belongs to Friday
        self.assertFalse(in_schedule(rules, at(5, 23)))  # Saturday night
        self.assertFalse(in_schedule(rules, at(4, 1)))   # early Friday belongs to Thursday

    def test_wrapping_day_range_and_24h(self):
        rules = parse_schedule("sat-mon 00:00-24:00")
        self.assertTrue(in_schedule(rules, at(6, 12)))   # Sunday
        self.assertTrue(in_schedule(rules, at(0, 23)))   # Monday
        self.assertFalse(in_schedule(rules, at(1, 12)))  # Tuesday

    def test_next_change(self):
        rules = parse_schedule("mon-fri 09:00-18:00")
        self.assertEqual(next_schedule_change(rules, at(0, 7, 30)), at(0, 9))
        self.assertEqual(next_schedule_change(rules, at(0, 12, 15)), at(0, 18))
        self.assertEqual(next_schedule_change(rules, at(4, 19)), at(7, 9))  # Friday evening to Monday

    def test_bad_schedules(self):
        for text in ["funday 09:00-10:00", "mon 9-10", "mon 25:00-26:00", "mon 09:00", "mon fri 09:00-10:00",
                     "mon 09:60-10:00"]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_schedule(text)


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
            path.write_text(json.dumps({"schedule": "mon-fri 09:00-18:00"}))
            self.assertEqual(Config.load(path).schedule, "mon-fri 09:00-18:00")
            path.write_text(json.dumps({"schedule": 5}))
            self.assertEqual(Config.load(path).schedule, "")


if __name__ == "__main__":
    unittest.main()
