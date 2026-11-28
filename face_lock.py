"""face-lock: lock the screen when the webcam sees someone else at the laptop and not you.

Commands:
    face-lock enroll [--add]   learn your face (sit alone in front of the laptop)
    face-lock test [SECONDS]   show live what it sees, to check recognition
    face-lock run [--dry-run]  the watcher (normally run by the systemd user service);
                               --dry-run logs what it would do and never locks
    face-lock status           what the watcher last saw
    face-lock intruders [--open]  list (or open) photos of people who triggered a lock
    face-lock pause [DURATION] stop watching for a while (default 1h), e.g. 30m, 2h
    face-lock interval [SECONDS]  show or set the time between checks, 1 to 60 s
    face-lock schedule [RULES | off]  show or set when to watch, e.g.
                               "mon-fri 09:00-18:00" or "weekdays 09:00-13:00; weekdays 14:00-18:00"
    face-lock resume           start watching again

Your own face is stored only as a numeric fingerprint, in ~/.local/share/face-lock/owner.npz.
The only images ever saved are photos of whoever triggers a lock, and only with
save_intruder_photo on. They go to ~/.local/state/face-lock/intruders.
"""

from __future__ import annotations

import io
import json
import logging
import logging.handlers
import os
import re
import subprocess
import sys
import time
from pathlib import Path

os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")  # hide OpenCV's harmless backend warnings
import cv2  # noqa: E402
import numpy as np  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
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

HERE = Path(__file__).resolve().parent
MODELS = HERE / "models"
DETECTOR_MODEL = MODELS / "face_detection_yunet_2023mar.onnx"
RECOGNIZER_MODEL = MODELS / "face_recognition_sface_2021dec.onnx"

HOME = Path.home()
CONFIG_PATH = Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config") / "face-lock" / "config.json"
DATA_DIR = Path(os.environ.get("XDG_DATA_HOME") or HOME / ".local" / "share") / "face-lock"
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME") or HOME / ".local" / "state") / "face-lock"
OWNER_PATH = DATA_DIR / "owner.npz"
STATUS_PATH = STATE_DIR / "status.json"
PAUSE_PATH = STATE_DIR / "pause_until"

WARMUP_FRAMES = 6  # the camera's auto exposure needs a moment after opening
TOO_DARK = 20  # mean brightness below this: lid closed or camera covered

log = logging.getLogger("face-lock")


def setup_logging(to_stderr: bool) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    log_path = STATE_DIR / "face-lock.log"
    log_path.touch(mode=0o600, exist_ok=True)
    os.chmod(log_path, 0o600)  # the log shows when you were away, so keep it private
    handler = logging.handlers.RotatingFileHandler(log_path, maxBytes=512_000, backupCount=2)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    if to_stderr:
        log.addHandler(logging.StreamHandler(sys.stderr))
    log.setLevel(logging.INFO)


def private_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)


def parse_duration(text: str) -> int:
    raw = text.strip().lower().replace(" ", "")
    if raw.isdigit():
        return int(raw) * 60
    if not re.fullmatch(r"(\d+[dhms])+", raw):
        raise ValueError(f"cannot read duration {text!r}; try 30m, 2h or 1h30m")
    units = {"d": 86400, "h": 3600, "m": 60, "s": 1}
    seconds = sum(int(n) * units[u] for n, u in re.findall(r"(\d+)([dhms])", raw))
    if seconds <= 0:
        raise ValueError("duration must be longer than zero")
    return seconds


# ---------------------------------------------------------------------------
# Faces
# ---------------------------------------------------------------------------


class FaceEngine:
    def __init__(self, config: Config):
        for model in (DETECTOR_MODEL, RECOGNIZER_MODEL):
            if not model.exists():
                raise SystemExit(f"Model file missing: {model}. Run install.sh again.")
        self.config = config
        self.detector = cv2.FaceDetectorYN.create(str(DETECTOR_MODEL), "", (640, 480), config.detect_score, 0.3, 20)
        self.recognizer = cv2.FaceRecognizerSF.create(str(RECOGNIZER_MODEL), "")

    def faces(self, frame) -> list[tuple[np.ndarray, np.ndarray]]:
        """(detection row, unit-length embedding) for each face close enough to be at the laptop."""
        h, w = frame.shape[:2]
        self.detector.setInputSize((w, h))
        _, detections = self.detector.detect(frame)
        if detections is None:
            return []
        result = []
        for row in detections:
            if row[-1] < self.config.detect_score or row[2] < self.config.min_face_ratio * w:
                continue
            emb = self.recognizer.feature(self.recognizer.alignCrop(frame, row)).flatten().astype(np.float32)
            norm = float(np.linalg.norm(emb))
            if norm > 0:
                result.append((row, emb / norm))
        return result


def load_owner() -> np.ndarray | None:
    try:
        with np.load(OWNER_PATH) as data:
            emb = data["embeddings"].astype(np.float32)
    except (OSError, KeyError, ValueError):
        return None
    return emb if emb.ndim == 2 and len(emb) else None


def best_similarity(embedding: np.ndarray, owner: np.ndarray) -> float:
    return float(np.max(owner @ embedding))


# ---------------------------------------------------------------------------
# Camera
# ---------------------------------------------------------------------------


def device_path(index: int) -> str:
    return f"/dev/video{index}"


def camera_users(index: int) -> list[str]:
    """Names of other processes that have the camera open, such as a browser in a video call."""
    target = os.path.realpath(device_path(index))
    users = []
    me = os.getpid()
    for entry in os.scandir("/proc"):
        if not entry.name.isdigit() or int(entry.name) == me:
            continue
        try:
            for fd in os.scandir(f"/proc/{entry.name}/fd"):
                if os.path.realpath(fd.path) == target:
                    users.append(Path(f"/proc/{entry.name}/comm").read_text().strip())
                    break
        except OSError:
            continue
    return users


def open_camera(index: int):
    cap = cv2.VideoCapture(index, cv2.CAP_V4L2)
    if not cap.isOpened():
        return None
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
    return cap


def grab_frames(index: int, count: int) -> list | None:
    """Open the camera, take a few frames, and let go of it. None if the camera is unavailable."""
    cap = open_camera(index)
    if cap is None:
        return None
    try:
        frames = []
        for _ in range(WARMUP_FRAMES):
            if not cap.read()[0]:
                return None
        for _ in range(count):
            ok, frame = cap.read()
            if not ok:
                return None
            frames.append(frame)
        return frames
    finally:
        cap.release()


# ---------------------------------------------------------------------------
# Desktop
# ---------------------------------------------------------------------------


def gdbus(*args: str, timeout: float = 5) -> str | None:
    try:
        done = subprocess.run(["gdbus", "call", "--session", *args], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def screen_locked() -> bool:
    out = gdbus("--dest", "org.gnome.ScreenSaver", "--object-path", "/org/gnome/ScreenSaver",
                "--method", "org.gnome.ScreenSaver.GetActive")
    return out == "(true,)"


def lock_screen() -> bool:
    if gdbus("--dest", "org.gnome.ScreenSaver", "--object-path", "/org/gnome/ScreenSaver",
             "--method", "org.gnome.ScreenSaver.Lock") is not None:
        return True
    for cmd in (["loginctl", "lock-session"], ["xdg-screensaver", "lock"]):
        try:
            if subprocess.run(cmd, capture_output=True, timeout=5).returncode == 0:
                return True
        except (OSError, subprocess.TimeoutExpired):
            continue
    return False


def lid_closed() -> bool:
    for state in Path("/proc/acpi/button/lid").glob("*/state"):
        try:
            if "closed" in state.read_text():
                return True
        except OSError:
            pass
    return False


def paused_until() -> float:
    try:
        return float(PAUSE_PATH.read_text().strip())
    except (OSError, ValueError):
        return 0.0


def write_status(**fields) -> None:
    fields["time"] = time.time()
    private_write(STATUS_PATH, (json.dumps(fields) + "\n").encode())


# ---------------------------------------------------------------------------
# Intruder photos
# ---------------------------------------------------------------------------

INTRUDER_DIR = STATE_DIR / "intruders"


def save_intruder_photo(frame, faces, seen_at: float, dry_run: bool = False) -> Path | None:
    """Save the frame with a box around each unknown face and the time it was taken."""
    image = frame.copy()
    h, w = image.shape[:2]
    for row in faces:
        x, y, fw, fh = (int(v) for v in row[:4])
        cv2.rectangle(image, (x, y), (x + fw, y + fh), (40, 40, 230), 2, cv2.LINE_AA)
    label = time.strftime("%a %d %b %Y  %H:%M:%S", time.localtime(seen_at)) + ("  (dry run)" if dry_run else "")
    font, scale, thick = cv2.FONT_HERSHEY_SIMPLEX, 0.6, 1
    (tw, th), base = cv2.getTextSize(label, font, scale, thick)
    cv2.rectangle(image, (0, h - th - base - 14), (tw + 20, h), (20, 20, 20), -1)
    cv2.putText(image, label, (10, h - base - 7), font, scale, (240, 240, 240), thick, cv2.LINE_AA)
    ok, jpg = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 92])
    if not ok:
        log.error("could not encode intruder photo")
        return None
    name = time.strftime("%Y-%m-%d_%H-%M-%S", time.localtime(seen_at)) + ("_dry-run" if dry_run else "") + ".jpg"
    path = INTRUDER_DIR / name
    private_write(path, jpg.tobytes())
    log.info("saved photo %s", path)
    return path


def prune_intruder_photos(keep_days: float) -> None:
    if keep_days <= 0 or not INTRUDER_DIR.is_dir():
        return
    cutoff = time.time() - keep_days * 86400
    for photo in INTRUDER_DIR.glob("*.jpg"):
        try:
            if photo.stat().st_mtime < cutoff:
                photo.unlink()
        except OSError:
            pass


def notify_intruder(photos: list[Path]) -> None:
    latest = photos[-1]
    when = time.strftime("%H:%M", time.localtime(latest.stat().st_mtime))
    many = f" ({len(photos)} times)" if len(photos) > 1 else ""
    body = f"Your laptop locked at {when}{many} because someone else was at it.\nRun 'face-lock intruders' to see the photos."
    try:
        subprocess.Popen(["notify-send", "--app-name", "face-lock", "--urgency", "critical", "--icon", str(latest),
                          "Someone was at your laptop", body], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


ENROLL_PROMPTS = [
    (0, "Look straight at the screen."),
    (6, "Now turn your head slightly left and right."),
    (12, "Tilt your head slightly up and down."),
    (18, "Back to normal, the way you usually sit."),
]


def cmd_enroll(add: bool) -> int:
    config = Config.load(CONFIG_PATH)
    engine = FaceEngine(config)
    existing = load_owner() if add else None
    if add and existing is None:
        print("No enrolled face yet, so this is a fresh enrollment.")
    cap = open_camera(config.camera_index)
    if cap is None:
        users = camera_users(config.camera_index)
        print("Cannot open the camera" + (f"; it is in use by {', '.join(users)}." if users else "."))
        return 1
    print("Enrolling your face. Sit alone in front of the laptop, in your usual position.")
    print("It takes about 25 seconds. Nothing is recorded except a numeric fingerprint of your face.\n")
    collected: list[np.ndarray] = []
    warned_many = warned_none = False
    start = time.monotonic()
    prompts = list(ENROLL_PROMPTS)
    last_take = 0.0
    try:
        for _ in range(WARMUP_FRAMES):
            cap.read()
        while time.monotonic() - start < 25 and len(collected) < 40:
            elapsed = time.monotonic() - start
            while prompts and elapsed >= prompts[0][0]:
                print("  " + prompts.pop(0)[1])
            ok, frame = cap.read()
            if not ok:
                print("The camera stopped sending frames.")
                return 1
            faces = engine.faces(frame)
            if len(faces) > 1:
                if not warned_many:
                    print("  More than one face is visible. Enroll alone.")
                    warned_many = True
                continue
            if not faces:
                if not warned_none and elapsed > 4:
                    print("  No face seen yet. Face the camera, closer, with light on your face.")
                    warned_none = True
                continue
            if time.monotonic() - last_take >= 0.5:
                collected.append(faces[0][1])
                last_take = time.monotonic()
    finally:
        cap.release()
    if len(collected) < 10:
        print(f"\nOnly {len(collected)} usable views of your face. Try again with better light.")
        return 1
    new = np.stack(collected)
    sims = new @ new.T
    consistency = float(sims[np.triu_indices(len(new), 1)].mean())
    all_emb = np.concatenate([existing, new]) if existing is not None else new

    buf = io.BytesIO()
    np.savez(buf, embeddings=all_emb, enrolled_at=np.array(time.time()))
    private_write(OWNER_PATH, buf.getvalue())
    print(f"\nSaved {len(new)} views ({len(all_emb)} in total). Self-match {consistency:.2f}, "
          f"threshold {config.match_threshold:.2f}.")
    if consistency < config.match_threshold + 0.1:
        print("The views vary a lot. Run 'face-lock enroll --add' again in better light.")
    print("Check it with: face-lock test")
    return 0


def cmd_test(seconds: float) -> int:
    config = Config.load(CONFIG_PATH)
    engine = FaceEngine(config)
    owner = load_owner()
    if owner is None:
        print("Note: no face enrolled yet, so every face counts as someone else.")
    cap = open_camera(config.camera_index)
    if cap is None:
        print("Cannot open the camera.")
        return 1
    print(f"Watching for {seconds:.0f} s. Threshold {config.match_threshold:.2f}. Ctrl+C to stop.")
    end = time.monotonic() + seconds
    try:
        for _ in range(WARMUP_FRAMES):
            cap.read()
        while time.monotonic() < end:
            ok, frame = cap.read()
            if not ok:
                break
            faces = engine.faces(frame)
            sims = [best_similarity(e, owner) if owner is not None else 0.0 for _, e in faces]
            label = classify_frame(sims, config.match_threshold)
            detail = ", ".join(f"{s:.2f}" for s in sims) or "-"
            print(f"{time.strftime('%H:%M:%S')}  {label:<8}  faces {len(faces)}  match {detail}", flush=True)
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        cap.release()
    return 0


def cmd_run(dry_run: bool = False) -> int:
    setup_logging(to_stderr=dry_run)
    config = Config.load(CONFIG_PATH)
    owner = load_owner()
    if owner is None:
        log.error("no enrolled face; run 'face-lock enroll' first")
        print("No enrolled face. Run 'face-lock enroll' first.", file=sys.stderr)
        return 2
    engine = FaceEngine(config)
    guard = Guard(config, time.monotonic())
    was_locked = False
    shot, shot_quality = None, 0.0  # clearest stranger frame seen in the current run of stranger checks
    pending_photos: list[Path] = []  # shown to you once you unlock
    if config.save_intruder_photo:
        prune_intruder_photos(config.intruder_photo_keep_days)
    try:
        rules = parse_schedule(config.schedule)
    except ValueError as err:
        # A broken schedule must not switch protection off, so watch all the time instead.
        log.error("ignoring schedule %r: %s; watching all the time", config.schedule, err)
        rules = []
    log.info("watching (threshold %.2f, every %.0f s, %d enrolled views, schedule: %s)", config.match_threshold,
             config.interval_seconds, len(owner), config.schedule or "always")
    in_hours = True

    def idle(state: str, wait: float, **extra) -> None:
        write_status(state=state, **extra)
        time.sleep(wait)

    while True:
        now = time.monotonic()
        if paused_until() > time.time():
            guard.reset(now)
            idle("paused", 5, until=paused_until())
            continue
        if rules:
            on = in_schedule(rules, datetime.now())
            if on != in_hours:
                log.info("schedule: %s", "watching" if on else "outside watching hours, camera off")
                in_hours = on
            if not on:
                guard.reset(now)
                change = next_schedule_change(rules, datetime.now())
                idle("outside schedule", 20, until=change.timestamp() if change else None)
                continue
        if screen_locked():
            if not was_locked:
                log.info("screen locked; camera off until unlock")
            was_locked = True
            idle("screen locked", 2)
            continue
        if was_locked:
            # You just unlocked, so you are here: start from a clean slate.
            log.info("screen unlocked; watching again")
            was_locked = False
            guard.reset(time.monotonic())
            if pending_photos:
                notify_intruder(pending_photos)
                pending_photos.clear()
        if lid_closed():
            guard.reset(now)
            idle("lid closed", 5)
            continue
        users = camera_users(config.camera_index)
        if users:
            # Another app (a video call) has the camera. Do not fight it, and assume you are in the call.
            guard.reset(now)
            idle("camera in use", 5, by=sorted(set(users)))
            continue

        frames = grab_frames(config.camera_index, config.frames_per_check)
        if frames is None:
            idle("camera unavailable", config.interval_seconds)
            continue
        labels, best = [], []
        for frame in frames:
            if frame.mean() < TOO_DARK:
                labels.append(EMPTY)
                continue
            faces = engine.faces(frame)
            sims = [best_similarity(e, owner) for _, e in faces]
            label = classify_frame(sims, config.match_threshold)
            labels.append(label)
            best.extend(sims)
            if label == STRANGER:
                strangers = [row for (row, _), sim in zip(faces, sims) if sim < config.match_threshold]
                quality = max(float(r[-1]) * float(r[2]) for r in strangers)
                if quality > shot_quality:
                    shot, shot_quality = (frame, strangers, time.time()), quality
        verdict = classify_check(labels)
        if verdict != STRANGER:
            shot, shot_quality = None, 0.0
        if guard.observe(verdict, time.monotonic()):
            reason = guard.reason
            photo = None
            if config.save_intruder_photo and shot is not None:
                photo = save_intruder_photo(*shot, dry_run=dry_run)
                prune_intruder_photos(config.intruder_photo_keep_days)
            shot, shot_quality = None, 0.0
            if dry_run:
                log.warning("would lock now: %s (dry run)%s", reason, f", photo {photo}" if photo else "")
                if photo:
                    notify_intruder([photo])
                guard.reset(time.monotonic())
                idle("watching (dry run)", config.interval_seconds, would_have_locked=reason)
                continue
            if lock_screen():
                log.warning("locked: %s (best match %s)", reason, f"{max(best):.2f}" if best else "-")
            else:
                log.error("wanted to lock (%s) but no lock method worked", reason)
            if photo:
                pending_photos.append(photo)
            was_locked = True
            guard.reset(time.monotonic())
            idle("locked", 2, reason=reason)
            continue
        if dry_run:
            log.info("saw %s, best match %s, stranger streak %d", verdict,
                     f"{max(best):.2f}" if best else "-", guard.stranger_streak)
        idle("watching", config.interval_seconds, saw=verdict,
             best_match=round(max(best), 2) if best else None, stranger_streak=guard.stranger_streak)


def cmd_status() -> int:
    try:
        status = json.loads(STATUS_PATH.read_text())
    except (OSError, ValueError):
        print("No status yet. Is the watcher running? systemctl --user status face-lock")
        return 1
    age = time.time() - status.pop("time", 0)
    if age > 60:
        print(f"The watcher has not reported for {age / 60:.0f} min. Check: systemctl --user status face-lock")
        return 1
    state = status.pop("state", "?")
    if state == "paused":
        print(f"Paused until {time.strftime('%H:%M', time.localtime(status['until']))}.")
        return 0
    if state == "outside schedule":
        until = status.get("until")
        print("Outside the schedule, camera off" +
              (f" until {time.strftime('%a %H:%M', time.localtime(until))}." if until else "."))
        return 0
    extra = ", ".join(f"{k}: {v}" for k, v in status.items() if v is not None)
    print(f"{state} ({extra})" if extra else state)
    return 0


def cmd_intruders(open_folder: bool) -> int:
    photos = sorted(INTRUDER_DIR.glob("*.jpg"), reverse=True) if INTRUDER_DIR.is_dir() else []
    if not Config.load(CONFIG_PATH).save_intruder_photo:
        print(f"Photos are off. Turn them on with save_intruder_photo in {CONFIG_PATH}.")
    if not photos:
        print("No photos of anyone at your laptop.")
        return 0
    print(f"{len(photos)} photo(s) in {INTRUDER_DIR}, newest first:")
    for photo in photos[:20]:
        print(f"  {photo.name}")
    if len(photos) > 20:
        print(f"  ... and {len(photos) - 20} more")
    if open_folder:
        subprocess.Popen(["xdg-open", str(photos[0] if len(photos) == 1 else INTRUDER_DIR)],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        print("Open them with: face-lock intruders --open")
    return 0


def set_config_value(key: str, value) -> None:
    """Change one key in the config file and leave the others as you wrote them."""
    try:
        data = json.loads(CONFIG_PATH.read_text())
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    data[key] = value
    private_write(CONFIG_PATH, (json.dumps(data, indent=2) + "\n").encode())


def apply_to_watcher() -> None:
    done = subprocess.run(["systemctl", "--user", "is-active", "--quiet", "face-lock"])
    if done.returncode == 0:
        subprocess.run(["systemctl", "--user", "restart", "face-lock"], check=False)
        print("The watcher restarted with the new setting.")
    else:
        print("Saved. It applies when the watcher next starts.")


def cmd_interval(value: str | None) -> int:
    if value is None:
        print(f"Checks every {Config.load(CONFIG_PATH).interval_seconds:g} s.")
        return 0
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*s?", value.strip().lower())
    if not m or not 1 <= float(m.group(1)) <= 60:
        raise ValueError("give a number of seconds from 1 to 60, like 3 or 10s")
    seconds = float(m.group(1))
    set_config_value("interval_seconds", seconds)
    print(f"Checks every {seconds:g} s now. A stranger is locked out after roughly "
          f"{max(Config.load(CONFIG_PATH).owner_grace_seconds, 2 * seconds) + seconds:.0f} s.")
    apply_to_watcher()
    return 0


def describe_schedule(text: str) -> str:
    if not text:
        return "No schedule: watching all the time."
    rules = parse_schedule(text)
    now_on = in_schedule(rules, datetime.now())
    change = next_schedule_change(rules, datetime.now())
    line = f"Schedule: {text}\nRight now: {'watching' if now_on else 'camera off'}"
    if change:
        line += f", {'stops' if now_on else 'starts'} {change.strftime('%a %H:%M')}"
    return line + "."


def cmd_schedule(args: list[str]) -> int:
    if not args:
        try:
            print(describe_schedule(Config.load(CONFIG_PATH).schedule))
        except ValueError as err:
            print(f"The saved schedule is broken ({err}), so it watches all the time.")
        return 0
    text = " ".join(args).strip()
    if text.lower() in ("off", "none", "always", "clear"):
        text = ""
    parse_schedule(text)  # raises ValueError with a readable message
    set_config_value("schedule", text)
    print(describe_schedule(text))
    apply_to_watcher()
    return 0


def cmd_pause(seconds: int) -> int:
    until = time.time() + seconds
    private_write(PAUSE_PATH, f"{until}\n".encode())
    print(f"Paused until {time.strftime('%H:%M', time.localtime(until))}. 'face-lock resume' turns it back on.")
    return 0


def cmd_resume() -> int:
    PAUSE_PATH.unlink(missing_ok=True)
    print("Watching again.")
    return 0


def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__.strip())
        return 0 if argv else 2
    command, rest = argv[0], argv[1:]
    try:
        if command == "enroll" and rest in ([], ["--add"]):
            return cmd_enroll(add=bool(rest))
        if command == "test" and len(rest) <= 1:
            return cmd_test(float(rest[0]) if rest else 20)
        if command == "run" and rest in ([], ["--dry-run"]):
            return cmd_run(dry_run=bool(rest))
        if command == "status" and not rest:
            return cmd_status()
        if command == "interval" and len(rest) <= 1:
            return cmd_interval(rest[0] if rest else None)
        if command == "schedule":
            return cmd_schedule(rest)
        if command == "intruders" and rest in ([], ["--open"]):
            return cmd_intruders(open_folder=bool(rest))
        if command == "pause" and len(rest) <= 1:
            return cmd_pause(parse_duration(rest[0]) if rest else 3600)
        if command == "resume" and not rest:
            return cmd_resume()
    except ValueError as err:
        print(f"face-lock {command}: {err}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    print(__doc__.strip(), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
