<p align="center">
  <img src="docs/logo.svg" alt="face-lock logo" width="112">
</p>

<h1 align="center">face-lock</h1>

<p align="center">
  <strong>Your Linux laptop locks itself when someone else sits down at it.</strong><br>
  It recognises you, so it never locks while you are there, even with a colleague beside you.
</p>

<p align="center">
  <a href="https://himanshu-kr-jha.github.io/face-lock/"><strong>Website</strong></a> ·
  <a href="#install"><strong>Install</strong></a> ·
  <a href="#how-it-decides"><strong>How it decides</strong></a> ·
  <a href="#commands"><strong>Commands</strong></a> ·
  <a href="#privacy"><strong>Privacy</strong></a>
</p>

<p align="center">
  <img alt="Linux" src="https://img.shields.io/badge/Linux-GNOME-14404a?style=flat-square&logo=linux&logoColor=white">
  <img alt="Python 3" src="https://img.shields.io/badge/Python-3.10%2B-14404a?style=flat-square&logo=python&logoColor=white">
  <img alt="OpenCV" src="https://img.shields.io/badge/OpenCV-YuNet%20%2B%20SFace-14404a?style=flat-square&logo=opencv&logoColor=white">
  <img alt="Runs offline" src="https://img.shields.io/badge/runs-offline-2f7d6b?style=flat-square">
  <img alt="Tests" src="https://img.shields.io/badge/tests-17%20passing-2f7d6b?style=flat-square">
</p>

---

You step away for a coffee and forget to lock the screen.
A minute later someone else sits down in front of your open laptop.
face-lock sees a face that is not yours, sees that you are gone, and locks the screen.
Optionally it keeps a photo, so you know who it was.

Everything runs on the laptop.
No image leaves it, and your own face is stored only as a list of numbers.

## Features

- **Knows it is you.** Learns your face in 25 seconds and recognises you from then on.
- **Never locks you out with company.** If you are in view, nobody else's face matters.
- **Locks fast when you are gone.** Someone else at the laptop is locked out in about 20 seconds.
- **Intruder photos.** Optionally saves the clearest photo of whoever triggered the lock, with the time on it.
- **Tells you when you are back.** A notification after you unlock says someone was at your laptop.
- **Stays out of video calls.** When Meet or Zoom is using the camera, it stops checking.
- **Schedule.** Watch only in office hours, such as `mon-fri 09:00-18:00`.
- **Light on resources.** About 20 ms of CPU per frame, and the camera is off between checks.

## How it decides

Every 3 seconds it opens the camera, looks at 4 frames and lets go of the camera again.
Each face close enough to be at the laptop is compared with your enrolled face.

```mermaid
flowchart LR
    A[Check: 4 frames] --> B{Is your face<br>in any frame?}
    B -- yes --> C[Do nothing]
    B -- no --> D{Someone else in<br>half the frames?}
    D -- no --> C
    D -- yes --> E{2 such checks in a row<br>and you gone 15 s?}
    E -- no --> C
    E -- yes --> F[Lock the screen<br>and save a photo]
```

| What the camera sees | What happens |
| --- | --- |
| You, alone or with others | Nothing |
| Only someone else, twice in a row, and you gone for 15 s | The screen locks |
| Nobody | Nothing; GNOME's own idle lock still applies |
| Someone far in the background | Ignored, so people walking past do not count |

The 15 second grace covers you turning away to talk to someone next to you.

It also stays out of the way:

- **Video calls.** When another app has the camera, it stops checking until the call ends.
- **Locked screen or closed lid.** The camera stays off.
- **After you unlock.** It starts fresh, because you are clearly back.
- **Outside the schedule.** The camera stays off.

Recognition uses two small models from the [OpenCV model zoo](https://github.com/opencv/opencv_zoo): [YuNet](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet) to find faces and [SFace](https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface) to compare them.

## Install

Needs Python 3, a webcam and GNOME.

```bash
git clone https://github.com/himanshu-kr-jha/face-lock.git
cd face-lock
./install.sh
face-lock enroll                          # sit alone in front of the laptop, about 25 s
face-lock test                            # check that it says "owner" for you
systemctl --user enable --now face-lock   # start watching, and at every login
```

`install.sh` needs no sudo.
It creates its own Python environment in `~/.local/share/face-lock/app`, downloads the two models and checks them by SHA-256, and adds a systemd user service.

```console
$ face-lock enroll
Enrolling your face. Sit alone in front of the laptop, in your usual position.
  Look straight at the screen.
  Now turn your head slightly left and right.
  Tilt your head slightly up and down.
  Back to normal, the way you usually sit.

Saved 40 views (40 in total). Self-match 0.89, threshold 0.38.

$ face-lock test 3
20:41:52  owner     faces 1  match 0.94
20:41:53  owner     faces 1  match 0.95
```

Run `face-lock enroll --add` again in other light, or with and without glasses, to make recognition steadier.

## Commands

| Command | What it does |
| --- | --- |
| `face-lock enroll [--add]` | Learn your face; `--add` adds views to the ones you have |
| `face-lock test [SECONDS]` | Show live what it sees and how well each face matches you |
| `face-lock status` | What the watcher saw last |
| `face-lock intruders [--open]` | List, or open, photos of people who triggered a lock |
| `face-lock pause [DURATION]` | Stop watching for a while, 1 hour by default, such as `30m` or `2h` |
| `face-lock resume` | Start watching again |
| `face-lock interval [SECONDS]` | Show or set the time between checks, 1 to 60 seconds |
| `face-lock schedule [RULES \| off]` | Show or set when to watch |
| `face-lock run [--dry-run]` | The watcher itself; `--dry-run` logs "would lock" and never locks |

### Schedule

```bash
face-lock schedule mon-fri 09:00-18:00
face-lock schedule "weekdays 09:00-13:00; weekdays 14:00-18:00"   # skip lunch
face-lock schedule fri 22:00-02:00                               # past midnight
face-lock schedule off                                           # watch all the time
```

Days are `mon` to `sun`, ranges like `mon-fri`, lists like `mon,wed`, or `daily`, `weekdays` and `weekends`.
If a saved schedule cannot be read, it watches all the time rather than not at all.

## Intruder photos

Turn them on in `~/.config/face-lock/config.json`:

```json
{ "save_intruder_photo": true }
```

When it locks because someone else was at the laptop, it saves the clearest frame it saw of them, with a box around their face and the date and time.
Photos go to `~/.local/state/face-lock/intruders`, readable only by you, and are deleted after 30 days.
After you unlock, a notification says someone was at your laptop.

It only takes a photo when it locks.
Colleagues sitting next to you while you are there are never photographed.
Photographing people at work may be regulated where you are, so check your workplace's rules.

## Settings

Write any of these to `~/.config/face-lock/config.json`, then `systemctl --user restart face-lock`.
`face-lock interval` and `face-lock schedule` do both steps for you.

| Setting | Default | Meaning |
| --- | --- | --- |
| `match_threshold` | `0.38` | How close a face must be to yours; higher is stricter |
| `owner_grace_seconds` | `15` | How long since you were seen before someone else can trigger a lock |
| `stranger_checks_to_lock` | `2` | Checks in a row that must see only someone else |
| `interval_seconds` | `3` | Time between checks |
| `frames_per_check` | `4` | Frames looked at in each check |
| `detect_score` | `0.75` | How sure the detector must be that something is a face |
| `min_face_ratio` | `0.08` | Faces narrower than this share of the frame are background |
| `schedule` | `""` | When to watch; empty is always |
| `lock_when_empty_minutes` | `0` | Lock when nobody is seen for this long; `0` leaves it to GNOME |
| `save_intruder_photo` | `false` | Save a photo of whoever triggered a lock |
| `intruder_photo_keep_days` | `30` | Delete intruder photos older than this; `0` keeps them |
| `camera_index` | `0` | Which camera, `/dev/videoN` |

Run `face-lock test` with you and with someone else in view, and set `match_threshold` between the two scores.

## Privacy

| What | Where | Contains |
| --- | --- | --- |
| Your face | `~/.local/share/face-lock/owner.npz` | 40 lists of 128 numbers; no picture can be rebuilt from them |
| Intruder photos | `~/.local/state/face-lock/intruders` | Only when turned on, and only when it locks |
| Log | `~/.local/state/face-lock/face-lock.log` | Times, match scores and lock reasons, no images |
| Camera frames | Memory only | Analysed and dropped within a second |

All of these are readable only by you.
Nothing is sent anywhere; the only network use is downloading the two models during install.

## Limits

- **A convenience, not a security boundary.**
  Someone could fool it with a photo of you, cover the camera, or act within the grace period.
  Keep a short GNOME idle lock and press Super+L when you leave.
- **The camera light flickers** on for about a second every few seconds while it watches.
  Most laptops wire the light to the camera's power, so no software can hide it.
  Use `face-lock interval` for fewer flashes or `face-lock schedule` to watch only when it matters.
- **A video call can lose a race** for the camera if it starts during that one second.
  Try again, or `face-lock pause` before a call.
- **Poor light weakens recognition.**
  If it ever locks you out by mistake, raise `owner_grace_seconds` or run `face-lock enroll --add`.

## Development

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest discover -s tests
```

| File | What it holds |
| --- | --- |
| `face_lock.py` | Camera, recognition, the watcher and the commands |
| `facelock_core.py` | The lock decision, the schedule and settings, with no camera or OpenCV |
| `tests/test_core.py` | Unit tests for the core |
| `install.sh`, `uninstall.sh` | Install and remove, with no sudo |
| `docs/` | The project website |

## Uninstall

```bash
./uninstall.sh           # keeps your enrolled face, settings and logs
./uninstall.sh --purge   # deletes them too
```

## See also

[Insomnia for Linux](https://github.com/himanshu-kr-jha/insomnia-linux) keeps the laptop awake for a set time, even with the lid closed.
face-lock turns the camera off while the lid is closed, so the two work together.
