"""Decision logic for face-lock: when does what the camera sees mean "lock now"?

Pure Python, no camera and no OpenCV, so it can be tested on its own.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, fields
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
