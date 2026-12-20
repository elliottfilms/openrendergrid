"""orgrid - the OpenRenderGrid app: starts the farm, opens its dashboard, keeps it updated.

  orgrid                 start the farm if needed and open the dashboard in your default browser (what the app icon runs)
  orgrid status          one-screen summary: farm, machines, jobs, Houdini seats, version, updates
  orgrid stop            stop the farm on every machine (asks first)
  orgrid update          check GitHub and install a newer version      (see: orgrid update --help)
  orgrid rollback        undo the last update
  orgrid install         add the app to this user's applications menu (and a desktop icon)
  orgrid uninstall       remove those again
"""
import os, sys, json, time, shutil, argparse, subprocess, threading, textwrap
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import farm_platform as P
import farm_update as U

BIN = os.path.join(P.FARM_DIR, "bin")
LOG = os.path.join(P.FARM_DIR, "logs", "app.log")
PORT, TUNNEL_PORT = 8765, 18765
os.environ.setdefault("SSH_AUTH_SOCK", f"/run/user/{os.getuid()}/keyring/ssh") if hasattr(os, "getuid") else None


def log(msg):
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a") as f: f.write(f"{time.strftime('%F %T')} {msg}\n")
    print(msg, flush=True)


def dbhost():
    try: return open(os.path.join(P.FARM_DIR, "dbhost")).read().strip() or P.hostname()
    except OSError: return P.hostname()


def ui_ok(port):
    import urllib.request
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=2).read(1)
        return True
    except Exception:
        return False


def ssh(host, cmd, timeout=15):
    return subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", host, cmd], capture_output=True, text=True, timeout=timeout)


def reach_dashboard():
    """URL of a working dashboard from this machine (directly, through an existing tunnel, or by opening one), else None."""
    if ui_ok(PORT): return f"http://127.0.0.1:{PORT}"
    if ui_ok(TUNNEL_PORT): return f"http://127.0.0.1:{TUNNEL_PORT}"
    db = dbhost()
    if db == P.hostname(): return None
    try:
        if ssh(db, f"curl -s -m3 -o /dev/null -w %{{http_code}} http://127.0.0.1:{PORT}/api/state").stdout.strip() != "200": return None
        subprocess.run(["ssh", "-f", "-N", "-o", "BatchMode=yes", "-o", "ExitOnForwardFailure=yes", "-o", "ConnectTimeout=8",
                        "-L", f"{TUNNEL_PORT}:127.0.0.1:{PORT}", db], capture_output=True, timeout=20)
    except Exception as e:
        log(f"could not open a tunnel to {db}: {e}"); return None
    for _ in range(10):
        if ui_ok(TUNNEL_PORT): return f"http://127.0.0.1:{TUNNEL_PORT}"
        time.sleep(0.5)
    return None


def db_state(host):
    """('up'|'off'|'blocked', detail). 'off' = switched off / not on the network (safe to take over). 'blocked' = the machine answers but will not
    let us in (unknown host key, refused login): taking over would split the farm, so that is reported instead."""
    import socket
    try: socket.gethostbyname(host)
    except OSError: return "off", "its name is no longer on the network"
    try: r = ssh(host, "true", timeout=20)
    except subprocess.TimeoutExpired: return "off", "it does not answer"
    if r.returncode == 0: return "up", ""
    e = (r.stderr or "").lower()
    if any(k in e for k in ("host key verification failed", "identification has changed", "permission denied")): return "blocked", (r.stderr or "").strip().splitlines()[-1][:160]
    return "off", (r.stderr or "").strip().splitlines()[-1][:120] if (r.stderr or "").strip() else "it does not answer"


def db_reachable(host):
    return db_state(host)[0] == "up"


def set_dbhost(new, reason):
    """Point the whole farm (the shared ~/.farm/dbhost) at `new`. The old value is kept in dbhost.history; the old database is never touched."""
    old = dbhost()
    with open(os.path.join(P.FARM_DIR, "dbhost.history"), "a") as f: f.write(f"{time.strftime('%F %T')} {old} -> {new} ({reason})\n")
    with open(os.path.join(P.FARM_DIR, "dbhost"), "w") as f: f.write(new + "\n")
    log(f"farm database machine changed: {old} -> {new} ({reason})")


def start_farm():
    if P.service_backend() != "systemd-user":
        raise SystemExit("Starting the farm from the app is only supported on Linux for now (see docs/windows.md).")
    P.notify("OpenRenderGrid", "Starting the farm on all machines. This takes about a minute.")
    log("farm-up: starting database, workers and dashboard")
    with open(LOG, "a") as lf:
        r = subprocess.run(["bash", os.path.join(BIN, "farm-up")], stdout=lf, stderr=subprocess.STDOUT, timeout=600)
    if r.returncode: log(f"farm-up exited with {r.returncode} (see {LOG})")
    for _ in range(60):
        url = reach_dashboard()
        if url: return url
        time.sleep(2)
    return None


def cmd_launch(a):
    try:
        import farm_trust; farm_trust.trust_self()          # this machine vouches for itself, so the others can ssh to it without a question
    except Exception as e:
        log(f"(ssh self-trust skipped: {e})")
    upd = None
    if U.check_due():                                    # at most once a day, in the background, never blocks the launch
        upd = threading.Thread(target=lambda: U.check(), daemon=True); upd.start()
    url = reach_dashboard()
    if not url:
        db, me = dbhost(), P.hostname()
        if db != me:
            state, why = db_state(db)
            if state == "blocked":
                msg = (f"{db} is on, but this machine is not allowed in ({why}). Fix that (for example run: ssh {db}  once and answer yes), "
                       f"then click the app again. Nothing was started so the farm is not split in two.")
                log(msg); P.notify("OpenRenderGrid: farm not started", msg); raise SystemExit(1)
            if state == "off":                      # the usual lab case: the machine that hosted the farm is off, so this one hosts it (works with a single machine)
                set_dbhost(me, f"{db} is not reachable: {why}")
                P.notify("OpenRenderGrid", f"{db} is off, so this machine is now running the farm. Jobs from {db}'s database stay there and return if you switch it back.")
        url = start_farm()
    if not url:
        P.notify("OpenRenderGrid", f"The farm did not come up. Details: {LOG}")
        log(f"The dashboard did not come up in time. See {LOG}"); raise SystemExit(1)
    window = (U._json(os.path.join(P.FARM_DIR, "app.json"), {}) or {}).get("window", "browser")     # "browser" (default) or "app" (own chrome-less window)
    how = (P.open_app_window(url) if window == "app" else P.open_default_browser(url)) or P.open_app_window(url)
    log(f"dashboard open at {url} ({how})")
    if upd: upd.join(20)
    c = U._json(U.CHECKED, {}) or {}
    if c.get("status") == "behind" and not a.quiet:
        P.notify("OpenRenderGrid update available", f"{c.get('commits', '?')} new change(s). Click Update in the dashboard header, or run: orgrid update")


def cmd_status(a):
    s = U.ui_state(); me = U.installed(); c = U._json(U.CHECKED, {}) or {}
    lines = [f"OpenRenderGrid {me.get('version', '?')}  ({(me.get('commit') or 'unlinked')[:8]} on {me.get('branch', '?')})  platform: {P.NAME}"]
    if not s:
        lines.append("farm: dashboard not reachable (start it with: orgrid)")
    else:
        w = s.get("workers", []); busy = [x for x in w if x.get("rendering")]
        lines.append(f"farm: {s.get('farm')}  machines: {len(w)}  rendering: {len(busy)}  jobs: {len(s.get('jobs', []))}")
        L = s.get("licences")
        if L: lines.append(f"Houdini seats: {L['free']} free of {L['total']}  (yours: {len(L['ours'])})")
    st = c.get("status")
    lines.append({"behind": f"update: {c.get('commits')} new change(s) on GitHub - run: orgrid update", "uptodate": "update: up to date",
                  "ahead": "update: installed version is newer than GitHub", "diverged": "update: " + c.get("note", "diverged"),
                  "unmanaged": "update: " + c.get("note", ""), "error": "update: could not check (" + c.get("error", "")[:90] + ")"}.get(st, "update: not checked yet (orgrid update --check)"))
    text = "\n".join(lines)
    if a.gui: gui_text("Farm status", text)
    else: print(text)


def gui_text(title, text):
    if P.has("zenity") and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        subprocess.run(["zenity", "--info", "--no-markup", f"--title={title}", f"--text={text}", "--width=480"])
    else:
        P.notify(title, text)


def gui_yes(title, text):
    return P.has("zenity") and subprocess.run(["zenity", "--question", "--no-markup", f"--title={title}", f"--text={text}", "--width=480"]).returncode == 0


def cmd_stop(a):
    if not a.yes and not (gui_yes("Stop the farm", "Stop the render farm on every machine?\nRunning renders will be interrupted.") if a.gui else
                          input("Stop the farm on every machine? Running renders will be interrupted. [y/N] ").strip().lower() == "y"):
        print("not stopped"); return
    r = subprocess.run(["bash", os.path.join(BIN, "farm-down")], capture_output=True, text=True, timeout=300)
    log("farm stopped" if r.returncode == 0 else f"farm-down exit {r.returncode}: {r.stderr[-200:]}")
    P.notify("OpenRenderGrid", "The farm has been stopped." if r.returncode == 0 else "Stopping the farm reported a problem; see " + LOG)


def cmd_update(a):
    try:
        if a.adopt:
            commit = a.adopt if len(a.adopt) >= 7 else U.check(save=False).get("remote")
            U.adopt(commit); print(f"linked this install to {commit[:8]}"); return
        if a.check or (a.gui and not a.apply):
            r = U.check()
            if r["status"] == "error": raise U.UpdateError(r["error"])
            if r["status"] == "behind":
                msg = f"{r['commits']} new change(s) on GitHub ({r['branch']}):\n" + "\n".join("  " + x for x in r.get("whats_new", [])[:8])
                if a.gui:
                    if gui_yes("OpenRenderGrid update", msg + "\n\nInstall now?"): U.apply(restart=True); P.notify("OpenRenderGrid", "Updated. Reload the dashboard.")
                else: print(msg + "\n\nInstall with: orgrid update")
            else:
                text = {"uptodate": "You are up to date.", "ahead": "Your installed version is newer than GitHub."}.get(r["status"], r.get("note", r["status"]))
                gui_text("OpenRenderGrid update", text) if a.gui else print(text)
            return
        U.apply(force=a.force, dry_run=a.dry_run, run_tests=not a.no_tests, restart=not a.no_restart)
    except U.UpdateError as e:
        print(f"update: {e}", file=sys.stderr)
        if a.gui: P.notify("OpenRenderGrid update failed", str(e)[:200])
        raise SystemExit(1)


def cmd_rollback(a):
    try: print("restored", U.rollback())
    except U.UpdateError as e: raise SystemExit(f"rollback: {e}")


# ------------------------------------------------------------------ desktop integration
ICON_SVG = os.path.join(P.FARM_DIR, "ui", "icon.svg")


def _desktop_entry(exe):
    return textwrap.dedent(f"""\
        [Desktop Entry]
        Type=Application
        Version=1.0
        Name=OpenRenderGrid
        GenericName=Render Farm
        Comment=Start the render farm and open its dashboard
        Exec={exe} launch
        Icon=openrendergrid
        Terminal=false
        Categories=Graphics;3DGraphics;
        Keywords=render;farm;houdini;deadline;
        StartupWMClass=openrendergrid
        StartupNotify=true
        Actions=Status;Update;Stop;

        [Desktop Action Status]
        Name=Farm status
        Exec={exe} status --gui

        [Desktop Action Update]
        Name=Check for updates
        Exec={exe} update --gui

        [Desktop Action Stop]
        Name=Stop the farm
        Exec={exe} stop --gui
        """)


def cmd_install(a):
    if P.IS_WIN: return install_windows()
    if not P.IS_LINUX: raise SystemExit("App installation is implemented for Linux (and sketched for Windows); see docs/windows.md")
    bindir = os.path.join(P.HOME, ".local", "bin"); os.makedirs(bindir, exist_ok=True)
    link = os.path.join(bindir, "orgrid")
    if os.path.lexists(link): os.remove(link)
    os.symlink(os.path.join(BIN, "orgrid"), link)
    icons = os.path.join(os.environ.get("XDG_DATA_HOME", os.path.join(P.HOME, ".local", "share")), "icons", "hicolor", "scalable", "apps")
    os.makedirs(icons, exist_ok=True); shutil.copy(ICON_SVG, os.path.join(icons, "openrendergrid.svg"))
    apps = P.install_prefix(); os.makedirs(apps, exist_ok=True)
    entry = os.path.join(apps, "openrendergrid.desktop")
    open(entry, "w").write(_desktop_entry(link)); os.chmod(entry, 0o755)
    if a.desktop:
        d = os.path.join(P.HOME, "Desktop")
        if os.path.isdir(d):
            shutil.copy(entry, os.path.join(d, "OpenRenderGrid.desktop")); os.chmod(os.path.join(d, "OpenRenderGrid.desktop"), 0o755)
            subprocess.run(["gio", "set", os.path.join(d, "OpenRenderGrid.desktop"), "metadata::trusted", "true"], capture_output=True)
    for c in (["update-desktop-database", apps], ["gtk-update-icon-cache", "-f", "-t", os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(icons))))]):
        if P.has(c[0]): subprocess.run(c, capture_output=True)
    print(f"installed: {entry}\n           {link}" + ("\n           ~/Desktop/OpenRenderGrid.desktop" if a.desktop else ""))
    print("Find it by pressing Super and typing 'OpenRenderGrid'. Right-click its icon for Status / Check for updates / Stop.")


def cmd_uninstall(a):
    gone = []
    for p in (os.path.join(P.install_prefix(), "openrendergrid.desktop"), os.path.join(P.HOME, "Desktop", "OpenRenderGrid.desktop"),
              os.path.join(P.HOME, ".local", "bin", "orgrid"),
              os.path.join(os.environ.get("XDG_DATA_HOME", os.path.join(P.HOME, ".local", "share")), "icons", "hicolor", "scalable", "apps", "openrendergrid.svg")):
        if os.path.lexists(p): os.remove(p); gone.append(p)
    if P.has("update-desktop-database"): subprocess.run(["update-desktop-database", P.install_prefix()], capture_output=True)
    print("removed:\n  " + ("\n  ".join(gone) if gone else "nothing (not installed)") + "\n(the farm itself in ~/.farm is untouched)")


def install_windows():
    """UNTESTED sketch: a Start Menu shortcut that runs the app with the Python that ran this command."""
    lnk = os.path.join(P.install_prefix(), "OpenRenderGrid.lnk")
    py = sys.executable.replace("python.exe", "pythonw.exe")
    ps = (f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{lnk}');$s.TargetPath='{py}';"
          f"$s.Arguments='\"{os.path.join(BIN, 'farm_app.py')}\" launch';$s.WorkingDirectory='{P.FARM_DIR}';$s.Save()")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)
    print(f"created {lnk} (Windows support is experimental: see docs/windows.md)")


def main(argv=None):
    p = argparse.ArgumentParser(prog="orgrid", description="OpenRenderGrid app", formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    sp = p.add_subparsers(dest="cmd")
    q = sp.add_parser("launch", help="start the farm if needed and open the dashboard"); q.add_argument("--quiet", action="store_true"); q.set_defaults(f=cmd_launch)
    q = sp.add_parser("status", help="summary of farm, seats, version"); q.add_argument("--gui", action="store_true"); q.set_defaults(f=cmd_status)
    q = sp.add_parser("stop", help="stop the farm on every machine"); q.add_argument("--yes", action="store_true"); q.add_argument("--gui", action="store_true"); q.set_defaults(f=cmd_stop)
    q = sp.add_parser("update", help="check for and install updates from GitHub")
    q.add_argument("--check", action="store_true", help="only look, change nothing"); q.add_argument("--dry-run", action="store_true", help="list the files that would change")
    q.add_argument("--apply", action="store_true"); q.add_argument("--force", action="store_true", help="install even if jobs are running or the versions diverged")
    q.add_argument("--no-tests", action="store_true"); q.add_argument("--no-restart", action="store_true", help="do not restart the dashboard afterwards")
    q.add_argument("--adopt", metavar="COMMIT|latest", help="record which commit this install corresponds to"); q.add_argument("--gui", action="store_true"); q.set_defaults(f=cmd_update)
    sp.add_parser("rollback", help="restore the version before the last update").set_defaults(f=cmd_rollback)
    q = sp.add_parser("install", help="add the app to the applications menu"); q.add_argument("--desktop", action="store_true", help="also put an icon on the Desktop"); q.set_defaults(f=cmd_install)
    sp.add_parser("uninstall", help="remove the app launcher").set_defaults(f=cmd_uninstall)
    a = p.parse_args(argv)
    if not a.cmd: a = p.parse_args(["launch"])
    a.f(a)


if __name__ == "__main__":
    main()
