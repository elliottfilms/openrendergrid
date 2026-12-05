"""Dependency graph (DAG) of farm tasks - the base for staged pipelines such as FLIP sim -> mesh -> cleanup -> combine.

A task declares what it needs (inputs, software, cpu/ram/gpu) and what it produces (outputs). The graph is only ever
advanced in dependency order; a task whose upstream failed is 'blocked', never run. Completed work is reused:
if every output of a task already exists and the task's fingerprint (command + input file sizes/mtimes) is unchanged,
it is marked 'reused' and not repeated. State is saved atomically so a restart can resume.

IMPORTANT (honest scope): this schedules *whole stages*. It does not split one FLIP solve across machines - a solve is
sequential in time (frame N needs frame N-1) so the stage is one task, with per-frame checkpoint caches for restart.
Stages that ARE independent per frame (meshing, whitewater meshing, cleanup, render) are chunked into parallel tasks.
"""
import json, os, hashlib, time, re

STATES = ("pending", "ready", "submitted", "running", "done", "reused", "failed", "blocked")
OK = ("done", "reused")


class DagError(Exception): pass


class Task:
    def __init__(self, d):
        self.id = d["id"]
        if not re.fullmatch(r"[\w.-]+", self.id): raise DagError(f"bad task id {self.id!r}")
        self.name = d.get("name", self.id)
        self.command = d["command"]
        self.deps = list(d.get("deps", []))
        self.inputs = list(d.get("inputs", []))        # files that must exist before running
        self.outputs = list(d.get("outputs", []))      # files that must exist (and be non-empty) afterwards
        self.frames = d.get("frames", "")              # e.g. "1-240" -> chunked by the submitter
        self.chunk = int(d.get("chunk", 1))
        self.software = d.get("software", "")          # e.g. "hfs22.0.466"
        self.cpu, self.ram_gb, self.gpu, self.vram_gb = int(d.get("cpu", 1)), float(d.get("ram_gb", 0)), int(d.get("gpu", 0)), float(d.get("vram_gb", 0))
        self.retries = int(d.get("retries", 2))
        self.state, self.attempts, self.error, self.job_id = d.get("state", "pending"), int(d.get("attempts", 0)), d.get("error", ""), d.get("job_id", "")
        self.fingerprint = d.get("fingerprint", "")

    def to_dict(self):
        return {k: getattr(self, k) for k in ("id", "name", "command", "deps", "inputs", "outputs", "frames", "chunk", "software", "cpu", "ram_gb",
                                              "gpu", "vram_gb", "retries", "state", "attempts", "error", "job_id", "fingerprint")}


class Dag:
    def __init__(self, tasks, path=None):
        self.tasks = {}
        for t in tasks:
            t = t if isinstance(t, Task) else Task(t)
            if t.id in self.tasks: raise DagError(f"duplicate task id {t.id}")
            self.tasks[t.id] = t
        self.path = path
        self.validate()

    # ---- structure
    def validate(self):
        for t in self.tasks.values():
            for d in t.deps:
                if d not in self.tasks: raise DagError(f"{t.id} depends on unknown task {d}")
                if d == t.id: raise DagError(f"{t.id} depends on itself")
        self.order()          # raises on cycles

    def order(self):
        """Topological order (Kahn). Raises DagError if there is a cycle."""
        indeg = {i: len(t.deps) for i, t in self.tasks.items()}
        out, ready = [], sorted(i for i, n in indeg.items() if n == 0)
        while ready:
            i = ready.pop(0); out.append(i)
            for j in sorted(self.tasks):
                if i in self.tasks[j].deps:
                    indeg[j] -= 1
                    if indeg[j] == 0: ready.append(j)
        if len(out) != len(self.tasks): raise DagError("dependency cycle: " + ", ".join(sorted(set(self.tasks) - set(out))))
        return out

    def levels(self):
        lv = {}
        for i in self.order(): lv[i] = 1 + max([lv[d] for d in self.tasks[i].deps], default=-1)
        return lv

    # ---- scheduling
    def ready(self):
        """Tasks that may start now: pending, every dependency finished OK, every required input file present."""
        r = []
        for i in self.order():
            t = self.tasks[i]
            if t.state != "pending": continue
            if all(self.tasks[d].state in OK for d in t.deps) and all(os.path.exists(f) for f in t.inputs): r.append(t)
        return r

    def fingerprint(self, t):
        h = hashlib.sha256(t.command.encode())
        for f in sorted(t.inputs):
            try: s = os.stat(f); h.update(f"{f}:{s.st_size}:{int(s.st_mtime)}".encode())
            except OSError: h.update(f"{f}:missing".encode())
        return h.hexdigest()[:16]

    def outputs_ok(self, t):
        return bool(t.outputs) and all(os.path.isfile(f) and os.path.getsize(f) > 0 for f in t.outputs)

    def reuse_completed(self):
        """Mark tasks as reused when their outputs exist and nothing they depend on changed since they last ran."""
        n = 0
        for i in self.order():
            t = self.tasks[i]
            if t.state in ("pending", "ready") and t.fingerprint and t.fingerprint == self.fingerprint(t) and self.outputs_ok(t) \
                    and all(self.tasks[d].state in OK for d in t.deps):
                t.state = "reused"; n += 1
        return n

    def mark(self, tid, state, error=""):
        t = self.tasks[tid]
        if state not in STATES: raise DagError(state)
        if state == "done":
            if t.outputs and not self.outputs_ok(t):          # output validation: a task is not done until its files exist
                missing = [f for f in t.outputs if not (os.path.isfile(f) and os.path.getsize(f) > 0)]
                return self.mark(tid, "failed", "outputs missing or empty: " + ", ".join(missing[:3]))
            t.fingerprint = self.fingerprint(t)
        if state == "failed":
            t.attempts += 1; t.error = error
            if t.attempts <= t.retries: t.state = "pending"; return t.state       # automatic retry (maybe on another machine)
        t.state = state
        if state == "failed": self._block_downstream(tid)
        self.save()
        return t.state

    def _block_downstream(self, tid):
        for i in self.order():
            t = self.tasks[i]
            if t.state in ("pending", "ready") and any(self.tasks[d].state in ("failed", "blocked") for d in t.deps): t.state = "blocked"

    def finished(self): return all(t.state in OK + ("failed", "blocked") for t in self.tasks.values())
    def succeeded(self): return all(t.state in OK for t in self.tasks.values())

    def recover(self):
        """After a restart: anything that was submitted/running is unknown - put it back to pending (outputs are re-checked first)."""
        for t in self.tasks.values():
            if t.state in ("submitted", "running", "ready"): t.state = "pending"; t.job_id = ""
        self.reuse_completed(); self.save()

    # ---- persistence (atomic)
    def save(self):
        if not self.path: return
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f: json.dump({"tasks": [t.to_dict() for t in self.tasks.values()], "ts": time.time()}, f, indent=1)
        os.replace(tmp, self.path)

    @classmethod
    def load(cls, path):
        return cls(json.load(open(path))["tasks"], path=path)

    # ---- placement
    @staticmethod
    def fits(t, machine):
        """machine: {'ram_gb','cores','gpu','vram_gb','software':[...]} -> (ok, reason). A 24 GB job never lands on an 8 GB GPU."""
        if t.software and t.software not in machine.get("software", []): return False, f"needs {t.software}"
        if t.cpu > machine.get("cores", 0): return False, "not enough cores"
        if t.ram_gb > machine.get("ram_gb", 1e9): return False, "not enough RAM"
        if t.gpu and machine.get("gpu", 0) < t.gpu: return False, "no GPU"
        if t.vram_gb and machine.get("vram_gb", 0) < t.vram_gb: return False, f"needs {t.vram_gb:g} GB VRAM, has {machine.get('vram_gb', 0):g}"
        return True, ""


def submit_to_deadline(dag, submit_fn):
    """Submit every task in dependency order. submit_fn(task, dep_job_ids) -> job id. Deadline itself then holds each
    job until its dependencies finish, so the graph keeps running even if this process exits."""
    for i in dag.order():
        t = dag.tasks[i]
        if t.state not in ("pending", "ready"): continue
        deps = [dag.tasks[d].job_id for d in t.deps if dag.tasks[d].job_id]
        t.job_id = submit_fn(t, deps); t.state = "submitted"
    dag.save()
    return {i: t.job_id for i, t in dag.tasks.items()}
