"""Yield-to-user guard logic. Opt-in (create ~/.farm/idle_guard_on). Never acts when idle time is unknown."""
import json, os, re, subprocess, time

DEFAULTS = {"active_below": 15, "resume_after": 300, "quiet_hours": None}   # seconds, seconds, e.g. [19, 8] = free to render 19:00-08:00


def load_config(path=None):
    cfg = dict(DEFAULTS)
    try:
        cfg.update(json.load(open(path or os.path.expanduser("~/.farm/idle_guard.json"))))
    except (OSError, ValueError):
        pass
    return cfg


def in_hours(hour, window):
    """True if hour (0-23) is inside window [start, end) - wraps past midnight (e.g. [19, 8])."""
    if not window:
        return False
    a, b = window
    return a <= hour < b if a < b else (hour >= a or hour < b)


def get_idle_seconds(run=subprocess.run, env=None):
    """Seconds since the last keyboard/mouse input on this machine's GNOME session, or None if unknown."""
    e = dict(os.environ if env is None else env)
    e.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    e.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={e['XDG_RUNTIME_DIR']}/bus")
    try:
        r = run(["gdbus", "call", "--session", "--dest", "org.gnome.Mutter.IdleMonitor", "--object-path", "/org/gnome/Mutter/IdleMonitor/Core",
                 "--method", "org.gnome.Mutter.IdleMonitor.GetIdletime"], capture_output=True, text=True, timeout=5, env=e)
        m = re.search(r"uint64 (\d+)", r.stdout)
        return int(m.group(1)) / 1000.0 if m else None
    except Exception:  # noqa
        return None


class Guard:
    """step(idle_s, hour) -> 'yield' | 'resume' | None, with hysteresis so the worker does not flap."""

    def __init__(self, cfg=None):
        self.cfg = cfg or dict(DEFAULTS)
        self.yielded = False

    def step(self, idle_s, hour):
        if idle_s is None:                     # unknown -> never change anything
            return None
        if in_hours(hour, self.cfg.get("quiet_hours")):
            if self.yielded:
                self.yielded = False
                return "resume"
            return None
        if not self.yielded and idle_s < self.cfg["active_below"]:
            self.yielded = True
            return "yield"
        if self.yielded and idle_s >= self.cfg["resume_after"]:
            self.yielded = False
            return "resume"
        return None
