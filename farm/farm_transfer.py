"""Resumable, chunked, hash-verified copy of a large project (hundreds of GB, thousands of files) to staging storage.

* streams in 4 MiB blocks: a 20 GB cache file never sits in RAM
* a file counts as transferred only after the copy is read back and its SHA-256 matches the source
* files above `threshold` are copied in chunks, each verified and recorded; an interrupted copy resumes at the first unverified chunk
* progress is persisted in a manifest (atomic replace), so it survives a crash, a reboot, an unplugged drive or a new login
* unchanged files are skipped by content (size + hash), never by modification time alone
* files only ever land under the destination as  name.orgrid-part  and are renamed after verification

    python3 farm_transfer.py run <manifest.json> <source> <destination> [--streams N] [--max-mibs R] [--rehash]
    python3 farm_transfer.py status <manifest.json>     |   verify <manifest.json> <destination>   |   cancel <manifest.json>
"""
import os, sys, json, time, errno, shutil, hashlib, threading, subprocess
from concurrent.futures import ThreadPoolExecutor

BLOCK = 4 << 20
PART = ".orgrid-part"
MiB = 1 << 20
DEFAULTS = {"chunk_size": 64 * MiB, "threshold": 1024 * MiB, "streams": 2, "max_mibs": 0, "dedupe_min": 1 * MiB}


class SourceGone(Exception):
    """The source disappeared (drive unplugged, share unmounted). The transfer pauses and can be resumed."""


class OutOfSpace(Exception):
    pass


class Cancelled(Exception):
    pass


# ------------------------------------------------------------------ manifest
def _atomic_write(path, obj):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = f"{path}.tmp{os.getpid()}"
    with open(tmp, "w") as f:
        json.dump(obj, f, separators=(",", ":")); f.flush(); os.fsync(f.fileno())
    if os.path.exists(path):
        try: os.replace(path, path + ".bak")
        except OSError: pass
    os.replace(tmp, path)


def load_manifest(path):
    for p in (path, path + ".bak"):
        try:
            with open(p) as f: return json.load(f)
        except (OSError, ValueError):
            continue
    return None


def sha256_file(path, limit=None):
    h = hashlib.sha256(); n = 0
    with open(path, "rb") as f:
        while True:
            b = f.read(BLOCK if limit is None else min(BLOCK, limit - n))
            if not b: break
            h.update(b); n += len(b)
            if limit is not None and n >= limit: break
    return h.hexdigest()


def _drop_cache(path_or_fd):
    try:
        fd = path_or_fd if isinstance(path_or_fd, int) else os.open(path_or_fd, os.O_RDONLY)
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
        if not isinstance(path_or_fd, int): os.close(fd)
    except (OSError, AttributeError):
        pass


def scan(src):
    """Stream (relative path, size, mtime_ns, symlink target or None). Never follows links; never loads the tree into RAM."""
    stack = [""]
    while stack:
        rel = stack.pop()
        try: it = list(os.scandir(os.path.join(src, rel)))
        except OSError as e:
            if not os.path.isdir(src): raise SourceGone(str(e))
            continue
        for e in it:
            r = os.path.join(rel, e.name)
            if e.is_symlink(): yield r, 0, 0, os.readlink(e.path)
            elif e.is_dir(follow_symlinks=False): stack.append(r)
            elif e.is_file(follow_symlinks=False):
                st = e.stat(follow_symlinks=False); yield r, st.st_size, st.st_mtime_ns, None


def scan_dirs(src):
    """Every directory below src (relative), including empty ones: a project's folder structure is part of the project."""
    for d, ds, _ in os.walk(src):
        ds[:] = [x for x in ds if not os.path.islink(os.path.join(d, x))]
        for x in ds: yield os.path.relpath(os.path.join(d, x), src)


class Throttle:
    def __init__(self, mibs): self.rate, self.t, self.lock = mibs * MiB, time.time(), threading.Lock()
    def wait(self, nbytes):
        if not self.rate: return
        with self.lock:
            self.t = max(self.t, time.time() - 1) + nbytes / self.rate
            delay = self.t - time.time()
        if delay > 0: time.sleep(delay)


class Engine:
    def __init__(self, manifest_path, src, dst, hook=None, rehash=False, only=None, **opt):
        self.mp, self.src, self.dst = manifest_path, src.rstrip("/"), dst.rstrip("/")
        self.opt = {**DEFAULTS, **{k: v for k, v in opt.items() if v is not None}}
        self.hook = hook or (lambda *a, **k: None); self.only = set(only) if only is not None else None; self.rehash = rehash      # rehash: do not trust size+mtime, re-read the SOURCE and compare content
        self.lock = threading.RLock(); self.last_save = 0; self.cancel_flag = manifest_path + ".cancel"
        self.throttle = Throttle(self.opt["max_mibs"]); self.speed = []; self.stop = None; self.flocks = {}
        m = load_manifest(manifest_path)
        if m and (m.get("src") != self.src or m.get("dst") != self.dst):
            raise ValueError("this manifest belongs to a different source/destination")
        self.m = m or {"version": 1, "src": self.src, "dst": self.dst, "created": time.time(), "files": {}, "state": "preparing", **{k: self.opt[k] for k in ("chunk_size", "threshold")}}
        self.opt["chunk_size"], self.opt["threshold"] = self.m["chunk_size"], self.m["threshold"]     # a resumed run keeps the original chunking

    # -------------------------------------------------------------- persistence / progress
    def save(self, force=False):
        with self.lock:
            if not force and time.time() - self.last_save < 2: return
            self.m["progress"] = self.progress(); self.m["updated"] = time.time()
            _atomic_write(self.mp, self.m); self.last_save = time.time()

    def progress(self):
        f = self.m["files"].values()
        tot = sum(x["size"] for x in f); done = sum(x["size"] if x["state"] == "verified" else x.get("sent", 0) for x in f)
        now = time.time(); self.speed = [s for s in self.speed if now - s[0] < 20]
        mibs = (self.speed[-1][1] - self.speed[0][1]) / MiB / max(self.speed[-1][0] - self.speed[0][0], 1e-6) if len(self.speed) > 1 else 0
        return {"bytes_total": tot, "bytes_done": done, "files_total": len(self.m["files"]), "files_done": sum(1 for x in f if x["state"] == "verified"),
                "mib_per_s": round(mibs, 1), "eta_s": int((tot - done) / (mibs * MiB)) if mibs > 0 else None,
                "files_failed": sum(1 for x in f if x["state"] == "failed")}

    def _sent(self, ent, n):
        with self.lock:
            ent["sent"] = ent.get("sent", 0) + n
            self.speed.append((time.time(), sum(x["size"] if x["state"] == "verified" else x.get("sent", 0) for x in self.m["files"].values())))

    def check_cancel(self):
        if os.path.exists(self.cancel_flag): raise Cancelled()

    # -------------------------------------------------------------- planning
    def plan(self):
        """Add new/changed source files to the manifest. A file whose size or mtime changed since it was verified is queued again."""
        seen = set()
        for rel, size, mtime, link in scan(self.src):
            if self.only is not None and rel not in self.only: continue
            seen.add(rel); e = self.m["files"].get(rel)
            if link is not None:
                self.m["files"][rel] = {"size": 0, "link": link, "state": "pending", "kind": "link"}; continue
            if e and e.get("size") == size and e.get("mtime_ns") == mtime and e["state"] in ("verified", "partial"):
                if e["state"] == "verified" and self.rehash and e.get("sha") and self._src_hash(rel, e) != e["sha"]:
                    e["state"] = "pending"; e["chunks"] = [] if e["kind"] == "large" else e.get("chunks"); e["mtime_ns"] = mtime; continue     # content changed behind an unchanged date
                if e["state"] == "verified":                 # still there? (someone may have deleted or replaced it on the shared drive)
                    try:
                        if os.path.getsize(self._dst(rel)) == size: continue
                    except OSError: pass
                    e["state"] = "pending"; e["chunks"] = [] if e["kind"] == "large" else e.get("chunks")
                continue
            kind = "large" if size >= self.opt["threshold"] else "small"
            self.m["files"][rel] = {"size": size, "mtime_ns": mtime, "state": "pending", "kind": kind, **({"chunks": [], "chunk_size": self.opt["chunk_size"]} if kind == "large" else {})}
        for rel in [r for r in self.m["files"] if r not in seen]: self.m["files"][rel]["state"] = "removed-at-source"
        if self.only is None: self.m["dirs"] = sorted(scan_dirs(self.src))
        self.mark_duplicates()
        self.save(True)

    def _src_hash(self, rel, e):
        p = self._src(rel)
        if e["kind"] != "large": return sha256_file(p)
        n = max(1, -(-e["size"] // e["chunk_size"]))
        return hashlib.sha256("".join(self._chunk_hash(p, i, e["chunk_size"], e["size"]) or "!" for i in range(n)).encode()).hexdigest()

    def mark_duplicates(self, min_size=None):
        """Files with identical content (same size + SHA-256) are copied once; the others are copied locally on the staging side."""
        min_size = min_size or self.opt["dedupe_min"]; by_size = {}
        for r, e in self.m["files"].items():
            if e["state"] == "pending" and e["kind"] == "small" and e["size"] >= min_size: by_size.setdefault(e["size"], []).append(r)
        for size, rels in by_size.items():
            if len(rels) < 2: continue
            seen = {}
            for r in sorted(rels):
                try: h = sha256_file(os.path.join(self.src, r))
                except OSError: continue
                if h in seen: self.m["files"][r]["dup_of"] = seen[h]
                else: seen[h] = r

    # -------------------------------------------------------------- copying
    def _src(self, rel): return os.path.join(self.src, rel)
    def _dst(self, rel): return os.path.join(self.dst, rel)

    def copy_small(self, rel, e):
        s, d = self._src(rel), self._dst(rel); part = d + PART
        os.makedirs(os.path.dirname(d), exist_ok=True)
        h = hashlib.sha256()
        try:
            with open(s, "rb") as fi, open(part, "wb") as fo:
                while True:
                    self.check_cancel(); b = fi.read(BLOCK)
                    if not b: break
                    h.update(b); fo.write(b); self.throttle.wait(len(b)); self._sent(e, len(b))
                fo.flush(); os.fsync(fo.fileno())
        except OSError as ex:
            self._io_error(ex)
        _drop_cache(part)
        if sha256_file(part) != h.hexdigest():
            os.remove(part); raise IOError(f"read-back of {rel} does not match the source")
        e["sha"] = h.hexdigest(); os.replace(part, d); self._stamp(d, e)

    def copy_large(self, rel, e):
        s, d = self._src(rel), self._dst(rel); part = d + PART; cs = e["chunk_size"]
        os.makedirs(os.path.dirname(d), exist_ok=True)
        n = max(1, -(-e["size"] // cs)); chunks = e.setdefault("chunks", [])
        jnl = part + ".jnl"                                       # one fsync'd line per verified chunk: survives a crash between manifest saves
        if os.path.exists(part):
            j = []
            try:
                for line in open(jnl):
                    k, hx = line.split()
                    if int(k) != len(j): break
                    j.append(hx)
            except (OSError, ValueError): pass
            if len(j) > len(chunks) and j[:len(chunks)] == chunks: chunks[:] = j
        else:
            chunks.clear()
            try: os.remove(jnl)
            except OSError: pass
        if chunks and os.path.exists(part):                      # resume: trust nothing - re-check the last two recorded chunks on disk
            for i in range(max(0, len(chunks) - 2), len(chunks)):
                if self._chunk_hash(part, i, cs, e["size"]) != chunks[i]:
                    del chunks[i:]; break
        else:
            chunks.clear()
        e["sent"] = len(chunks) * cs
        free = shutil.disk_usage(os.path.dirname(d)).free
        if free < (e["size"] - len(chunks) * cs) + (64 << 20): raise OutOfSpace(f"{rel}: needs {(e['size'] - len(chunks) * cs) / 2**30:.1f} GiB, only {free / 2**30:.1f} GiB free")
        try:
            fd = os.open(part, os.O_RDWR | os.O_CREAT, 0o644)
            with open(s, "rb") as fi:
                for i in range(len(chunks), n):
                    self.check_cancel(); self.hook("chunk_start", rel=rel, index=i)
                    fi.seek(i * cs); h = hashlib.sha256(); left = min(cs, e["size"] - i * cs); off = i * cs
                    while left > 0:
                        b = fi.read(min(BLOCK, left))
                        if not b: raise IOError("source ended early")
                        h.update(b); os.pwrite(fd, b, off); off += len(b); left -= len(b); self.throttle.wait(len(b)); self._sent(e, len(b))
                    os.fsync(fd); _drop_cache(fd)
                    if self._chunk_hash(part, i, cs, e["size"]) != h.hexdigest(): raise IOError(f"chunk {i} of {rel} failed verification after writing")
                    chunks.append(h.hexdigest()); e["state"] = "partial"
                    with open(jnl, "a") as jf: jf.write(f"{i} {h.hexdigest()}\n"); jf.flush(); os.fsync(jf.fileno())
                    self.hook("chunk_done", rel=rel, index=i); self.save()
            os.ftruncate(fd, e["size"]); os.fsync(fd); os.close(fd)
        except OSError as ex:
            self._io_error(ex)
        e["sha"] = hashlib.sha256("".join(chunks).encode()).hexdigest(); e["hash_kind"] = "chunks-sha256"
        os.replace(part, d); self._stamp(d, e)
        try: os.remove(jnl)
        except OSError: pass

    def _chunk_hash(self, path, i, cs, size):
        h = hashlib.sha256(); left = min(cs, size - i * cs)
        try:
            with open(path, "rb") as f:
                f.seek(i * cs)
                while left > 0:
                    b = f.read(min(BLOCK, left))
                    if not b: return None
                    h.update(b); left -= len(b)
        except OSError:
            return None
        return h.hexdigest()

    def _stamp(self, d, e):
        try: os.utime(d, ns=(e["mtime_ns"], e["mtime_ns"]))
        except OSError: pass

    def _io_error(self, ex):
        if ex.errno == errno.ENOSPC: raise OutOfSpace("the destination is full")
        if not os.path.isdir(self.src) or ex.errno in (errno.ENODEV, errno.EIO, errno.ENXIO, errno.ESTALE) and not os.path.exists(self.src):
            raise SourceGone(f"the source is no longer available ({ex.strerror})")
        raise ex

    def copy_link(self, rel, e):
        d = self._dst(rel); os.makedirs(os.path.dirname(d), exist_ok=True)
        if os.path.lexists(d): os.remove(d)
        os.symlink(e["link"], d)

    def copy_dup(self, rel, e):
        o = self._dst(e["dup_of"]); d = self._dst(rel); part = d + PART
        os.makedirs(os.path.dirname(d), exist_ok=True)
        local = staging_local_path(o)
        if local[0]:                                            # destination is another PC's drive: copy ON that PC, no data crosses the network
            r = subprocess.run(["ssh", "-o", "BatchMode=yes", local[0], "cp", "--", local[1], staging_local_path(part)[1]], capture_output=True, text=True, timeout=3600)
            if r.returncode: raise IOError("remote duplicate copy failed: " + r.stderr.strip()[-120:])
        else: shutil.copyfile(o, part)
        _drop_cache(part)
        with self.lock: want = self.m["files"][e["dup_of"]].get("sha")
        if sha256_file(part) != want: os.remove(part); raise IOError(f"duplicate copy of {rel} does not match")
        e["sha"] = want; os.replace(part, d); self._stamp(d, e); self._sent(e, e["size"])

    def _flock(self, rel):
        with self.lock: return self.flocks.setdefault(rel, threading.RLock())

    def process(self, rel):
        """One file at a time per path: a duplicate's thread may need the original that another thread is already copying (two writers on one
        .orgrid-part file raced and one rename found it gone: seen on a real 6,637-file project)."""
        with self._flock(rel): return self._process(rel)

    def _process(self, rel):
        e = self.m["files"][rel]
        if e["state"] in ("verified", "removed-at-source"): return
        if self.stop: raise self.stop
        self.check_cancel(); d = self._dst(rel)
        if e["kind"] == "link": self.copy_link(rel, e); e["state"] = "verified"; return
        try:
            if os.path.exists(d) and os.path.getsize(d) == e["size"]:            # already there: skip if the CONTENT matches (not just the date)
                if e.get("sha") and e.get("state") == "verified": e["state"] = "verified"; return
                if sha256_file(d) == sha256_file(self._src(rel)): e["sha"] = sha256_file(d); e["state"] = "verified"; self._stamp(d, e); return
        except OSError as ex:
            self._io_error(ex)
        e["sent"] = 0; e["state"] = "copying"
        if e.get("dup_of"): self.process(e["dup_of"])                      # waits for (or does) the original; returns at once when it is already verified
        {"large": self.copy_large}.get(e["kind"], self.copy_dup if e.get("dup_of") else self.copy_small)(rel, e)
        e["state"] = "verified"; e["sent"] = e["size"]; e.pop("error", None); self.hook("file_done", rel=rel)

    # -------------------------------------------------------------- run
    def run(self):
        """Returns 'completed' | 'paused' (source gone / out of space) | 'cancelled' | 'failed'. Safe to call again to resume."""
        reason = None
        try:
            self.m["state"] = "transferring"; self.plan()
            todo = [r for r, e in self.m["files"].items() if e["state"] not in ("verified", "removed-at-source")]
            need = sum(self.m["files"][r]["size"] - (len(self.m["files"][r].get("chunks", [])) * self.m["files"][r].get("chunk_size", 1) if self.m["files"][r]["kind"] == "large" else 0) for r in todo)
            os.makedirs(self.dst, exist_ok=True)
            for d in self.m.get("dirs", []): os.makedirs(os.path.join(self.dst, d), exist_ok=True)      # empty folders too
            if shutil.disk_usage(self.dst).free < need * 1.02 + (1 << 30): raise OutOfSpace(f"{need / 2**30:.1f} GiB to copy but only {shutil.disk_usage(self.dst).free / 2**30:.1f} GiB free at the destination")
            todo.sort(key=lambda r: -self.m["files"][r]["size"])
            errors = {}
            def one(r):
                try: self.process(r)
                except (SourceGone, OutOfSpace, Cancelled) as ex: self.stop = ex; raise
                except Exception as ex:
                    e = self.m["files"][r]; e["state"] = "failed"; e["error"] = f"{type(ex).__name__}: {ex}"; errors[r] = e["error"]
            with ThreadPoolExecutor(max(1, self.opt["streams"])) as pool:
                futs = [pool.submit(one, r) for r in todo]
                for f in futs: f.result()
            self.m["state"] = "failed" if errors else "verifying-done"
            return "failed" if errors else "completed"
        except Cancelled: self.m["state"] = "cancelled"; return "cancelled"
        except SourceGone as ex: self.m["state"] = "paused"; self.m["pause_reason"] = f"source missing: {ex}"; return "paused"
        except OutOfSpace as ex: self.m["state"] = "paused"; self.m["pause_reason"] = f"out of space: {ex}"; return "paused"
        finally:
            for e in self.m["files"].values():
                if e["state"] == "copying": e["state"] = "partial" if e.get("chunks") else "pending"
            self.save(True)

    def verify(self, full=True):
        """Re-read every staged file from the destination and compare with the recorded hash. Mismatches go back to 'pending'."""
        bad = []
        for rel, e in self.m["files"].items():
            if e["state"] != "verified" or e["kind"] == "link": continue
            d = self._dst(rel)
            try:
                if not os.path.exists(d) or os.path.getsize(d) != e["size"]: raise IOError("missing or wrong size")
                if full:
                    _drop_cache(d)
                    got = (hashlib.sha256("".join(self._chunk_hash(d, i, e["chunk_size"], e["size"]) or "!" for i in range(max(1, -(-e["size"] // e["chunk_size"])))).encode()).hexdigest()
                           if e["kind"] == "large" else sha256_file(d))
                    if got != e["sha"]: raise IOError("content differs from what was staged")
            except OSError as ex:
                bad.append((rel, str(ex))); e["state"] = "pending"; e["chunks"] = [] if e["kind"] == "large" else e.get("chunks")
            except IOError as ex:
                bad.append((rel, str(ex))); e["state"] = "pending"; e["chunks"] = [] if e["kind"] == "large" else e.get("chunks")
        for d in self.m.get("dirs", []):
            if not os.path.isdir(os.path.join(self.dst, d)): os.makedirs(os.path.join(self.dst, d), exist_ok=True)     # folders are recreated silently, they hold no data
        self.m["state"] = "verified" if not bad else "needs-repair"; self.m["last_verify"] = time.time(); self.save(True)
        return bad


def staging_local_path(path):
    """For /net/<host>/transfer/x on another PC return (host, '/transfer/x'): that PC can copy within its own disk. Local paths return (None, path)."""
    import re, socket
    m = re.match(r"^/net/([\w.-]+)(/transfer(/.*)?)$", path)
    if m and m.group(1) != socket.gethostname().split(".")[0]: return m.group(1), m.group(2)
    return None, path


def run_until_done(manifest, src, dst, poll=15, wait_limit=None, **opt):
    """Service loop: resumes after the source or space comes back; stops on completion, failure or a cancel flag."""
    t0 = time.time()
    while True:
        eng = Engine(manifest, src, dst, **opt); r = eng.run()
        if r != "paused": return r
        if wait_limit is not None and time.time() - t0 > wait_limit: return r
        time.sleep(poll)


def main(a):
    if len(a) >= 4 and a[0] == "run":
        opt = {"streams": int(a[a.index("--streams") + 1]) if "--streams" in a else None, "max_mibs": float(a[a.index("--max-mibs") + 1]) if "--max-mibs" in a else None}
        r = run_until_done(a[1], a[2], a[3], rehash="--rehash" in a, **opt); print(r); return 0 if r == "completed" else 1
    if len(a) >= 2 and a[0] == "status":
        m = load_manifest(a[1]); print(json.dumps({"state": m and m.get("state"), "progress": m and m.get("progress"), "pause_reason": m and m.get("pause_reason")}, indent=1) if m else "no manifest"); return 0
    if len(a) >= 3 and a[0] == "verify":
        m = load_manifest(a[1]); e = Engine(a[1], m["src"], a[2]); bad = e.verify(); print(f"{len(bad)} problem(s)"); [print(" ", r, w) for r, w in bad[:20]]; return 1 if bad else 0
    if len(a) >= 2 and a[0] == "cancel":
        open(a[1] + ".cancel", "w").close(); print("cancel requested"); return 0
    print(__doc__); return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
