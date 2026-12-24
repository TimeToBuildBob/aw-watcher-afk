import sys
if sys.platform == "darwin":
    import time
    from aw_watcher_afk import macos
    io = macos._IOKitIdle()
    a = io.seconds(); time.sleep(3); b = io.seconds()
    print("IOKit HIDIdleTime", a, b, "on console:", macos._on_console(), "function:", macos.seconds_since_last_input())
else:
    from aw_watcher_afk import windows as w
    now = w._getTickCount64()
    ticks = iter([(now - 1000) & 0xFFFFFFFF, (now - 3 * 3600 * 1000) & 0xFFFFFFFF, (now + 3600 * 1000) & 0xFFFFFFFF])
    w._getLastInputTick = lambda: next(ticks)
    for label in ["input 1 s ago", "reading goes back 3 h", "reading 1 h in the future"]:
        print(label, "-> idle", round(w.seconds_since_last_input(), 1), "s")
