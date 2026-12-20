"""Project Storage & Submission: the glue between inspection, storage choice, transfer, the job store and the render submission.

   analyze(source)          inspect a project on an SSD / transfer drive / home (size, dependencies, missing files)
   recommend(aid, workers)  probe every candidate location and explain the choice
   begin_stage(...)         create the staged project and start the transfer as its own service (survives restarts and logouts)
   stage_run(pid)           the transfer service: copy -> verify -> staged, persisting every step
   prepare_submit(pid, ..)  which workers can really read the project, and the scene/output paths to render with
"""
import os, re, sys, json, time, shutil, socket, threading, hashlib, secrets
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import farm_platform as P, farm_storage as S, farm_deps as D, farm_transfer as T, farm_jobstore as J

HIP_EXT = (".hip", ".hiplc", ".hipnc")
STORAGE_DIR = os.path.expanduser("~/.farm/storage")
ANALYSIS_DIR = os.path.join(STORAGE_DIR, "analysis")
ME = socket.gethostname().split(".")[0]
_tasks = {}                       # analysis id -> progress (in this process only; the finished analysis is a file)


BASES = []                        # extra approved staging bases (tests); real bases are /transfer, /net/*/transfer and home


def store():
    return J.Store(STORAGE_DIR, bases=BASES)


def kind_of(path):
    rp = os.path.realpath(path)
    if rp.startswith(f"/run/media/{S.user()}") or rp.startswith(f"/media/{S.user()}"): return "external"
    if rp.startswith("/transfer") or rp.startswith("/net/"): return "transfer"
    return "home" if rp.startswith(os.path.realpath(os.path.expanduser("~"))) else "other"


# ------------------------------------------------------------------ 1. analysis
def find_hips(root, depth=2):
    out = []
    for d, ds, fs in os.walk(root):
        if d[len(root):].count(os.sep) >= depth: ds[:] = []
        ds[:] = [x for x in ds if not x.startswith(".") and x not in ("backup", "backups")]
        out += [os.path.join(d, f) for f in fs if f.lower().endswith(HIP_EXT)]
    return sorted(out)


def start_analysis(source, hip=None, hfs=None, inspect=True):
    """Returns {id} at once; the work (scan + Houdini inspection) runs in a thread and is polled with analysis_status()."""
    if not S.allowed_location(source, "read", bases=BASES): return {"error": "That location is not one the farm may read (use your home, a connected drive, or a transfer drive)."}
    if not os.path.exists(source): return {"error": "Path not found. Is the drive still connected?"}
    aid = "a" + secrets.token_hex(4); _tasks[aid] = {"state": "scanning", "ts": time.time()}
    threading.Thread(target=_analyze_thread, args=(aid, source, hip, hfs, inspect), daemon=True).start()
    return {"id": aid}


def _analyze_thread(aid, source, hip, hfs, inspect=True):
    t = _tasks[aid]
    try:
        if os.path.isfile(source): hip, root = source, os.path.dirname(source)
        else:
            root = source; hips = find_hips(root)
            if not hips: raise RuntimeError("No Houdini scene (.hip, .hiplc, .hipnc) found in that folder.")
            if hip is None and len(hips) > 1: t.update(state="choose-hip", hips=[os.path.relpath(h, root) for h in hips]); return
            hip = os.path.join(root, hip) if hip else hips[0]
        t.update(state="inspecting" if inspect else "scanning", hip=hip, root=root)
        a = D.inspect(hip, root, hfs) if inspect else quick_analysis(hip, root)
        a["source"] = {"path": root, "kind": kind_of(root)}; a["hip_rel"] = os.path.relpath(hip, root); a["id"] = aid; a["created"] = time.time()
        os.makedirs(ANALYSIS_DIR, exist_ok=True); T._atomic_write(os.path.join(ANALYSIS_DIR, aid + ".json"), a)
        t.update(state="done")
    except Exception as e:      # shown to the user as text, never a stack trace
        t.update(state="error", error=str(e)[:300])


def quick_analysis(hip, root):
    """Safe mode for irreplaceable originals: only LOOK at the folder (sizes), never open the scene in Houdini on the original drive.
    The scene is inspected later on the staged copy."""
    ok, n, size, trunc = D._measure(root, budget=1800)
    return {"hip": hip, "project_root": root, "houdini": None, "HIP": root, "JOB": root, "items": [], "needs_decision": [], "inspected": False,
            "summary": {"references": 0, "whole_project_files": n, "whole_project_bytes": size, "referenced_inside_bytes": size, "referenced_inside_files": n,
                        "outside_bytes": 0, "outside_files": 0, "estimated": trunc, "missing": 0, "unresolved": 0, "system": 0, "outputs": 0}}


def inspect_copy(pid, st=None, hfs=None):
    """After staging in safe mode: let Houdini open the COPY and record its dependencies. The original is never opened."""
    st = st or store(); rec = st.get(pid); mp = _manifest_path(rec); dp = os.path.join(os.path.dirname(mp), pid + ".deps.json")
    a = json.load(open(dp))
    if a.get("inspected", True): return a
    b = D.inspect(os.path.join(rec["root"], rec["hip"]), rec["root"], hfs)
    b.update(source=a["source"], hip_rel=a["hip_rel"], id=a.get("id"), created=a.get("created"), inspected=True, inspected_on="the staged copy")
    T._atomic_write(dp, b)
    rec = st.get(pid); rec["deps"] = {"summary": b["summary"], "needs_decision": b["needs_decision"][:50]}; st.save(rec)
    return b


def suggest_overrides(analysis, rec):
    """Files the scene reaches by the ORIGINAL drive's absolute path (a path render machines cannot see) that exist at the same place in the staged copy.
    Returns per-render overrides {node, parm, value, from}: the value is relative to $HIP, so every machine resolves it inside the staged project.
    Nothing is written to any scene; the farm applies these in the render process only (see farm_remap.py)."""
    src = ((rec.get("source") or {}).get("path") or "").rstrip("/"); root = rec["root"]
    if not src: return []
    hip_dir = os.path.dirname(os.path.join(root, rec.get("hip") or ""))
    out, seen = [], set()
    for it in analysis.get("items", []):
        raw = it.get("raw") or ""
        if it.get("kind") != "outside" or not it.get("node") or not it.get("parm") or "`" in raw or not raw.startswith(src + "/"): continue
        target = os.path.join(root, raw[len(src) + 1:])
        if not os.path.exists(target) or (it["node"], it["parm"]) in seen: continue
        seen.add((it["node"], it["parm"]))
        out.append({"node": it["node"], "parm": it["parm"], "value": "$HIP/" + os.path.relpath(target, hip_dir), "from": raw})
    return out


def overrides_for_scene(scene, st=None):
    """For a scene inside a staged project: the suggested overrides, where frames will go, and which project it is. None if not a staged scene."""
    import re
    m = re.match(r"^(.*?)/\.orgrid/" + re.escape(S.user()) + r"/projects/([^/]+)/", os.path.realpath(scene) + "/")
    if not m: return None
    st = st or store(); pid = m.group(2); rec = st.get(pid)
    try: a = json.load(open(os.path.join(os.path.dirname(_manifest_path(rec)), pid + ".deps.json")))
    except (OSError, ValueError): a = {"items": []}
    out_root = S.output_base(None, rec["base"])
    return {"project": pid, "overrides": suggest_overrides(a, rec), "inspected": a.get("inspected", True), "output_folder": os.path.join(S.managed_root(out_root), "out", pid), "output_drive": out_root}


def analysis_status(aid):
    t = dict(_tasks.get(aid) or {})
    if t.get("state") == "done" or not t:
        try: return {"state": "done", "analysis": json.load(open(os.path.join(ANALYSIS_DIR, aid + ".json")))}
        except (OSError, ValueError): return {"state": "unknown", "error": "analysis not found (it expired or the dashboard was restarted)"}
    return t


def need_bytes(a, mode):
    s = a["summary"]
    return (s["whole_project_bytes"] if mode == "whole" else s["referenced_inside_bytes"]) + s["outside_bytes"]


# ------------------------------------------------------------------ 2. where to stage
def recommend(aid, workers, mode="whole", hosts=None):
    a = json.load(open(os.path.join(ANALYSIS_DIR, aid + ".json"))); need = need_bytes(a, mode)
    ev = S.evaluate(need, workers, hosts)
    return {"need_bytes": need, "mode": mode, "workers": workers, "candidates": [{k: v for k, v in c.items() if k != "nfs_path"} for c in ev["candidates"]],
            "plan": ev["plan"], "quota": ev["quota"]}


# ------------------------------------------------------------------ 3. staging
def _manifest_path(rec): return os.path.join(S.managed_root(rec["base"]), "manifests", rec["id"] + ".json")
def _unit(pid): return "farm-xfer-" + re.sub(r"[^A-Za-z0-9]", "", pid)[:40]


def begin_stage(aid, location_id, mode, workers, st=None):
    st = st or store(); a = json.load(open(os.path.join(ANALYSIS_DIR, aid + ".json")))
    cands = {c["id"]: c for c in S.discover()}
    loc = cands.get(location_id)
    if not loc or loc["kind"] == "external": return {"error": "That is not a place the farm can stage to."}
    base = S.base_for_staging(loc) if loc["kind"] != "home" else loc["root"]
    pr = S.probe(base)
    if not pr["ok"]: return {"error": f"Cannot use {location_id}: {pr['error']}"}
    need = need_bytes(a, mode)
    if pr["free_bytes"] < need * 1.1: return {"error": f"Not enough space on {location_id}: {need / 2**30:.1f} GiB needed, {pr['free_bytes'] / 2**30:.1f} GiB free."}
    rec = st.create(os.path.basename(a["project_root"].rstrip("/")) or "project", a["source"], base, mode, a["hip_rel"], need, a["summary"]["whole_project_files"],
                    plan={"location": location_id, "probe": pr, "workers": workers})
    try:
        st.transition(rec["id"], "inspecting", "analysis attached"); st.transition(rec["id"], "awaiting-confirmation", "user confirmed the package")
        os.makedirs(os.path.dirname(_manifest_path(rec)), exist_ok=True)
        T._atomic_write(os.path.join(os.path.dirname(_manifest_path(rec)), rec["id"] + ".deps.json"), a)
        st.transition(rec["id"], "transferring", f"to {location_id}")
        start_service(rec)
    except Exception as e:           # never leave a half-created project behind: mark it failed (and removable) and say why
        try: st.transition(rec["id"], "failed", f"could not start the transfer: {e}")
        except Exception: pass
        return {"error": f"Could not start staging: {e}"}
    return {"id": rec["id"]}


def start_service(rec):
    unit = _unit(rec["id"])
    if P.service_active(unit): return "already running"
    cmd = [sys.executable, os.path.abspath(__file__), "stage-run", rec["id"]]
    return P.run_service(unit, cmd)


def stage_run(pid, st=None, wait_limit=None):
    """Service body: transfer, verify (repair once), mark staged. Every state change is written first, so a restart resumes here."""
    st = st or store(); rec = st.get(pid); mp = _manifest_path(rec); src = rec["source"]["path"]
    only = None
    if rec["mode"] == "referenced":
        a = json.load(open(os.path.join(os.path.dirname(mp), pid + ".deps.json"))); only = D.package_files(a, "referenced")["files"]
    if rec["state"] == "verifying": rec = st.transition(pid, "transferring", "resumed")
    for attempt in range(3):
        res = T.run_until_done(mp, src, rec["root"], only=only, poll=20, wait_limit=wait_limit)
        if res == "paused": return "paused"            # still 'transferring' on record; the watchdog (or Resume) starts it again
        if res == "cancelled": st.transition(pid, "awaiting-confirmation", "cancelled by the user; resume or delete it"); return "cancelled"
        if res == "failed":
            m = T.load_manifest(mp); bad = [f"{r}: {e.get('error')}" for r, e in m["files"].items() if e["state"] == "failed"][:5]
            st.transition(pid, "failed", "some files could not be transferred: " + "; ".join(bad)); return "failed"
        st.transition(pid, "verifying", "re-reading every staged file")
        bad = T.Engine(mp, src, rec["root"], only=only).verify()
        if not bad: break
        st.transition(pid, "transferring", f"{len(bad)} file(s) failed verification; sending them again")
    else:
        st.transition(pid, "failed", "verification kept failing"); return "failed"
    st.transition(pid, "staged", "all files verified")
    try: inspect_copy(pid, st)
    except Exception as e:                                         # not fatal: the project IS staged; only the dependency report is missing
        try:
            rec = st.get(pid); rec["note_deps"] = f"dependency inspection of the copy failed: {str(e)[:200]}"; st.save(rec)
        except Exception: pass
    return "staged"


def progress(pid, st=None):
    st = st or store(); rec = st.get(pid); m = T.load_manifest(_manifest_path(rec)) or {}
    return {"id": pid, "state": rec["state"], "name": rec.get("name"), "root": rec["root"], "base": rec["base"], "progress": m.get("progress"),
            "pause_reason": m.get("pause_reason") if rec["state"] == "transferring" else None, "destination": rec.get("plan", {}).get("location"),
            "note": rec["history"][-1]["note"] if rec.get("history") else "", "retain": rec.get("retain"), "size_bytes": rec.get("size_bytes"),
            "jobs": rec.get("jobs", {}), "service": P.service_active(_unit(pid)) if rec["state"] in ("transferring", "verifying") else None,
            "hip": rec.get("hip"), "mode": rec.get("mode")}


def cancel(pid, st=None):
    st = st or store(); rec = st.get(pid); open(_manifest_path(rec) + ".cancel", "w").close(); return {"ok": True}


def resume(pid, st=None):
    st = st or store(); rec = st.get(pid)
    try: os.remove(_manifest_path(rec) + ".cancel")
    except OSError: pass
    if rec["state"] in ("awaiting-confirmation", "failed"): st.transition(pid, "transferring", "resumed by the user")
    elif rec["state"] not in ("transferring", "verifying"): return {"error": f"A project that is '{rec['state']}' has nothing to resume."}
    return {"ok": True, "service": start_service(st.get(pid))}


def watchdog(st=None):
    """Called periodically on the dashboard machine: a transfer whose service is gone (reboot, crash) is started again from its manifest."""
    st = st or store(); n = 0
    for r in st.list():
        if r.get("state") in ("transferring", "verifying") and P.service_active(_unit(r["id"])) is False and not os.path.exists(_manifest_path(r) + ".cancel"):
            try: start_service(r); n += 1
            except Exception: pass
    return n


# ------------------------------------------------------------------ 4. submission support
def prepare_submit(pid, live_workers, st=None, probe=None, out_host=None, probe_local=None):
    """Storage accessibility is a prerequisite for scheduling: ask each worker whether it can read this project now AND write the output drive.
    Rendered frames go to the master machine's transfer drive by default (setting 'output_host' in ~/.farm/storage.json, or out_host here)."""
    st = st or store(); rec = st.get(pid); probe = probe or S.probe_worker; probe_local = probe_local or S.probe
    if rec["state"] not in ("staged", "completed", "queued", "rendering", "failed", "archived"):
        return {"error": f"The project is '{rec['state']}', not staged yet."}
    base = rec["base"]; out_root = S.output_base(out_host, base); note = None
    if out_root != base:
        pr = probe_local(out_root)                                    # creates <out drive>/.orgrid/<you>/ and proves we can write there
        if not pr.get("ok"):
            note = f"The output drive {out_root} could not be used ({pr.get('error')}); frames go next to the project instead."; out_root = base
        else: out_free = pr.get("free_bytes")
    if out_root == base: out_free = (probe_local(base) or {}).get("free_bytes")
    ok, excluded = [], {}
    for w in live_workers:
        r = probe(w, base)
        if r.get("ok") and out_root != base: r = probe(w, out_root) if r.get("ok") else r                       # the worker must also be able to WRITE the output drive
        if r.get("ok"): ok.append(w)
        else: excluded[w] = r.get("error") or "cannot read the project / write the output"
    if not ok: return {"error": "No worker can read the staged project and write the output right now: " + "; ".join(f"{w}: {e}" for w, e in excluded.items())}
    return {"scene": os.path.join(rec["root"], rec["hip"]), "workers": ok, "excluded": excluded, "out_base": os.path.join(S.managed_root(out_root), "out", pid),
            "out_root": out_root, "out_free_bytes": out_free, "out_note": note, "base": base}


def sync_jobs(jobs, st=None, lookup=None):
    """Mirror Deadline's job states onto the projects that own those jobs (queued / rendering / completed / failed).
    `lookup(job_id)` asks Deadline about a job that is not in the recent list: its status, or None when the job no longer exists
    (a deleted job must not keep a project locked forever)."""
    st = st or store(); status = {j["id"]: str(j.get("status", "")).lower() for j in jobs}
    for r in st.list():
        if not r.get("jobs") or r.get("state") in ("deleted", "deleting", "unreachable"): continue
        for jid, j in r["jobs"].items():
            if jid not in status and j.get("state") in J.ACTIVE_JOB_STATES and lookup:
                got = lookup(jid)
                status[jid] = "gone" if got is None else str(got).lower()
        if all(r["jobs"][j].get("state") == "gone" or status.get(j) == "gone" for j in r["jobs"]):
            for jid in r["jobs"]:
                if r["jobs"][jid].get("state") != "gone":
                    try: st.job_state(r["id"], jid, "gone")
                    except J.StoreError: pass
            if r["state"] in ("queued", "rendering"):
                try: st.transition(r["id"], "staged", "its render jobs no longer exist")
                except J.StoreError: pass
            continue
        seen = [status[j] for j in r["jobs"] if j in status and status[j] != "gone"]
        for jid in r["jobs"]:
            if jid in status and r["jobs"][jid].get("state") != status[jid]:
                try: st.job_state(r["id"], jid, status[jid])
                except J.StoreError: pass
        if not seen: continue
        if "rendering" in seen: tgt = "rendering"
        elif any(x in ("active", "queued", "pending", "suspended") for x in seen): tgt = "queued"
        elif "failed" in seen: tgt = "failed"
        elif all(x == "completed" for x in seen): tgt = "completed"
        else: continue
        if tgt != r["state"] and tgt in J.ALLOWED.get(r["state"], ()):
            try: st.transition(r["id"], tgt, "from the render job states")
            except J.StoreError: pass


def main(a):
    if len(a) == 2 and a[0] == "stage-run": print(stage_run(a[1])); return 0
    if len(a) >= 2 and a[0] == "analyze":
        r = start_analysis(a[1], a[2] if len(a) > 2 else None)
        if "error" in r: print(r["error"]); return 1
        while True:
            s = analysis_status(r["id"])
            if s["state"] in ("done", "error", "choose-hip"): break
            time.sleep(2)
        print(json.dumps(s if s["state"] != "done" else {"id": r["id"], "summary": s["analysis"]["summary"], "needs_decision": s["analysis"]["needs_decision"][:10]}, indent=1)); return 0
    print(__doc__); return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
