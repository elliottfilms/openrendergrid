"""Windows bring-up for a one-PC farm (database + Deadline worker), running as the current user: no administrator rights, no services.

  python farm_win.py check      what is installed / missing (read-only)
  python farm_win.py up         start the database and the worker and keep them running (restarts them if they stop)
  python farm_win.py down       stop them
  python farm_win.py status
  python farm_win.py autostart on|off   start the farm automatically when you log in (current user only)

STATUS: written but NOT yet run on a real Windows PC (see docs/windows.md). Paths follow the Linux farm's layout under one root folder.
"""
import os, sys, json, time, subprocess
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import farm_platform as P

CONF = os.path.join(P.FARM_DIR, "windows.json")
RUN = os.path.join(P.FARM_DIR, "run")
LOGS = os.path.join(P.FARM_DIR, "logs")
SUPERVISOR_PID = os.path.join(RUN, "supervisor.pid")


def config():
    root = r"D:\Thinkbox"
    c = {"root": root}
    try: c.update(json.load(open(CONF)))
    except (OSError, ValueError): pass
    r = c["root"]
    c.setdefault("mongod", os.path.join(r, "mongo", "bin", "mongod.exe"))
    c.setdefault("dbpath", os.path.join(r, "db"))
    c.setdefault("client", os.path.join(r, "Deadline10"))
    c.setdefault("repository", os.path.join(r, "DeadlineRepository10"))
    c.setdefault("dbport", 27017)
    return c


def deadline_env(c):
    """Environment the worker needs so it keeps all its data under the client folder (same idea as the Linux worker-fg.sh)."""
    e = dict(os.environ)
    cl = c["client"]
    e.update(DEADLINE_PATH=os.path.join(cl, "bin"), DEADLINE_CONFIG_FILE=os.path.join(cl, "deadline.ini"), DEADLINE_LOG_PATH=os.path.join(cl, "logs"),
             DEADLINE_LOCAL_USER_PATH=os.path.join(cl, "local"), DEADLINE_SYSTEM_PATH=os.path.join(cl, "system"), DEADLINE_ROAMING_USER_PATH=os.path.join(cl, "roaming"))
    return e


def prerequisites(c=None):
    c = c or config()
    chk = {
        "python 3.9+": sys.version_info >= (3, 9) and "WindowsApps" not in sys.executable,
        "mongod.exe": os.path.exists(c["mongod"]),
        "deadlinecommand.exe": os.path.exists(os.path.join(c["client"], "bin", "deadlinecommand.exe")),
        "deadlineworker.exe": os.path.exists(os.path.join(c["client"], "bin", "deadlineworker.exe")),
        "repository": os.path.isdir(os.path.join(c["repository"], "settings")),
        "git (for updates)": P.has("git"),
    }
    return chk


def houdini_dirs():
    base = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Side Effects Software")
    try: return sorted((os.path.join(base, d) for d in os.listdir(base) if d.lower().startswith("houdini ") and os.path.exists(os.path.join(base, d, "bin", "hython.exe"))), reverse=True)
    except OSError: return []


def cmd_check():
    c = config(); ok = True
    print(f"farm folder: {c['root']}")
    for k, v in prerequisites(c).items():
        print(f"  {'ok     ' if v else 'MISSING'} {k}"); ok &= bool(v) or k.startswith("git")
    print("  Houdini:", ", ".join(os.path.basename(h) for h in houdini_dirs()) or "none found")
    return 0 if ok else 1


# ------------------------------------------------------------------ supervisor
def _pidfile(name): return os.path.join(RUN, name + ".pid")


def _read_pid(path):
    try: return int(open(path).read().strip())
    except (OSError, ValueError): return None


def start_mongod(c):
    os.makedirs(c["dbpath"], exist_ok=True)
    cmd = [c["mongod"], "--dbpath", c["dbpath"], "--bind_ip", "127.0.0.1", "--port", str(c["dbport"]), "--logpath", os.path.join(LOGS, "mongod.log"), "--logappend"]
    return P.detached_popen(cmd, os.path.join(LOGS, "mongod-stdout.log"))


def start_worker(c):
    return P.detached_popen([os.path.join(c["client"], "bin", "deadlineworker.exe"), "-nogui"], os.path.join(LOGS, "worker-stdout.log"), env=deadline_env(c))


SERVICES = (("mongod", start_mongod), ("worker", start_worker))


def supervise(c=None, once=False, sleep=time.sleep, start=None):
    """Keep every service running. A service that exits is started again after a short pause; the worker waits for the database."""
    c = c or config(); os.makedirs(RUN, exist_ok=True); os.makedirs(LOGS, exist_ok=True)
    open(SUPERVISOR_PID, "w").write(str(os.getpid()))
    procs = {}
    while True:
        for name, fn in (start or SERVICES):
            p = procs.get(name)
            if p is not None and p.poll() is None: continue
            if p is not None: print(f"{time.strftime('%F %T')} {name} exited with {p.returncode}; restarting", flush=True)
            procs[name] = fn(c)
            open(_pidfile(name), "w").write(str(procs[name].pid))
            if name == "mongod": sleep(8)               # give the database a moment before the worker connects
        if once: return procs
        sleep(10)


def cmd_up():
    if not all(v for k, v in prerequisites().items() if not k.startswith("git")):
        print("Not ready:"); cmd_check(); return 1
    if P.pid_alive(_read_pid(SUPERVISOR_PID)): print("already running"); return 0
    P.detached_popen([sys.executable, os.path.abspath(__file__), "supervise"], os.path.join(LOGS, "supervisor.log"))
    print("farm starting (database + worker). Check with: python farm_win.py status")
    return 0


def cmd_down():
    for name in ("supervisor", "worker", "mongod"):       # supervisor first so it does not restart the others
        pid = _read_pid(_pidfile(name))
        if pid and P.pid_alive(pid): P.kill_tree(pid); print(f"stopped {name}")
        try: os.remove(_pidfile(name))
        except OSError: pass
    return 0


def cmd_status():
    for name in ("supervisor", "mongod", "worker"):
        print(f"{name}: {'running' if P.pid_alive(_read_pid(_pidfile(name))) else 'stopped'}")
    return 0


def cmd_autostart(on):
    if not P.IS_WIN: print("autostart is for Windows only"); return 1
    import winreg
    key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_SET_VALUE)
    if on: winreg.SetValueEx(key, "OpenRenderGrid", 0, winreg.REG_SZ, f'"{sys.executable.replace("python.exe", "pythonw.exe")}" "{os.path.abspath(__file__)}" up')
    else:
        try: winreg.DeleteValue(key, "OpenRenderGrid")
        except FileNotFoundError: pass
    print("autostart " + ("on" if on else "off")); return 0


def main(argv=None):
    a = (argv or sys.argv[1:]) or ["check"]
    if a[0] == "check": return cmd_check()
    if a[0] == "up": return cmd_up()
    if a[0] == "down": return cmd_down()
    if a[0] == "status": return cmd_status()
    if a[0] == "supervise": supervise(); return 0
    if a[0] == "autostart" and len(a) > 1 and a[1] in ("on", "off"): return cmd_autostart(a[1] == "on")
    print(__doc__); return 2


if __name__ == "__main__":
    sys.exit(main())
