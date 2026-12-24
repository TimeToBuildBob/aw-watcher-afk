import logging
import os
import subprocess
import sys
import time
from time import monotonic, sleep
from typing import Dict, Optional

from .listeners import GamepadListener, KeyboardListener, MouseListener

# Idle time is elapsed time, so measure it on a clock that DST changes, NTP
# steps and manual clock changes can't move. On Linux, CLOCK_BOOTTIME also
# keeps counting during suspend, so a resume without input still reports the
# time away.
#
# This module is the Linux implementation: afk.py imports it only when
# platform.system() == "Linux" (Darwin uses macos.py, Windows uses windows.py).
# The monotonic fallback exists so the module can still be imported by tests on
# other platforms (CLOCK_BOOTTIME is Linux-only); it is not a macOS/BSD code
# path in production.
if sys.platform.startswith("linux"):

    def _elapsed() -> float:
        return time.clock_gettime(time.CLOCK_BOOTTIME)

else:

    def _elapsed() -> float:
        return time.monotonic()


class LastInputUnix:
    def __init__(self):
        self.logger = logging.getLogger(__name__)
        # self.logger.setLevel(logging.DEBUG)

        self._start_listeners()
        self.last_activity = _elapsed()

    def _start_listeners(self):
        self._start_mouse_listener()
        self._start_keyboard_listener()
        self._start_gamepad_listener()

    def _start_mouse_listener(self):
        self.mouseListener = MouseListener()
        self.mouseListener.start()

    def _start_keyboard_listener(self):
        self.keyboardListener = KeyboardListener()
        self.keyboardListener.start()

    def _start_gamepad_listener(self):
        # Optional: gamepad support via evdev (Linux only).
        # Starts silently if evdev is not installed or no gamepads are found.
        self.gamepadListener = GamepadListener()
        self.gamepadListener.start()

    def _check_listeners(self):
        """Check if input listeners are still alive, restart if dead.

        Pynput listeners can silently die when the X server restarts
        (e.g. after suspend/resume, display server crash, or session switch).
        Without this check, the watcher would permanently report AFK.

        See: https://github.com/ActivityWatch/aw-watcher-afk/issues/27
        """
        # Only restart the gamepad listener if it was actually running before
        # and all its threads died (e.g. device unplugged). Without this guard,
        # systems without a gamepad would trigger a restart on every poll,
        # since is_alive() is always False when start() returned early.
        mouse_died = not self.mouseListener.is_alive()
        keyboard_died = not self.keyboardListener.is_alive()
        gamepad_died = self.gamepadListener.needs_restart()
        if not (mouse_died or keyboard_died or gamepad_died):
            return

        if gamepad_died and (mouse_died or keyboard_died):
            self.logger.warning(
                "All input listeners died (X server restart?), reinitializing..."
            )
        elif gamepad_died:
            self.logger.warning(
                "Gamepad listener died (device removed?), reinitializing..."
            )
        else:
            self.logger.warning(
                "Input listeners died (X server restart?), reinitializing..."
            )
        # When recovering the keyboard or mouse listener (e.g. after an X
        # server restart), also rescan for gamepads if none is being read: a
        # controller connected since the last scan would otherwise stay
        # invisible, because needs_restart() is False when no gamepad was found.
        rescan_gamepad = gamepad_died or (
            (mouse_died or keyboard_died) and not self.gamepadListener.is_alive()
        )
        # Restart only the listeners that actually died. Stopping a healthy
        # pynput listener discards events it has already buffered, and stopping
        # a healthy keyboard listener also drops its held-key state, so
        # restarting everything because a gamepad disconnected could lose input
        # that has not been polled yet.
        replaced = []
        if mouse_died:
            replaced.append(self.mouseListener)
        if keyboard_died:
            replaced.append(self.keyboardListener)
        if rescan_gamepad:
            replaced.append(self.gamepadListener)
        # Only a listener that is still running needs stop(), as on master; a
        # dead one is just replaced.
        for listener in replaced:
            if listener.is_alive():
                listener.stop()
        # A replaced listener may still hold input recorded before it stopped
        # (e.g. a button pressed just before the controller disconnected, or on
        # a second controller whose reader was still running). stop() leaves
        # the event flag intact, so read it after stopping, when no more input
        # can arrive, and before the poll moves on to the new listeners.
        had_pending_input = any(listener.has_new_event() for listener in replaced)
        if mouse_died:
            self._start_mouse_listener()
        if keyboard_died:
            self._start_keyboard_listener()
        if rescan_gamepad:
            self._start_gamepad_listener()
        # A dead keyboard or mouse listener couldn't record input, so its
        # stale last_activity would report a false AFK gap: reset it. A
        # gamepad dying (e.g. a controller powering off while the user is
        # away) says nothing about keyboard/mouse input, so keep the idle
        # time rather than marking an away user as active.
        if mouse_died or keyboard_died or had_pending_input:
            self.last_activity = _elapsed()

    def seconds_since_last_input(self) -> float:
        # TODO: This has a delay of however often it is called.
        #       Could be solved by creating a custom listener.
        self._check_listeners()
        now = _elapsed()
        has_event = (
            self.mouseListener.has_new_event()
            or self.keyboardListener.has_new_event()
            or self.gamepadListener.has_new_event()
        )
        if has_event:
            self.logger.debug("New event")
            self.last_activity = now
            # Get/clear events
            self.mouseListener.next_event()
            self.keyboardListener.next_event()
            self.gamepadListener.next_event()
        return now - self.last_activity


_last_input_unix = None


def seconds_since_last_input():
    global _last_input_unix

    if _last_input_unix is None:
        _last_input_unix = LastInputUnix()

    return _last_input_unix.seconds_since_last_input()


logger = logging.getLogger(__name__)

# Set to False once we know loginctl isn't installed (non-systemd systems),
# so we stop spawning a process on every poll.
_loginctl_available = True
# Last state loginctl confirmed. A failed query returns this instead of
# False, so a brief failure while locked doesn't read as an unlock.
_last_locked = False
# When the current streak of failed queries began (time.monotonic()), or None
# if the last query succeeded.
_failing_since: Optional[float] = None
# How long the last confirmed lock state is trusted while queries keep failing.
# Long enough to ride out a logind restart or a slow bus, short enough that a
# lock that can no longer be re-confirmed can't pin the watcher AFK forever
# after the user has unlocked and resumed activity.
_LOCK_STATE_TRUST_SECONDS = 300.0
# loginctl is a separate process, so while the screen is unlocked ask at most
# this often and answer from the last query in between. A lock is then noticed
# up to this late; until then the ordinary idle timeout applies as before. A
# locked answer is never reused, so an unlock is noticed on the next poll
# instead of holding the user AFK while they are typing.
_QUERY_INTERVAL_SECONDS = 30.0
# When loginctl was last started (time.monotonic()), or None before the first.
_last_query_at: Optional[float] = None
# What the last query answered; returned until the next one is due while unlocked.
_last_answer = False


def _system_env() -> Dict[str, str]:
    """The environment for a system program, without PyInstaller's libraries.

    The packaged watcher runs with LD_LIBRARY_PATH pointing at its bundled
    libraries, which a system binary such as loginctl may fail to load with.
    PyInstaller keeps the original value in LD_LIBRARY_PATH_ORIG.
    """
    env = dict(os.environ)
    if getattr(sys, "frozen", False):
        orig = env.pop("LD_LIBRARY_PATH_ORIG", None)
        if orig is not None:
            env["LD_LIBRARY_PATH"] = orig
        else:
            env.pop("LD_LIBRARY_PATH", None)
    return env


def _after_failed_query() -> bool:
    """Return the screen-lock state to report after a failed loginctl query.

    A short failure streak keeps the last confirmed state, so a blip while
    locked doesn't emit a false ``not-afk`` transition and split the locked AFK
    interval. Once the streak has lasted ``_LOCK_STATE_TRUST_SECONDS`` the
    confirmed lock can no longer be trusted: we log one warning and fall back to
    unlocked, so real activity can bring the watcher back from AFK. Recovery is
    automatic on the first successful query.
    """
    global _last_locked, _failing_since

    now = monotonic()
    if _failing_since is None:
        _failing_since = now
    if _last_locked and now - _failing_since >= _LOCK_STATE_TRUST_SECONDS:
        logger.warning(
            "loginctl has been failing for %.0fs; no longer trusting the last "
            "confirmed locked state",
            now - _failing_since,
        )
        _last_locked = False
    return _last_locked


def is_screen_locked() -> bool:
    """Return True if the logind session reports the screen as locked.

    While unlocked, queried at most every ``_QUERY_INTERVAL_SECONDS``; calls in
    between return the last answer. While locked, every call queries, so an
    unlock is seen at once.
    """
    global _last_query_at, _last_answer

    now = monotonic()
    if (
        not _last_answer
        and _last_query_at is not None
        and now - _last_query_at < _QUERY_INTERVAL_SECONDS
    ):
        return _last_answer
    _last_query_at = now
    _last_answer = _query_screen_locked()
    return _last_answer


def _query_screen_locked() -> bool:
    """Ask logind whether the session's screen is locked.

    Reads the session's ``LockedHint`` property, which desktop environments
    and lockers set via logind when the screen locks (GNOME, KDE Plasma, and
    others). Lockers that don't set it (e.g. plain i3lock) are not detected.

    Uses ``$XDG_SESSION_ID`` if set, else logind's ``auto`` session (the
    caller's session, or the user's display session). If a query fails, the
    last confirmed state is returned (False if there is none yet) for up to
    ``_LOCK_STATE_TRUST_SECONDS``, after which it falls back to unlocked. The
    check recovers on the first successful query.
    """
    global _loginctl_available, _last_locked, _failing_since

    if not _loginctl_available:
        return False

    session = os.environ.get("XDG_SESSION_ID") or "auto"
    try:
        result = subprocess.run(
            ["loginctl", "show-session", session, "-p", "LockedHint", "--value"],
            capture_output=True,
            text=True,
            timeout=2,
            env=_system_env(),
        )
    except FileNotFoundError:
        logger.info("loginctl not found, screen lock detection disabled")
        _loginctl_available = False
        _last_locked = False
        return False
    except (OSError, subprocess.TimeoutExpired) as e:
        logger.debug(f"Failed to query screen lock state: {e}")
        return _after_failed_query()

    if result.returncode != 0:
        logger.debug(f"loginctl failed: {result.stderr.strip()}")
        return _after_failed_query()
    _failing_since = None
    _last_locked = result.stdout.strip() == "yes"
    return _last_locked


if __name__ == "__main__":
    while True:
        sleep(1)
        print(seconds_since_last_input(), is_screen_locked())
