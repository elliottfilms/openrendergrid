"""Staged projects: who owns which files, what state they are in, who is using them, and the only safe way to delete them.

Layout (same path on every machine):   <base>/.orgrid/<user>/projects/<project-id>/        the staged data
                                       <base>/.orgrid/<user>/projects/<project-id>.json   project record (state machine, history)
                                       <base>/.orgrid/<user>/leases/<project-id>/         one small file per worker using the project
Small index in home (~/.farm/storage/index.json) lists projects for the dashboard; it is rebuilt from the records if it is lost.

Records are written with atomic replace (home and /transfer are shared drives where SQLite/flock are unsafe). Cleanup never deletes
anything outside <base>/.orgrid/<user>/projects/<id>/ and never anything the user owns elsewhere (SSD originals, home files).
"""
import os, re, sys, json, time, shutil, socket, secrets
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import farm_storage as S
from farm_transfer import _atomic_write

STATES = ["preparing", "inspecting", "awaiting-confirmation", "transferring", "verifying", "staged", "queued", "rendering",
          "completed", "failed", "awaiting-cleanup", "archived", "deleting", "deleted"]
ALLOWED = {
    "preparing": {"inspecting", "failed", "deleting", "deleted"},
    "inspecting": {"awaiting-confirmation", "failed", "deleting", "deleted"},
    "awaiting-confirmation": {"transferring", "inspecting", "deleting", "deleted"},
    "transferring": {"verifying", "failed", "awaiting-confirmation", "deleting"},
    "verifying": {"staged", "transferring", "failed", "deleting"},
    "staged": {"queued", "awaiting-cleanup", "archived", "transferring", "verifying", "deleting"},
    "queued": {"rendering", "staged", "failed", "completed"},
    "rendering": {"completed", "failed", "queued", "staged"},
    "completed": {"queued", "staged", "awaiting-cleanup", "archived", "verifying", "deleting"},
    "failed": {"transferring", "verifying", "queued", "staged", "inspecting", "awaiting-cleanup", "deleting"},
    "awaiting-cleanup": {"staged", "archived", "verifying", "deleting"},
    "archived": {"staged", "verifying", "deleting"},
    "deleting": {"deleted", "failed"},
    "deleted": set(),
}
ACTIVE_JOB_STATES = {"queued", "rendering", "active", "suspended", "pending"}      # 'gone' (job deleted in Deadline) and 'completed'/'failed' do not block
LEASE_TTL = 5 * 60              # the heartbeat is every 60 s: five missed beats = the task is gone


class StoreError(Exception):
    pass


class Store:
    def __init__(self, index_dir=None, bases=(), lease_ttl=LEASE_TTL):
        self.index_dir = index_dir or os.path.expanduser("~/.farm/storage")
        self.bases = list(bases); self.lease_ttl = lease_ttl
        os.makedirs(self.index_dir, exist_ok=True)
        self.index_path = os.path.join(self.index_dir, "index.json")

    # -------------------------------------------------------------- paths
    def mroot(self, base): return S.managed_root(base)
    def proj_dir(self, base, pid): return os.path.join(self.mroot(base), "projects", pid)
    def rec_path(self, base, pid): return os.path.join(self.mroot(base), "projects", pid + ".json")
    def lease_dir(self, base, pid): return os.path.join(self.mroot(base), "leases", pid)

    def _ok_base(self, base):
        if not S.allowed_location(os.path.join(base, S.MANAGED, S.user()), "managed", bases=self.bases):
            raise StoreError(f"{base} is not an approved staging location")

    # -------------------------------------------------------------- index
    def _index(self):
        try: return json.load(open(self.index_path))
        except (OSError, ValueError): return {}

    def _index_put(self, pid, base):
        idx = self._index(); idx[pid] = {"base": base}; _atomic_write(self.index_path, idx)

    def _index_drop(self, pid):
        idx = self._index(); idx.pop(pid, None); _atomic_write(self.index_path, idx)

    def rebuild_index(self, bases):
        """The index is only a convenience: recover it by reading the records next to the data."""
        idx = {}
        for b in bases:
            d = os.path.join(self.mroot(b), "projects")
            try: names = [n[:-5] for n in os.listdir(d) if n.endswith(".json")]
            except OSError: continue
            for pid in names: idx[pid] = {"base": b}
        _atomic_write(self.index_path, idx); return idx

    # -------------------------------------------------------------- records
    def create(self, name, source, base, mode="whole", hip=None, size_bytes=0, files=0, plan=None):
        self._ok_base(base)
        pid = re.sub(r"[^A-Za-z0-9_-]+", "-", name).strip("-")[:40] + "-" + secrets.token_hex(3)
        os.makedirs(self.proj_dir(base, pid), exist_ok=True)
        rec = {"id": pid, "name": name, "base": base, "root": self.proj_dir(base, pid), "source": source, "mode": mode, "hip": hip, "state": "preparing",
               "size_bytes": size_bytes, "files": files, "retain": True, "jobs": {}, "created": time.time(), "updated": time.time(), "plan": plan or {},
               "history": [{"state": "preparing", "ts": time.time(), "note": "created"}], "owner": S.user()}
        _atomic_write(self.rec_path(base, pid), rec); self._index_put(pid, base)
        return rec

    def get(self, pid, base=None):
        base = base or self._index().get(pid, {}).get("base")
        if not base: raise StoreError(f"unknown project {pid}")
        try: return json.load(open(self.rec_path(base, pid)))
        except (OSError, ValueError) as e:
            raise StoreError(f"project {pid} is not readable ({e}); is {base} reachable?")

    def save(self, rec):
        rec["updated"] = time.time(); _atomic_write(self.rec_path(rec["base"], rec["id"]), rec)

    def list(self):
        out = []
        for pid, v in self._index().items():
            try: out.append(self.get(pid, v["base"]))
            except StoreError as e: out.append({"id": pid, "base": v["base"], "state": "unreachable", "name": pid, "error": str(e)})
        return sorted(out, key=lambda r: -r.get("created", 0))

    # -------------------------------------------------------------- state machine (the new state is written BEFORE the work starts)
    def transition(self, pid, new, note="", **fields):
        with self._lock(pid):
            rec = self.get(pid)
            if new not in ALLOWED.get(rec["state"], ()): raise StoreError(f"cannot go from '{rec['state']}' to '{new}'")
            rec["state"] = new; rec.update(fields); rec["history"].append({"state": new, "ts": time.time(), "note": note})
            rec["history"] = rec["history"][-200:]; self.save(rec)
            return rec

    def _lock(self, pid):
        return _Lock(self, pid)

    # -------------------------------------------------------------- jobs and leases (reference tracking)
    def attach_job(self, pid, jid):
        with self._lock(pid):
            rec = self.get(pid); rec["jobs"][jid] = {"state": "queued", "ts": time.time()}; self.save(rec)

    def job_state(self, pid, jid, state):
        with self._lock(pid):
            rec = self.get(pid); rec["jobs"].setdefault(jid, {})["state"] = state.lower(); rec["jobs"][jid]["ts"] = time.time(); self.save(rec)

    def lease(self, base, pid, worker, job):
        """A worker announces it is reading this project. Refreshed while the task runs; ignored once older than the TTL."""
        d = self.lease_dir(base, pid); os.makedirs(d, exist_ok=True)
        path = os.path.join(d, f"{job}.{worker}.json"); tmp = f"{path}.tmp{os.getpid()}"
        with open(tmp, "w") as f: json.dump({"worker": worker, "job": job, "ts": time.time()}, f)
        os.replace(tmp, path)                                    # atomic; deliberately NO .bak copy (a leftover copy would look like a live lease)

    def release(self, base, pid, worker, job):
        try: os.remove(os.path.join(self.lease_dir(base, pid), f"{job}.{worker}.json"))
        except OSError: pass

    def active_leases(self, base, pid):
        out, d = [], self.lease_dir(base, pid)
        try: names = os.listdir(d)
        except OSError: return out
        for n in names:
            if not n.endswith(".json"): continue
            try:
                l = json.load(open(os.path.join(d, n)))
                if time.time() - l["ts"] < self.lease_ttl: out.append(l)
            except (OSError, ValueError): continue
        return out

    def blockers(self, rec):
        """Everything that forbids deleting this project right now."""
        b = []
        if rec["state"] in ("queued", "rendering"): b.append(f"a render is {rec['state']}")
        for jid, j in rec.get("jobs", {}).items():
            if j.get("state") in ACTIVE_JOB_STATES: b.append(f"job {jid[:8]} is {j.get('state')}")
        for l in self.active_leases(rec["base"], rec["id"]): b.append(f"{l['worker']} is using it (job {l['job'][:8]})")
        if rec["state"] == "deleting": b.append("a deletion is already running")
        return b

    # -------------------------------------------------------------- cleanup (the only code in the farm that deletes project data)
    def delete_plan(self, pid, override_retain=False):
        rec = self.get(pid); d = rec["root"]; why = self.blockers(rec)
        if rec.get("retain") and not override_retain: why.append("marked 'retain for future renders' (untick it first or confirm explicitly)")
        refuse = self._path_problem(rec)
        if refuse: why.append(refuse)
        files, size = 0, 0
        if not refuse and os.path.isdir(d):
            for dd, _, fs in os.walk(d):
                for f in fs:
                    files += 1
                    try: size += os.path.getsize(os.path.join(dd, f))
                    except OSError: pass
        return {"project": pid, "path": d, "files": files, "bytes": size, "blockers": why, "can_delete": not why, "keeps": [rec["source"].get("path")] if rec.get("source") else []}

    def _path_problem(self, rec):
        d, base = rec["root"], rec["base"]; expect = self.proj_dir(base, rec["id"])
        if os.path.normpath(d) != os.path.normpath(expect): return "record does not point at its managed folder; refusing"
        if os.path.islink(d): return "the project folder is a symbolic link; refusing"
        if not S.allowed_location(d, "managed", bases=self.bases): return "path is outside the farm's managed storage; refusing"
        if not os.path.exists(os.path.join(self.mroot(base), S.MARKER)): return "managed-storage marker missing; refusing"
        if os.path.realpath(d) != os.path.realpath(expect): return "path resolves somewhere else; refusing"
        src = (rec.get("source") or {}).get("path")
        if src and (os.path.realpath(src) == os.path.realpath(d) or os.path.realpath(src).startswith(os.path.realpath(d) + "/")): return "the source files are inside this folder; refusing"
        return None

    def delete(self, pid, confirm=False, override_retain=False, progress=None):
        plan = self.delete_plan(pid, override_retain)
        if not confirm: return {**plan, "deleted": False}
        if not plan["can_delete"]: raise StoreError("not deleted: " + "; ".join(plan["blockers"]))
        rec = self.get(pid); d = rec["root"]
        self.transition(pid, "deleting", "user confirmed deletion", retain=False)
        try:
            if os.path.isdir(d): shutil.rmtree(d)                          # rmtree never follows links
            shutil.rmtree(self.lease_dir(rec["base"], pid), ignore_errors=True)
        except OSError as e:
            self.transition(pid, "failed", f"deletion stopped: {e}"); raise StoreError(f"deletion stopped: {e}")
        self.transition(pid, "deleted", f"removed {plan['files']} files, {plan['bytes']} bytes")
        return {**plan, "deleted": True}

    def usage(self):
        """Per-project and total space used by the farm's managed data (from the records; no slow disk walk)."""
        rows = [{"id": r["id"], "name": r.get("name"), "state": r["state"], "bytes": r.get("size_bytes", 0), "retain": r.get("retain"), "base": r.get("base")} for r in self.list() if r["state"] not in ("deleted", "unreachable")]
        return {"projects": rows, "total_bytes": sum(r["bytes"] for r in rows)}


def hold_lease(scene, interval=60):
    """Called by a task that is about to read a staged project: announces 'this worker is using it' and keeps refreshing until the task ends.
    Does nothing (returns None) when the scene is not inside the farm's managed storage."""
    import atexit, threading
    m = re.match(r"^(.*?)/" + re.escape(S.MANAGED) + "/" + re.escape(S.user()) + r"/projects/([^/]+)/", os.path.realpath(scene) + "/")
    if not m: return None
    base, pid = m.group(1), m.group(2); worker = socket.gethostname().split(".")[0]
    job = os.environ.get("DEADLINE_JOB_ID") or os.environ.get("ORGRID_JOB") or "task-%d" % os.getpid()
    st = Store(); stop = threading.Event()
    st.lease(base, pid, worker, job)
    def beat():
        while not stop.wait(interval):
            try: st.lease(base, pid, worker, job)
            except OSError: pass
    th = threading.Thread(target=beat, daemon=True); th.start()
    def done():
        stop.set(); th.join(5)                      # wait for a heartbeat that may be mid-write, or it would re-create the lease after we removed it
        st.release(base, pid, worker, job)
    atexit.register(done)
    return done


class _Lock:
    """Per-project lock: an EMPTY directory (mkdir is atomic everywhere, including NFS). Release frees the NAME immediately by renaming it away,
    because on the NTFS transfer drives a removed directory can linger for a moment and would otherwise block the next writer."""
    def __init__(self, store_, pid): self.s, self.pid = store_, pid

    def __enter__(self):
        base = self.s._index().get(self.pid, {}).get("base")
        if not base: raise StoreError(f"unknown project {self.pid}")
        self.p = self.s.rec_path(base, self.pid) + ".lock"
        for _ in range(200):
            try:
                os.mkdir(self.p); return self
            except FileExistsError:
                try:
                    if time.time() - os.path.getmtime(self.p) > 600: self._free()                       # stale (a crashed writer)
                except OSError: pass
                time.sleep(0.05)
        raise StoreError("project is being changed by another process; try again")

    def _free(self):
        gone = f"{self.p}.gone-{os.getpid()}-{secrets.token_hex(3)}"
        try: os.rename(self.p, gone)                                                                      # atomic: frees the name at once
        except OSError: return
        try: os.rmdir(gone)
        except OSError: pass                                                                              # a leftover '*.gone-*' folder is harmless

    def __exit__(self, *a): self._free()
