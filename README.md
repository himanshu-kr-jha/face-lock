# face-lock

Locks your Linux laptop when the webcam sees someone else in front of it and not you.
If you are there too, it does not lock.
It is for the moment you walk away and forget to lock the screen.

Everything runs on the laptop, and no camera image leaves it.
Your own face is stored only as a numeric fingerprint.
With intruder photos on, it also keeps a photo of whoever triggered a lock.

## How it decides

Every 3 seconds it opens the camera, looks at 4 frames, and lets go of the camera again.
Each face close enough to be at the laptop is compared with your enrolled face.

- **You are seen** (alone or with others): nothing happens.
- **Only someone else is seen**, in 2 checks in a row, and you have not been seen for 15 seconds: the screen locks.
- **Nobody is seen**: nothing happens, and GNOME's own idle lock still applies.

The 15 second grace covers you turning away to talk to someone next to you.
Faces far in the background are ignored, so people walking past do not count.

It stays out of the way:

- When another app is using the camera, such as a video call, it stops checking until the call ends.
- While the screen is locked or the lid is closed, the camera stays off.
- After you unlock, it starts fresh, because you are clearly back.

## Install

Needs Python 3 and a webcam.
On Ubuntu with GNOME:

```bash
./install.sh
face-lock enroll                          # sit alone in front of the laptop, about 25 s
face-lock test                            # check that it says "owner" for you
systemctl --user enable --now face-lock   # start watching, and at every login
```

`install.sh` puts the app in `~/.local/share/face-lock/app` with its own Python environment and the two OpenCV models, checked by SHA-256.
Enroll again with `face-lock enroll --add` in other light, or with and without glasses, to make recognition steadier.

## Everyday use

```bash
face-lock status        # what it saw last
face-lock intruders     # photos of people who triggered a lock (--open to view them)
face-lock pause 1h      # stop watching for a while, such as during a demo to colleagues
face-lock resume
face-lock interval 10   # check every 10 s instead of 3 (1 to 60)
face-lock schedule mon-fri 09:00-18:00   # only watch during these hours
face-lock schedule off  # watch all the time again
face-lock run --dry-run # watch in the terminal and log "would lock" without locking
```

## Schedule

Outside the scheduled hours the camera stays off completely.
A schedule is one or more windows separated by `;`, each with optional days and a 24-hour time range:

```bash
face-lock schedule mon-fri 09:00-18:00
face-lock schedule "weekdays 09:00-13:00; weekdays 14:00-18:00"
face-lock schedule "mon,wed,fri 10:00-17:00; sat 10:00-14:00"
face-lock schedule fri 22:00-02:00       # runs past midnight into Saturday
face-lock schedule                       # show the schedule and when it next changes
```

Days are `mon` to `sun`, ranges like `mon-fri`, lists like `mon,wed`, or `daily`, `weekdays` and `weekends`.
Without days, the window applies every day.
If the saved schedule cannot be read, it watches all the time rather than not at all.

Locks are logged in `~/.local/state/face-lock/face-lock.log`.

## Settings

Write any of these to `~/.config/face-lock/config.json`, then `systemctl --user restart face-lock`:

| Setting | Default | Meaning |
| --- | --- | --- |
| `match_threshold` | 0.38 | How close a face must be to yours. Higher is stricter. |
| `owner_grace_seconds` | 15 | How long since you were seen before a stranger can trigger a lock. |
| `stranger_checks_to_lock` | 2 | Checks in a row that must see only someone else. |
| `interval_seconds` | 3 | Time between checks. Also `face-lock interval`. |
| `min_face_ratio` | 0.08 | Faces narrower than this share of the frame are ignored as background. |
| `lock_when_empty_minutes` | 0 | Lock when nobody is seen for this long. 0 leaves it to GNOME. |
| `schedule` | "" | When to watch. Empty is always. Also `face-lock schedule`. |
| `save_intruder_photo` | false | Save a photo of whoever triggered a lock. See below. |
| `intruder_photo_keep_days` | 30 | Delete intruder photos older than this. 0 keeps them forever. |

Run `face-lock test` to see the match score for you and for others, and set `match_threshold` between them.

## Intruder photos

Turn them on with `{"save_intruder_photo": true}` in `~/.config/face-lock/config.json`.
When it locks because someone else was at the laptop, it saves the clearest frame it saw of them, with a box around their face and the time it was taken.
Photos go to `~/.local/state/face-lock/intruders`, readable only by you.
When you unlock, a notification tells you someone was at your laptop.

It only takes a photo when it locks.
Colleagues next to you while you are there are never photographed.
Photographing people at work may be regulated where you are, so check your workplace's rules.

## Limits

- It is a convenience, not a security boundary.
  Someone could fool it with a photo of you, cover the camera, or act within the grace period.
  Keep a short GNOME idle lock and lock the screen yourself (Super+L) when you can.
- The camera light flickers on for about a second every few seconds while it watches.
- If a video call app tries to open the camera during that one second, the app can fail to get it.
  Try again, or `face-lock pause` before a call.
- Poor light makes recognition weaker.
  If it ever locks you out by mistake, raise `owner_grace_seconds` or enroll again with `--add`.

## Development

```bash
python3 -m unittest discover -s tests
```

## Uninstall

```bash
./uninstall.sh           # keeps your enrolled face, settings and logs
./uninstall.sh --purge   # deletes them too
```
