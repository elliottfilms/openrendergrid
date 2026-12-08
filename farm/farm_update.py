"""Online updates for the farm, pulled from GitHub.

Safe by design: it only ever changes the farm's own code files, never your jobs, settings or database; it refuses to
downgrade, runs the unit tests on the new version before touching anything, waits for running jobs to finish, keeps a
backup of what it replaced and can roll back with one command.

  orgrid update --check         is there something newer?  (no changes)
  orgrid update --dry-run       show which files would change
  orgrid update                 download, test, back up, apply, restart the dashboard
  orgrid rollback               put the previous version back
"""
import os, sys, re, json, time, shutil, tarfile, subprocess, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import farm_platform as P

CONF = os.path.join(P.FARM_DIR, "update.json")
INSTALLED = os.path.join(P.FARM_DIR, "installed.json")
STATUS = os.path.join(P.FARM_DIR, "update_status.json")      # read by the dashboard while an update runs
CHECKED = os.path.join(P.FARM_DIR, "update_check.json")      # last check result, shown by the dashboard
LOCK = os.path.join(P.FARM_DIR, "run", "update.lock")
DEFAULTS = {"repo": "https://github.com/elliottfilms/openrendergrid.git", "branch": "dev", "check_hours": 24, "keep_backups": 5}
GIT_ENV = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never", "LC_ALL": "C"}


class UpdateError(Exception):
    pass


def _json(path, default=None):
    try:
        with open(path) as f: return json.load(f)
    except Exception:
        return default


def _save(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f: json.dump(obj, f, indent=1)
    os.replace(tmp, path)


def config():
    c = dict(DEFAULTS); c.update(_json(CONF, {}) or {})
    if os.environ.get("ORGRID_REPO"): c["repo"] = os.environ["ORGRID_REPO"]
    if os.environ.get("ORGRID_BRANCH"): c["branch"] = os.environ["ORGRID_BRANCH"]
    return c


def say(msg):
    print(msg, flush=True)


def status(state, msg, **kw):
    _save(STATUS, {"state": state, "msg": msg, "ts": time.time(), **kw})


# ------------------------------------------------------------------ git
def git(*args, cwd=None, timeout=180, check=True):
    try:
        r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout, env=GIT_ENV)
    except FileNotFoundError:
        raise UpdateError("git is not installed on this machine")
    except subprocess.TimeoutExpired:
        raise UpdateError("GitHub did not answer in time (network or sign-in problem)")
    if check and r.returncode:
        err = (r.stderr or r.stdout).strip().splitlines()
        hint = ""
        if any(k in (r.stderr or "").lower() for k in ("authentication", "could not read username", "not found", "403", "401")):
            hint = " - the repository may be private: sign in with `gh auth login` (or make the repository public) and try again"
        raise UpdateError(f"git {args[0]} failed: {err[-1] if err else r.returncode}{hint}")
    return r.stdout.strip()


def _cache(conf):
    d = os.path.join(P.CACHE_DIR, "repo")
    if not os.path.isdir(os.path.join(d, ".git")):
        os.makedirs(P.CACHE_DIR, exist_ok=True)
        git("clone", "--quiet", "--no-checkout", conf["repo"], d, timeout=300)
    elif git("remote", "get-url", "origin", cwd=d, check=False) != conf["repo"]:
        git("remote", "set-url", "origin", conf["repo"], cwd=d)
    return d


def _fetch(conf):
    d = _cache(conf); b = conf["branch"]
    git("fetch", "--quiet", "origin", f"+refs/heads/{b}:refs/remotes/origin/{b}", cwd=d, timeout=300)
    return d, git("rev-parse", f"origin/{b}", cwd=d)


# ------------------------------------------------------------------ installed state
def installed():
    i = _json(INSTALLED, {}) or {}
    try: i["version"] = open(os.path.join(P.FARM_DIR, "VERSION")).read().strip()
    except Exception: i.setdefault("version", "unknown")
    return i


def adopt(commit, branch=None):
    """Record which commit of the repository the files in ~/.farm correspond to."""
    i = _json(INSTALLED, {}) or {}
    i.update(commit=commit, branch=branch or config()["branch"], adopted=time.time())
    _save(INSTALLED, i)


# ------------------------------------------------------------------ repo layout -> installed layout
def _tests_to_install_layout(b):
    """The repo keeps scripts in farm/, the installed copy keeps them in bin/ (exact inverse of scripts/sync_from_farm.sh)."""
    s = b.decode()
    s = s.replace('"..", "farm"', '"..", "bin"').replace(', "farm")', ', "bin")').replace("/../farm", "/../bin")
    return s.encode()


def mapping(clone):
    """Yield (source file, destination path relative to ~/.farm, transform or None)."""
    def walk(top):
        for d, ds, fs in os.walk(os.path.join(clone, top)):
            ds[:] = [x for x in ds if x != "__pycache__"]
            for f in fs: yield os.path.join(d, f), os.path.relpath(os.path.join(d, f), os.path.join(clone, top))
    for src, rel in walk("farm"):
        if rel.startswith("dlwrap" + os.sep): yield src, rel, None
        else: yield src, os.path.join("bin", rel), None
    p = os.path.join(clone, "dashboard", "index.html")
    if os.path.exists(p): yield p, os.path.join("ui", "index.html"), None
    p = os.path.join(clone, "dashboard", "icon.svg")
    if os.path.exists(p): yield p, os.path.join("ui", "icon.svg"), None
    for src, rel in walk(os.path.join("integrations", "houdini")): yield src, os.path.join("houdini", rel), None
    for src, rel in walk("tests"):
        if rel.endswith(".py"): yield src, os.path.join("tests", rel), _tests_to_install_layout
    for src, rel in walk("docs"):
        if rel.endswith(".md"): yield src, ("QUICKSTART.md" if rel == "quickstart.md" else os.path.join("docs", rel)), None
    for f in ("VERSION", "CHANGELOG.md"):
        if os.path.exists(os.path.join(clone, f)): yield os.path.join(clone, f), f, None


def plan(clone):
    """[(dest_abs, new_bytes, 'new'|'changed')] for every file that would change."""
    out = []
    for src, rel, tf in mapping(clone):
        new = open(src, "rb").read()
        if tf: new = tf(new)
        dest = os.path.join(P.FARM_DIR, rel)
        try: old = open(dest, "rb").read()
        except FileNotFoundError: out.append((dest, new, "new")); continue
        if old != new: out.append((dest, new, "changed"))
    return out


def _compile_check(items):
    for dest, new, _ in items:
        if dest.endswith(".py") or new.startswith(b"#!/usr/bin/python3") or new.startswith(b"#!/usr/bin/env python3"):
            try: compile(new, dest, "exec")
            except SyntaxError as e: raise UpdateError(f"new version has a syntax error in {os.path.basename(dest)} line {e.lineno}; nothing was changed")


# ------------------------------------------------------------------ talking to the running dashboard
def ui_state():
    for port in (8765, 18765):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=3) as r:
                return json.load(r)
        except Exception:
            continue
    return None


def busy_jobs():
    s = ui_state()
    if not s: return None
    return [j.get("name", "?") for j in s.get("jobs", []) if j.get("status") in ("Rendering",)] or []


def restart_ui():
    """Restart the dashboard backend (on the database machine) so it runs the new code. Only if it was running."""
    if P.service_backend() != "systemd-user":
        return "not restarted (this OS has no supported service manager yet)"
    if ui_state() is None:
        return "dashboard was not running; nothing to restart"
    db = (open(os.path.join(P.FARM_DIR, "dbhost")).read().strip() if os.path.exists(os.path.join(P.FARM_DIR, "dbhost")) else P.hostname())
    svc = os.path.join(P.FARM_DIR, "bin", "farm-svc")
    cmd = ["bash", svc, "restart", "ui"] if db == P.hostname() else ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", db, f"bash {svc} restart ui"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    return "dashboard restarted" if r.returncode == 0 else f"could not restart the dashboard ({(r.stderr or r.stdout).strip()[-120:]}); restart it with: farm-svc restart ui"


# ------------------------------------------------------------------ check
def check(save=True):
    conf = config(); me = installed()
    try:
        clone, remote = _fetch(conf)
    except UpdateError as e:
        res = {"status": "error", "error": str(e), "checked": time.time()}
        if save: _save(CHECKED, res)
        return res
    cur = me.get("commit")
    res = {"checked": time.time(), "remote": remote, "installed": cur, "branch": conf["branch"], "version": me.get("version")}
    if not cur:
        res.update(status="unmanaged", note="this install has not been linked to a commit yet; run: orgrid update --adopt")
    elif cur == remote:
        res.update(status="uptodate")
    elif subprocess.run(["git", "cat-file", "-e", f"{cur}^{{commit}}"], cwd=clone, capture_output=True).returncode:      # not in the downloaded history
        res.update(status="diverged", note="your installed version is not on GitHub yet (push it first) or comes from a different branch")
    elif subprocess.run(["git", "merge-base", "--is-ancestor", cur, remote], cwd=clone, env=GIT_ENV).returncode == 0:
        n = int(git("rev-list", "--count", f"{cur}..{remote}", cwd=clone))
        log = git("log", "--format=%h %s", "-n", "15", f"{cur}..{remote}", cwd=clone).splitlines()
        ver = git("show", f"{remote}:VERSION", cwd=clone, check=False)
        res.update(status="behind", commits=n, whats_new=log, remote_version=ver or None)
    elif subprocess.run(["git", "merge-base", "--is-ancestor", remote, cur], cwd=clone, env=GIT_ENV).returncode == 0:
        res.update(status="ahead", note="your installed version is newer than GitHub")
    else:
        res.update(status="diverged", note="your installed version and GitHub have both changed; merge them in the repository first")
    if save: _save(CHECKED, res)
    return res


def check_due(hours=None):
    c = _json(CHECKED, {}) or {}
    return time.time() - c.get("checked", 0) > 3600 * (hours or config()["check_hours"])


# ------------------------------------------------------------------ backup / rollback
def backup(label):
    os.makedirs(P.BACKUP_DIR, exist_ok=True)
    now = time.time()      # milliseconds in the name so two backups in one second still sort in the order they were made
    path = os.path.join(P.BACKUP_DIR, f"{time.strftime('%Y%m%d-%H%M%S', time.localtime(now))}{int(now * 1000) % 1000:03d}_{label}.tar.gz")
    skip = lambda ti: None if "__pycache__" in ti.name else ti
    with tarfile.open(path, "w:gz") as t:
        for d in P.CODE_DIRS:
            if os.path.isdir(os.path.join(P.FARM_DIR, d)): t.add(os.path.join(P.FARM_DIR, d), arcname=d, filter=skip)
        for f in ("VERSION", "QUICKSTART.md", "CHANGELOG.md", "installed.json"):
            if os.path.exists(os.path.join(P.FARM_DIR, f)): t.add(os.path.join(P.FARM_DIR, f), arcname=f)
    old = sorted(x for x in os.listdir(P.BACKUP_DIR) if x.endswith(".tar.gz"))[:-config()["keep_backups"]]
    for x in old: os.remove(os.path.join(P.BACKUP_DIR, x))
    return path


def backups():
    return sorted((os.path.join(P.BACKUP_DIR, x) for x in os.listdir(P.BACKUP_DIR) if x.endswith(".tar.gz")), reverse=True) if os.path.isdir(P.BACKUP_DIR) else []


def _restore(path):
    with tarfile.open(path) as t:
        for m in t.getmembers():                                   # never write outside ~/.farm
            if m.name.startswith(("/", "..")) or ".." in m.name.split("/"): raise UpdateError("backup archive contains unsafe paths")
        t.extractall(P.FARM_DIR, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))


def rollback(restart=True):
    b = backups()
    if not b: raise UpdateError("no backup found; nothing to roll back to")
    say(f"restoring {os.path.basename(b[0])}")
    _restore(b[0])
    say(restart_ui() if restart else "")
    return b[0]


# ------------------------------------------------------------------ apply
class _Lock:
    def __enter__(self):
        os.makedirs(os.path.dirname(LOCK), exist_ok=True)
        try:
            if time.time() - os.path.getmtime(LOCK) > 1800: os.remove(LOCK)      # stale
        except OSError: pass
        try: self.fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError: raise UpdateError("another update is already running")
        return self

    def __exit__(self, *a):
        os.close(self.fd)
        try: os.remove(LOCK)
        except OSError: pass


def apply(force=False, dry_run=False, run_tests=True, restart=True):
    conf = config()
    with _Lock():
        try:
            status("running", "checking GitHub")
            say(f"checking {conf['repo']} ({conf['branch']})")
            res = check()
            if res["status"] == "error": raise UpdateError(res["error"])
            st = res["status"]
            if st == "uptodate" and not force: status("done", "already up to date"); say("already up to date"); return res
            if st == "ahead" and not force: status("done", "installed version is newer than GitHub"); say("your installed version is newer than GitHub; nothing to do"); return res
            if st in ("diverged", "unmanaged") and not force:
                raise UpdateError(res.get("note", st) + " (use --force to install GitHub's version anyway)")
            clone, remote = _cache(conf), res["remote"]
            git("checkout", "--quiet", "--detach", remote, cwd=clone)
            git("clean", "-fdxq", cwd=clone)
            items = plan(clone)
            say(f"{len(items)} file(s) differ from the installed copy ({sum(1 for i in items if i[2]=='new')} new)")
            if dry_run:
                for dest, _, kind in items: say(f"  {kind:8} {os.path.relpath(dest, P.FARM_DIR)}")
                status("done", f"dry run: {len(items)} files would change"); return {**res, "would_change": len(items)}
            _compile_check(items)
            if run_tests:
                status("running", "testing the new version"); say("running the new version's unit tests ...")
                t = subprocess.run([sys.executable, "-W", "ignore", "-m", "unittest", "discover", "-s", "tests"], cwd=clone, capture_output=True, text=True, timeout=600)
                if t.returncode: raise UpdateError("the new version's tests failed, so it was NOT installed:\n" + "\n".join((t.stderr or t.stdout).strip().splitlines()[-8:]))
                say("  tests passed")
            busy = busy_jobs()
            if busy and not force: raise UpdateError(f"jobs are rendering ({', '.join(busy[:3])}); wait for them to finish or use --force")
            status("running", "backing up the current version")
            bk = backup((res.get("installed") or "none")[:8]); say(f"backup: {bk}")
            status("running", "installing")
            try:
                for dest, new, _ in items:
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    mode = os.stat(dest).st_mode & 0o777 if os.path.exists(dest) else (0o755 if new.startswith(b"#!") else 0o644)
                    if new.startswith(b"#!"): mode |= 0o755
                    tmp = dest + ".orgrid-new"
                    with open(tmp, "wb") as f: f.write(new)
                    os.chmod(tmp, mode); os.replace(tmp, dest)
                adopt(remote, conf["branch"])
            except Exception as e:
                say(f"install failed ({e}); restoring the backup"); _restore(bk)
                raise UpdateError(f"install failed and was rolled back: {e}")
            msg = restart_ui() if restart else "dashboard restart skipped"
            say(msg); status("done", f"updated to {remote[:8]}", restart=msg, changed=len(items))
            say(f"updated to {remote[:8]} ({len(items)} files). Undo with: orgrid rollback")
            return {**res, "applied": len(items), "backup": bk}
        except UpdateError as e:
            status("error", str(e)); raise
