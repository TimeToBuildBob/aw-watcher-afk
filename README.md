aw-watcher-afk
==============

[![Build Status](https://github.com/ActivityWatch/aw-watcher-afk/workflows/Build/badge.svg)](https://github.com/ActivityWatch/aw-watcher-afk/actions)

Watches your keyboard and mouse activity to determine if you are AFK (away from keyboard) or not.
By default, a period of at least 3 minutes inactivity is flagged as AFK.

## How to install

To install the pre-built application, go to https://activitywatch.net/downloads/

To build your own packaged application, run `make package`

To install the latest git version directly from github without cloning, run
`pip install git+https://github.com/ActivityWatch/aw-watcher-afk.git`

To install from a cloned version, cd into the directory and run
`poetry install` to install inside an virtualenv. If you want to install it
system-wide it can be installed with `pip install .`, but that has the issue
that it might not get the exact version of the dependencies due to not reading
the poetry.lock file.

## Windows screen lock detection

On Windows, the watcher treats an input desktop other than `Default` (normally
`Winlogon` while locked), or access denied when reading it, as locked. This uses
only read access to the current session's input desktop, without switching
desktops or changing input handling. The existing AFK loop then reports AFK at
lock detection even if a controller or other device keeps resetting idle time.

A UAC prompt **on the secure desktop counts as locked/AFK** for its duration.
If secure-desktop prompting is disabled and UAC stays on `Default`, the prompt
alone does not trigger AFK. Other desktop-query errors fall back to ordinary
idle-time detection; an empty desktop name does not assert a lock either.

To validate on Windows, run `python -u aw_watcher_afk/windows.py > lock-check.txt`
from a source checkout. Each second it writes idle seconds and the lock boolean.
Check that normal activity prints `False`, Win+L prints `True`, and unlocking
returns to `False`. Repeat **inside an RDP session**, locking/unlocking that
session rather than the client machine, and check a secure-desktop UAC prompt.
Also check the watcher's AFK timeline with idle below the timeout: lock should
start AFK at the next poll, input while locked must not clear AFK, and unlock
with fresh input should return to not-AFK. Stubbed API tests do not replace this
interactive console/RDP validation.

## Windows unexpected input diagnostic

For controller-related or unexplained Windows activity, see the
[read-only input diagnostic](docs/windows-input-diagnostic.md). It compares
Windows idle time with aggregate mouse/keyboard injection flags without
recording input content or changing AFK behavior.

## macOS: stay active during video and calls (opt-in)

By default, watching a video or sitting in a call without touching the keyboard
or mouse becomes AFK after the timeout. On macOS you can opt in to treating the
frontmost app as active while it keeps the display awake:

```sh
aw-watcher-afk --detect-media
```

or set `detect_media = true` in the `[aw-watcher-afk]` section of the config.

How it works and its limits:

- Once you have been idle for about 60 seconds (or earlier, when the timeout is
  shorter), the watcher checks (cached for 15 s) whether the frontmost app, or a
  direct child of it, holds an enabled `PreventUserIdleDisplaySleep` /
  `NoDisplaySleepAssertion` power assertion. `caffeinate`, `runningboardd` and
  `WindowServer` are ignored, and assertions made *on behalf of* the frontmost
  app by some other process do not count.
- Locking the screen always goes AFK, even while media keeps playing.
- The same audio playing while another app is in front does not count.
- Presence is recorded from when media was observed, so when playback stops or
  focus moves away AFK starts there, and time you were watching is never
  relabelled as AFK.
- If the check fails, ordinary idle detection applies. The flag is ignored on
  other platforms.
- Safari is not verified; Firefox is the tested workflow.

## Linux: stay active while the microphone is in use (opt-in)

A call in which you only talk and listen becomes AFK after the timeout. On
Linux you can opt in to treating a recording microphone as activity:

```sh
aw-watcher-afk --detect-mic
```

or set `detect_mic = true` in the `[aw-watcher-afk]` section of the config.

- It uses the same presence logic as `--detect-media` on macOS: once you have
  been idle for about 60 seconds, `pactl` (PulseAudio or PipeWire) is asked,
  cached for 15 s, whether a program records from a real input. Monitor sources
  (recording what the computer plays) do not count, nor do paused streams.
- Only which streams exist is read, never audio.
- Locking the screen always goes AFK, even during a call.
- Without `pactl`, or if it fails, ordinary idle detection applies.
