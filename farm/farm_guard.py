"""One broken machine must never stop a render.

On 2026-12-20 a lab PC lost its desktop session while its worker kept running. Karma (which needs an X display) crashed on it in 3 seconds,
the machine immediately took the next task, failed again, and so on: 100 errors in minutes, and Deadline failed the WHOLE job although 23 other
machines were rendering fine. This module has two parts:

  display_ok()    run by a task before it starts Houdini: is the DISPLAY it was told to use really reachable? (clear message instead of a crash)
  Guard           run by the dashboard: reads the new error reports of running jobs, and takes a machine OFF a job after it has failed `limit` tasks
                  within `window` seconds, naming it and the reason. The other machines carry on; the job is never failed because of one machine.
"""
import os, re, bz2, time, socket

REPORT_DATE = re.compile(r"Date: (\d\d)/(\d\d)/(\d{4}) (\d\d):(\d\d):(\d\d)")


def display_ok(env=None, sockdir="/tmp/.X11-unix"):
    """True if no display is needed or the one in $DISPLAY accepts connections. Karma and Houdini's Qt need it; a dead X socket makes them abort."""
    env = env if env is not None else os.environ
    d = env.get("DISPLAY")
    if not d: return True
    m = re.match(r"^(?:unix)?:(\d+)(?:\.\d+)?$", d)
    if not m: return True                                   # a remote DISPLAY (host:N) cannot be tested cheaply; leave it to Houdini
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); s.settimeout(3)
    try: s.connect(f"{sockdir}/X{m.group(1)}"); return True
    except OSError: return False
    finally: s.close()


def parse_report(text):
    """(worker, unix time, short reason) from one Deadline error-report text; any part may be None."""
    w = re.search(r"Worker Name: (\S+)", text); d = REPORT_DATE.search(text)
    ts = time.mktime((int(d.group(3)), int(d.group(1)), int(d.group(2)), int(d.group(4)), int(d.group(5)), int(d.group(6)), 0, 0, -1)) if d else None
    why = re.search(r"Error: (.{0,140})", text)
    return (w.group(1) if w else None), ts, (why.group(1).strip() if why else None)


class Guard:
    def __init__(self, dl, window=600, limit=4, clock=time.time, reader=None):
        self.dl, self.window, self.limit, self.clock = dl, window, limit, clock
        self.reader = reader or (lambda p: bz2.open(p, "rt", errors="replace").read())
        self.seen, self.errs, self.excluded = {}, {}, {}            # per job: reports already read / (job, worker) -> [times] / machines already taken off

    def scan(self, jid):
        """Read the job's NEW error reports; exclude machines that keep failing. Returns [(job, machine, errors, reason)] for every machine excluded now."""
        out = self.dl("-GetJobErrorReportFilenames", jid)
        paths = [l.strip() for l in out.splitlines() if l.strip().endswith(".bz2")]
        seen = self.seen.setdefault(jid, set()); now = self.clock(); reasons = {}
        for p in paths:
            if p in seen: continue
            seen.add(p)
            try: w, ts, why = parse_report(self.reader(p))
            except OSError: continue
            if w and ts and now - ts < self.window:
                self.errs.setdefault((jid, w), []).append(ts)
                if why and why != "Process returned non-zero exit code '1'": reasons[w] = why
                reasons.setdefault(w, why)
        hit = []
        for (j, w), ts in self.errs.items():
            if j != jid or w in self.excluded.get(jid, set()): continue
            ts[:] = [t for t in ts if now - t < self.window]
            if len(ts) >= self.limit and self.exclude(jid, w): hit.append((jid, w, len(ts), reasons.get(w) or "tasks keep failing on this machine"))
        return hit

    def exclude(self, jid, worker):
        """Remove `worker` from the machines allowed to take this job (only when the job uses an allow-list; never empties it)."""
        info = {}
        for line in self.dl("-GetJob", jid).splitlines():
            if "=" in line: k, v = line.split("=", 1); info.setdefault(k.strip(), v.strip())
        if info.get("JobWhitelistFlag", info.get("WhitelistFlag", "True")) != "True": return False
        listed = [x for x in (info.get("JobListedSlaves") or info.get("ListedSlaves") or "").split(",") if x]
        rest = [x for x in listed if x != worker]
        if not listed or worker not in listed or not rest: return False
        self.dl("-SetJobMachineLimitListedSlaves", jid, ",".join(rest))
        self.excluded.setdefault(jid, set()).add(worker); return True


_DISPLAY_CMD = (r'P=$(pgrep -u $USER -f "deadlineworker.exe" | head -1); D=$(tr "\0" "\n" < /proc/$P/environ 2>/dev/null | grep -m1 ^DISPLAY= | cut -d= -f2); '
                r'python3 -c "import sys; sys.path.insert(0,sys.argv[1]); import farm_guard; print(farm_guard.display_ok({\"DISPLAY\": sys.argv[2]} if sys.argv[2] else {}))" "$HOME/.farm/bin" "$D" 2>&1 | tail -1')
_cache = {}


def dead_display_machines(hosts, run=None, ttl=60, clock=time.time):
    """Machines whose worker's DISPLAY is not reachable (its desktop session ended), so Karma cannot start there. One quick ssh each, run in
    parallel and remembered for `ttl` seconds. A machine that cannot be asked is NOT treated as dead."""
    import subprocess
    from concurrent.futures import ThreadPoolExecutor
    def ask(h):
        c = _cache.get(h)
        if c and clock() - c[0] < ttl: return h, c[1]
        try:
            r = (run or (lambda host: subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", host, _DISPLAY_CMD], capture_output=True, text=True, timeout=25).stdout))(h)
            v = r.strip().endswith("False")
        except Exception:
            v = False
        _cache[h] = (clock(), v); return h, v
    with ThreadPoolExecutor(8) as ex: return sorted(h for h, v in ex.map(ask, hosts) if v)
