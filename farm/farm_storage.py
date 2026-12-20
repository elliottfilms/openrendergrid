"""Where a project can live, whether each place really works, and which one to use.

Nothing here assumes that a path is usable because it exists: every location is probed (list, write, fsync, read back, hash),
from this machine and, over ssh, from each worker that would have to read it.

Kinds: home | transfer-local | transfer-nfs | external | network-share (disabled until IT approves) | worker-cache
Only locations with a managed folder  <base>/.orgrid/<user>/  are ever written by the farm, and only inside that folder.
"""
import os, re, sys, json, time, shutil, hashlib, socket, subprocess

MANAGED = ".orgrid"
MARKER = ".orgrid-managed"
NFS_ROOT = "/net"                 # the university's autofs map: /net/<host>/transfer is host's /transfer on every machine, host included
LOCAL_TRANSFER = "/transfer"
DEFAULT_CONF = {"output_host": "master", "home_max_fraction": 0.25, "margin": 0.10, "probe_mib": 16, "output_headroom_fraction": 0.05, "min_free_gib": 2}


def user():
    return os.environ.get("USER") or os.path.basename(os.path.expanduser("~").rstrip("/"))


def conf():
    c = dict(DEFAULT_CONF)
    try: c.update(json.load(open(os.path.expanduser("~/.farm/storage.json"))))
    except (OSError, ValueError): pass
    return c


def managed_root(base):
    return os.path.join(base, MANAGED, user())


def _run(cmd, timeout):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "timed out"
    except OSError as e:
        return 127, "", str(e)


# ------------------------------------------------------------------ allowed places (replaces the old "must be inside home")
def allowed_location(path, mode="read", home=None, bases=()):
    """True only if the canonical path (symlinks resolved, '..' collapsed) is inside an approved place.
    mode 'read'    : home, own removable drives, /transfer and /net/*/transfer (browse + pick a project)
    mode 'managed' : ONLY the farm's own folder <base>/.orgrid/<user>/ under home, /transfer or /net/*/transfer
                     (the only place the farm ever writes or deletes)
    Never true for another user's home, system folders, or anything a link points to outside those places.
    `bases` adds extra base folders (used by tests and by an admin-approved shared area)."""
    if not isinstance(path, str) or not path.startswith("/") or "\0" in path:
        return False
    rp = os.path.realpath(path)
    home = os.path.realpath(home or os.path.expanduser("~"))
    if mode == "managed":
        m = re.fullmatch(r"(.*?)/" + re.escape(MANAGED) + "/" + re.escape(user()) + r"(/.*)?", rp)
        if not m: return False
        base = m.group(1)
        return base == home or _is_transfer_base(base) or any(base == os.path.realpath(b) for b in bases)
    roots = [home, f"/run/media/{user()}", f"/media/{user()}", *[os.path.realpath(b) for b in bases]]
    return any(rp == r or rp.startswith(r + "/") for r in roots) or _is_transfer(rp)


def _is_transfer_base(base):
    return base == LOCAL_TRANSFER or bool(re.fullmatch(r"/net/[\w.-]+/transfer", base))


def _is_transfer(rp):
    return rp == LOCAL_TRANSFER or rp.startswith(LOCAL_TRANSFER + "/") or bool(re.match(r"^/net/[\w.-]+/transfer(/|$)", rp))


# ------------------------------------------------------------------ where rendered frames go
def master_host():
    """The machine running the farm (the shared ~/.farm/dbhost): the one you are using as the control machine."""
    try: return open(os.path.expanduser("~/.farm/dbhost")).read().strip() or socket.gethostname().split(".")[0]
    except OSError: return socket.gethostname().split(".")[0]


def output_base(choice, staging_base, master=None):
    """Which drive receives rendered frames. 'master' (default) = the farm host's transfer drive; 'staging' = next to the project;
    anything else is taken as a machine name. The path is /net/<machine>/transfer, identical on every machine (including that machine)."""
    choice = choice or conf().get("output_host", "master")
    if choice == "staging": return staging_base
    host = (master or master_host()) if choice == "master" else choice
    if not re.fullmatch(r"[\w.-]+", host): raise ValueError(f"bad machine name: {host!r}")
    return f"{NFS_ROOT}/{host}/transfer"


# ------------------------------------------------------------------ discovery
def home_quota(home=None):
    """(used_bytes, limit_bytes) from `quota -w`, or None when it cannot be read (long filesystem names wrap onto their own line)."""
    rc, out, _ = _run(["quota", "-w", "-u"], 15)
    if rc: return None
    body = out.split("grace", 1)[-1]
    m = re.search(r"(\d+)\*?\s+(\d+)\s+(\d+)", body)
    if not m: return None
    used, soft, hard = (int(x) * 1024 for x in m.groups())
    return used, (hard or soft) or None


def external_mounts():
    out = []
    for r in (f"/run/media/{user()}", f"/media/{user()}"):
        try:
            for e in os.scandir(r):
                if e.is_dir() and os.path.ismount(e.path):
                    out.append({"id": "ext:" + e.name, "kind": "external", "root": e.path, "host": socket.gethostname().split(".")[0], "source_only": True})
        except OSError:
            pass
    return out


def farm_hosts():
    """Machines worth considering: the farm's own list (never a network scan)."""
    names = set()
    try: names |= set(os.listdir(os.path.expanduser("~/.farm/hosts")))
    except OSError: pass
    return sorted(names)


def host_resolves(h):
    try:
        socket.gethostbyname(h); return True
    except OSError:
        return False


def discover(hosts=None, include_hosts=True):
    me = socket.gethostname().split(".")[0]
    locs = [{"id": "home", "kind": "home", "root": os.path.expanduser("~"), "host": "(shared home)"}]
    if os.path.ismount(LOCAL_TRANSFER):
        locs.append({"id": "transfer:" + me, "kind": "transfer-local", "root": LOCAL_TRANSFER, "host": me, "nfs_path": f"{NFS_ROOT}/{me}/transfer"})
    if include_hosts:
        for h in (hosts if hosts is not None else farm_hosts()):
            if h != me and host_resolves(h):
                locs.append({"id": "transfer:" + h, "kind": "transfer-nfs", "root": f"{NFS_ROOT}/{h}/transfer", "host": h})
    locs += external_mounts()
    return locs


def base_for_staging(loc):
    """The folder the same data is reachable at from EVERY machine (so no path ever has to be rewritten)."""
    return loc.get("nfs_path") or loc["root"]


# ------------------------------------------------------------------ probes
def probe(base, mib=None, create=True):
    """Write, fsync, read back and hash a test file inside <base>/.orgrid/<user>/; report speed and free space. Always cleans up."""
    mib = mib or conf()["probe_mib"]
    res = {"base": base, "ts": time.time(), "ok": False}
    try:
        t0 = time.time()
        if not os.path.isdir(base): raise OSError("folder not found or not mounted")
        root = managed_root(base)
        if create:
            os.makedirs(root, exist_ok=True)
            mk = os.path.join(root, MARKER)
            if not os.path.exists(mk):
                with open(mk, "w") as f: json.dump({"user": user(), "created": time.time(), "by": "orgrid"}, f)
        elif not os.path.isdir(root): raise OSError("no managed folder yet")
        path = os.path.join(root, f".probe-{os.getpid()}-{int(time.time()*1000)}")
        h = hashlib.sha256(); blk = os.urandom(1 << 20)
        w0 = time.time()
        with open(path, "wb") as f:
            for _ in range(mib): f.write(blk); h.update(blk)
            f.flush(); os.fsync(f.fileno())
        wt = max(time.time() - w0, 1e-6)
        try: fd = os.open(path, os.O_RDONLY); os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED); os.close(fd)
        except (OSError, AttributeError): pass
        r0 = time.time(); h2 = hashlib.sha256()
        with open(path, "rb") as f:
            while True:
                b = f.read(1 << 20)
                if not b: break
                h2.update(b)
        rt = max(time.time() - r0, 1e-6)
        os.remove(path)
        if h.digest() != h2.digest(): raise OSError("read-back does not match what was written")
        st = os.statvfs(base)
        res.update(ok=True, write_mibs=round(mib / wt, 1), read_mibs=round(mib / rt, 1), free_bytes=st.f_bavail * st.f_frsize,
                   total_bytes=st.f_blocks * st.f_frsize, seconds=round(time.time() - t0, 2))
    except OSError as e:
        res.update(error=f"{type(e).__name__}: {e}")
    return res


WORKER_PROBE = r"""
import os, sys, json
base = sys.argv[1]; out = {"ok": False}
def worker_pid():
    me = os.getuid()
    for d in os.listdir("/proc"):
        if d.isdigit():
            try:
                if os.stat("/proc/" + d).st_uid == me and b"deadlineworker" in open("/proc/%s/cmdline" % d, "rb").read(): return int(d)
            except OSError: pass
try:
    pid = worker_pid(); pre = "/proc/%d/root" % pid if pid else ""      # the Deadline worker sees the system through its OWN mount namespace
    root = pre + os.path.join(base, ".orgrid", sys.argv[2]); via = "worker's own view" if pid else "login session (no worker running here)"
    if not os.path.isdir(root):
        raise OSError("not visible to the worker on this machine" + (" (it was started before the storage update: restart it with farm-svc restart worker)" if pid and base.startswith("/net/") else ""))
    p = os.path.join(root, ".wprobe-%d" % os.getpid()); d = os.urandom(1 << 20)
    open(p, "wb").write(d); ok = open(p, "rb").read() == d; os.remove(p)
    st = os.statvfs(pre + base)
    out.update(ok=ok, free_bytes=st.f_bavail * st.f_frsize, via=via, error=None if ok else "read-back mismatch")
except Exception as e:
    out["error"] = "%s: %s" % (type(e).__name__, e)
print(json.dumps(out))
"""


def probe_worker(host, base, timeout=40):
    """Can <host> reach <base> and read/write inside our managed folder? Asked over ssh with our own key; never assumed."""
    me = socket.gethostname().split(".")[0]
    if host == me: rc, out, err = _run([sys.executable, "-c", WORKER_PROBE, base, user()], timeout)         # same check, run locally
    else: rc, out, err = _run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", host, "python3", "-c", shell_quote(WORKER_PROBE), base, user()], timeout)
    if rc:
        return {"ok": False, "host": host, "error": (err.strip().splitlines() or ["ssh failed"])[-1][:160]}
    try: return {**json.loads(out.strip().splitlines()[-1]), "host": host}
    except (ValueError, IndexError): return {"ok": False, "host": host, "error": "unreadable answer from worker"}


def shell_quote(s):
    import shlex
    return shlex.quote(s)


# ------------------------------------------------------------------ choosing
def choose(need_bytes, candidates, workers, cfg=None, quota=None):
    """Pick where to stage a project.  candidates: [{id, kind, host, base, probe:{ok,free_bytes,write_mibs,..}, worker_ok:{host:bool}}]
    Returns {chosen, reasons, rejected:[{id, why}], ranking}. Pure function so it can be tested without any hardware."""
    cfg = {**DEFAULT_CONF, **(cfg or {})}
    out_head = need_bytes * cfg["output_headroom_fraction"]
    required = need_bytes * (1 + cfg["margin"]) + out_head
    ok, rejected = [], []
    for c in candidates:
        why = None
        if c.get("kind") in ("external",) or c.get("source_only"): why = "removable drive: a source only, workers cannot read it"
        elif c.get("kind") == "network-share" and not c.get("approved"): why = "shared course storage: needs IT approval before use"
        elif not c.get("probe", {}).get("ok"): why = "failed the access test: " + str(c.get("probe", {}).get("error", "not tested"))
        elif c["probe"].get("free_bytes", 0) < max(required, cfg["min_free_gib"] * 2**30): why = f"not enough free space ({_gib(c['probe'].get('free_bytes', 0))} free, {_gib(required)} needed incl. margin)"
        elif c["kind"] == "home":
            lim = quota[1] - quota[0] if quota else None
            if lim is None: why = "home quota could not be read, so home is not used for project data"
            elif need_bytes > lim * cfg["home_max_fraction"]: why = f"home is kept for small projects (this one is over {int(cfg['home_max_fraction']*100)}% of the {_gib(lim)} quota left)"
        if why: rejected.append({"id": c["id"], "why": why}); continue
        wk = c.get("worker_ok", {})
        reach = [w for w in workers if wk.get(w)]
        ok.append((c, reach))
    if not ok:
        return {"chosen": None, "reasons": ["no location passed every check: " + "; ".join(f"{r['id']}: {r['why']}" for r in rejected)], "rejected": rejected, "ranking": []}
    best_cov = max(len(r) for _, r in ok)
    pool = [(c, r) for c, r in ok if len(r) == best_cov]              # coverage first: a location only some workers can reach is the last resort
    me = socket.gethostname().split(".")[0]
    pool.sort(key=lambda cr: (-(cr[0]["kind"] == "transfer-local" and cr[0].get("host") == me and len(workers) <= 1), -cr[0]["probe"].get("write_mibs", 0), -cr[0]["probe"].get("free_bytes", 0)))
    best, reach = pool[0]
    reasons = [f"{best['id']}: {_gib(need_bytes)} needed (+{int(cfg['margin']*100)}% margin and output room), {_gib(best['probe']['free_bytes'])} free",
               f"reachable from {len(reach)} of {len(workers)} worker(s)" + ("" if len(reach) == len(workers) else " (others are excluded from this job)"),
               f"measured {best['probe'].get('write_mibs', '?')} MiB/s write, {best['probe'].get('read_mibs', '?')} MiB/s read"]
    return {"chosen": best["id"], "reasons": reasons, "rejected": rejected,
            "ranking": [{"id": c["id"], "workers": len(r), "write_mibs": c["probe"].get("write_mibs")} for c, r in pool]}


def _gib(b):
    return f"{b / 2**30:.1f} GiB"


def evaluate(need_bytes, workers, hosts=None, probe_workers=True):
    """Discover, probe everything and recommend: the one-call entry used by the dashboard and CLI."""
    cands, cfg = [], conf()
    for loc in discover(hosts):
        if loc["kind"] in ("external",):
            cands.append({**loc, "base": loc["root"], "probe": {"ok": False, "error": "source only"}}); continue
        base = base_for_staging(loc) if loc["kind"] != "home" else loc["root"]
        c = {**loc, "base": base, "probe": probe(base)}
        if c["probe"]["ok"] and probe_workers:
            c["worker_ok"] = {w: bool(probe_worker(w, base).get("ok")) for w in workers}
        cands.append(c)
    q = home_quota()
    return {"candidates": cands, "plan": choose(need_bytes, cands, workers, cfg, q), "quota": q}
