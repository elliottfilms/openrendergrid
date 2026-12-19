"""Everything that differs between operating systems lives here, so the rest of the farm can ask instead of assuming.

Linux is the only fully working platform today. Windows and macOS entries below are the agreed seams for porting
(see docs/windows.md); they are not tested on those systems yet and each says so.
"""
import os, sys, shutil, subprocess, webbrowser

IS_WIN = sys.platform.startswith("win")
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")
NAME = "windows" if IS_WIN else "macos" if IS_MAC else "linux"

HOME = os.path.expanduser("~")
FARM_DIR = os.environ.get("ORGRID_HOME") or os.path.join(HOME, ".farm")          # code + small state (same place on every OS)
BACKUP_DIR = os.path.join(HOME, ".farm-backups")
CACHE_DIR = os.path.join(HOME, ".farm-cache")
CODE_DIRS = ("bin", "ui", "houdini", "docs", "tests", "dlwrap")                     # replaced by an update; everything else is user data


def exe(name):
    """Executable file name for this OS (deadlinecommand -> deadlinecommand.exe on Windows)."""
    return name + (".exe" if IS_WIN else "")


def deadline_dir():
    return os.path.join(HOME, "Thinkbox", "Deadline10")


def deadline_command():
    return os.path.join(deadline_dir(), "bin", exe("deadlinecommand"))


def script_cmd(path, *args):
    """Command list that runs one of the farm's scripts. Windows has no shebang lines, so run it through Python there."""
    if path.endswith(".py") or IS_WIN:
        return [sys.executable, path, *args]
    return [path, *args]


def has(cmd):
    return shutil.which(cmd) is not None


def hostname():
    import socket
    return socket.gethostname().split(".")[0]


def service_backend():
    """How long-running farm services (database, worker, dashboard) are kept alive on this OS.
    linux: systemd user units (implemented, farm-svc). windows: Task Scheduler (NOT implemented). macos: launchd (NOT implemented)."""
    if IS_LINUX and has("systemctl"):
        return "systemd-user"
    return None


def notify(title, message):
    """Desktop notification; silent no-op when the OS has no way to show one."""
    try:
        if IS_LINUX and has("notify-send"):
            subprocess.run(["notify-send", "-a", "OpenRenderGrid", "-i", "openrendergrid", title, message], timeout=5)
        elif IS_MAC:
            subprocess.run(["osascript", "-e", f'display notification "{message}" with title "{title}"'], timeout=5)
        elif IS_WIN:    # untested: a balloon-less fallback that always works
            subprocess.run(["powershell", "-NoProfile", "-Command",
                            f"Add-Type -AssemblyName PresentationFramework;[void][System.Windows.MessageBox]::Show('{message}','{title}')"], timeout=60)
    except Exception:
        pass


def _browsers():
    if IS_WIN:       # untested
        pf = [os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")]
        c = [os.path.join(p, r"Google\Chrome\Application\chrome.exe") for p in pf] + [os.path.join(p, r"Microsoft\Edge\Application\msedge.exe") for p in pf]
        return [x for x in c if os.path.exists(x)]
    if IS_MAC:       # untested
        return [x for x in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",) if os.path.exists(x)]
    return [p for p in (shutil.which("google-chrome"), shutil.which("google-chrome-stable"), shutil.which("chromium"), shutil.which("chromium-browser")) if p]


def open_app_window(url):
    """Open the dashboard in its own chrome-less window (like an app) when a Chromium-family browser exists, else a normal browser tab."""
    for b in _browsers():
        try:
            args = [b, f"--app={url}"] + (["--class=openrendergrid"] if IS_LINUX else [])
            subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=not IS_WIN)
            return "app-window"
        except Exception:
            continue
    try:
        webbrowser.open(url, new=1)
        return "browser-tab"
    except Exception:
        return None


def open_default_browser(url):
    """Open the URL in the user's default web browser (a new tab in the window they already use)."""
    try:
        if IS_LINUX and os.path.exists("/usr/bin/xdg-open"):      # the system one; a PATH entry may point at some app's own wrapper
            subprocess.Popen(["/usr/bin/xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return "default-browser"
        return "default-browser" if webbrowser.open(url, new=2) else None
    except Exception:
        return None


def pid_alive(pid):
    """Is this process id running? (Never os.kill(pid, 0) on Windows: there it terminates the process.)"""
    if not pid: return False
    if IS_WIN:
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"], capture_output=True, text=True).stdout
        return f'"{pid}"' in out
    try:
        os.kill(pid, 0); return True
    except OSError:
        return False


def kill_tree(pid):
    if IS_WIN: subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    else:
        try: os.kill(pid, 15)
        except OSError: pass


def detached_popen(cmd, log_path, env=None, cwd=None):
    """Start a long-running child that survives this process and writes to a log file (Windows: no console window)."""
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    lf = open(log_path, "ab")
    kw = {"creationflags": 0x00000008 | 0x00000200 | 0x08000000} if IS_WIN else {"start_new_session": True}   # DETACHED | NEW_PROCESS_GROUP | NO_WINDOW
    return subprocess.Popen(cmd, stdout=lf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env, cwd=cwd, **kw)


def _sd_env():
    e = dict(os.environ); uid = os.getuid()
    e.setdefault("XDG_RUNTIME_DIR", f"/run/user/{uid}"); e.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{uid}/bus")
    return e


def run_service(unit, cmd, log_path=None):
    """Run a long job as its own service so it survives the dashboard restarting or the browser closing (Linux: transient systemd user unit)."""
    if service_backend() == "systemd-user":
        subprocess.run(["systemd-run", "--user", "-q", f"--unit={unit}", "--collect", "-p", "Restart=on-failure", "-p", "RestartSec=20", *cmd], env=_sd_env(), check=True, capture_output=True)
        return "systemd"
    detached_popen(cmd, log_path or os.path.join(FARM_DIR, "logs", unit + ".log")); return "process"


def service_active(unit):
    if service_backend() != "systemd-user": return None
    return subprocess.run(["systemctl", "--user", "is-active", "--quiet", unit], env=_sd_env()).returncode == 0


def stop_service(unit):
    if service_backend() == "systemd-user": subprocess.run(["systemctl", "--user", "stop", unit], env=_sd_env(), capture_output=True)


def install_prefix():
    """Where per-user launchers go."""
    if IS_WIN:
        return os.path.join(os.environ.get("APPDATA", HOME), "Microsoft", "Windows", "Start Menu", "Programs")
    if IS_MAC:
        return os.path.join(HOME, "Applications")
    return os.path.join(os.environ.get("XDG_DATA_HOME", os.path.join(HOME, ".local", "share")), "applications")
