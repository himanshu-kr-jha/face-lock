"""Decision logic for face-lock: when does what the camera sees mean "lock now"?

Pure Python, no camera and no OpenCV, so it can be tested on its own.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timedelta
from pathlib import Path

OWNER = "owner"
STRANGER = "stranger"
EMPTY = "empty"


@dataclass
class Config:
    # Cosine similarity to an enrolled face that counts as you. SFace's published cut is 0.363.
    match_threshold: float = 0.38
    # Detector confidence a face needs before it counts at all.
    detect_score: float = 0.75
    # A face narrower than this share of the frame width is someone in the background, not at the laptop.
    min_face_ratio: float = 0.08
    # Seconds between camera checks. The camera is released between checks so calls can use it.
    interval_seconds: float = 3.0
    frames_per_check: int = 4
    # Checks in a row that must see only strangers before locking.
    stranger_checks_to_lock: int = 2
    # After you were last seen, wait this long before a stranger can trigger a lock.
    # Covers you turning your head away to talk to someone.
    owner_grace_seconds: float = 15.0
    # Lock when nobody at all is seen for this many minutes. 0 leaves that to GNOME's idle lock.
    lock_when_empty_minutes: float = 0.0
    # Save a photo of whoever triggered a lock, in ~/.local/state/face-lock/intruders. Off by default.
    save_intruder_photo: bool = False
    # Delete intruder photos older than this many days. 0 keeps them forever.
    intruder_photo_keep_days: float = 30.0
    camera_index: int = 0
    # When to watch, like "mon-fri 09:00-18:00" or "weekdays 09:00-13:00; weekdays 14:00-18:00".
    # Empty means always. Outside these hours the camera stays off.
    schedule: str = ""

    @classmethod
    def load(cls, path: Path) -> "Config":
        cfg = cls()
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            return cfg
        if not isinstance(data, dict):
            return cfg
        for f in fields(cls):
            if f.name not in data:
                continue
            value, current = data[f.name], getattr(cfg, f.name)
            if isinstance(current, bool):
                if isinstance(value, bool):
                    setattr(cfg, f.name, value)
            elif isinstance(current, str):
                if isinstance(value, str):
                    setattr(cfg, f.name, value)
            elif isinstance(current, (int, float)) and isinstance(value, (int, float)) and not isinstance(value, bool):
                setattr(cfg, f.name, type(current)(value))
        cfg.match_threshold = min(max(cfg.match_threshold, 0.2), 0.9)
        cfg.detect_score = min(max(cfg.detect_score, 0.5), 0.99)
        cfg.min_face_ratio = min(max(cfg.min_face_ratio, 0.0), 0.8)
        cfg.interval_seconds = min(max(cfg.interval_seconds, 1.0), 60.0)
        cfg.frames_per_check = min(max(cfg.frames_per_check, 1), 10)
        cfg.stranger_checks_to_lock = min(max(cfg.stranger_checks_to_lock, 1), 20)
        cfg.owner_grace_seconds = max(cfg.owner_grace_seconds, 0.0)
        cfg.lock_when_empty_minutes = max(cfg.lock_when_empty_minutes, 0.0)
        cfg.intruder_photo_keep_days = max(cfg.intruder_photo_keep_days, 0.0)
        return cfg

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2) + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)


# ---------------------------------------------------------------------------
# Schedule
# ---------------------------------------------------------------------------

DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DAY_ALIASES = {"daily": "mon-sun", "everyday": "mon-sun", "weekdays": "mon-fri", "weekends": "sat-sun"}


@dataclass(frozen=True)
class ScheduleRule:
    days: frozenset  # weekday numbers, Monday is 0; the day the window starts on
    start: int  # minutes after midnight
    end: int  # minutes after midnight; at or before start means the window runs past midnight


def _parse_days(text: str) -> frozenset:
    text = DAY_ALIASES.get(text, text)
    days: set[int] = set()
    for part in text.split(","):
        if "-" in part:
            first, last = part.split("-", 1)
            if first not in DAY_NAMES or last not in DAY_NAMES:
                raise ValueError(f"unknown day in {part!r}; use mon, tue, wed, thu, fri, sat, sun")
            i, j = DAY_NAMES.index(first), DAY_NAMES.index(last)
            while True:
                days.add(i)
                if i == j:
                    break
                i = (i + 1) % 7
        elif part in DAY_NAMES:
            days.add(DAY_NAMES.index(part))
        else:
            raise ValueError(f"unknown day {part!r}; use mon, tue, wed, thu, fri, sat, sun, weekdays or daily")
    return frozenset(days)


def _parse_time(text: str) -> int:
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", text)
    if not m or int(m.group(1)) > 24 or int(m.group(2)) > 59 or (int(m.group(1)) == 24 and m.group(2) != "00"):
        raise ValueError(f"cannot read time {text!r}; use 24-hour HH:MM, like 09:00 or 18:30")
    return int(m.group(1)) * 60 + int(m.group(2))


def parse_schedule(text: str) -> list[ScheduleRule]:
    """Parse "mon-fri 09:00-18:00; sat 10:00-14:00". An empty string means always on."""
    rules = []
    for chunk in text.lower().split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        parts = chunk.split()
        if len(parts) == 1:
            days, span = frozenset(range(7)), parts[0]
        elif len(parts) == 2:
            days, span = _parse_days(parts[0]), parts[1]
        else:
            raise ValueError(f"cannot read {chunk!r}; use DAYS HH:MM-HH:MM, like mon-fri 09:00-18:00")
        if span.count("-") != 1:
            raise ValueError(f"cannot read time range {span!r}; use HH:MM-HH:MM")
        start, end = (_parse_time(t) for t in span.split("-"))
        rules.append(ScheduleRule(days, start, end % 1440))
    return rules


def in_schedule(rules: list[ScheduleRule], when: datetime) -> bool:
    if not rules:
        return True
    minute = when.hour * 60 + when.minute
    today = when.weekday()
    yesterday = (today - 1) % 7
    for rule in rules:
        if rule.start < rule.end:
            if today in rule.days and rule.start <= minute < rule.end:
                return True
        else:  # runs past midnight, or all day when start equals end
            if today in rule.days and minute >= rule.start:
                return True
            if yesterday in rule.days and minute < rule.end:
                return True
    return False


def next_schedule_change(rules: list[ScheduleRule], when: datetime) -> datetime | None:
    """The next minute at which watching switches on or off, within a week. None if it never changes."""
    if not rules:
        return None
    now_on = in_schedule(rules, when)
    t = when.replace(second=0, microsecond=0)
    for _ in range(7 * 24 * 60):
        t += timedelta(minutes=1)
        if in_schedule(rules, t) != now_on:
            return t
    return None


def classify_frame(similarities: list[float], threshold: float) -> str:
    """One frame: similarities holds, per qualifying face, its best match against your enrolled faces."""
    if not similarities:
        return EMPTY
    if max(similarities) >= threshold:
        return OWNER
    return STRANGER


def classify_check(frame_labels: list[str]) -> str:
    """One check of a few frames. Leans towards you: a single frame that sees you is enough."""
    if not frame_labels:
        return EMPTY
    if OWNER in frame_labels:
        return OWNER
    strangers = frame_labels.count(STRANGER)
    # Detection flickers between frames, so half the frames seeing a stranger is enough.
    if strangers * 2 >= len(frame_labels):
        return STRANGER
    return EMPTY


class Guard:
    """Turns a stream of checks into a lock decision."""

    def __init__(self, config: Config, now: float):
        self.config = config
        self.reset(now)

    def reset(self, now: float) -> None:
        """Start fresh, as if you were just seen. Used at start-up and after you unlock."""
        self.last_owner_seen = now
        self.stranger_streak = 0
        self.empty_since: float | None = None
        self.last_label: str | None = None
        self.reason: str | None = None

    def observe(self, label: str, now: float) -> bool:
        """Record one check. Returns True when the screen should lock; reason says why."""
        self.last_label = label
        self.reason = None
        if label == OWNER:
            self.last_owner_seen = now
            self.stranger_streak = 0
            self.empty_since = None
            return False
        if label == STRANGER:
            self.stranger_streak += 1
            self.empty_since = None
            owner_gone_for = now - self.last_owner_seen
            if (
                self.stranger_streak >= self.config.stranger_checks_to_lock
                and owner_gone_for >= self.config.owner_grace_seconds
            ):
                self.reason = f"someone else at the laptop, you not seen for {owner_gone_for:.0f} s"
                return True
            return False
        # EMPTY
        self.stranger_streak = 0
        if self.empty_since is None:
            self.empty_since = now
        limit = self.config.lock_when_empty_minutes * 60
        if limit > 0 and now - self.empty_since >= limit and now - self.last_owner_seen >= limit:
            self.reason = f"nobody at the laptop for {limit / 60:.0f} min"
            return True
        return False
