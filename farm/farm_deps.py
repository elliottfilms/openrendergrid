"""Find every external file a Houdini scene needs, so a large project can be packaged without guessing.

Two halves:
  collect(hip)   runs INSIDE hython (Houdini's own API: hou.fileReferences(), parameter-aware, expands $HIP/$JOB/variables)
  analyze(...)   plain Python: resolves, classifies (inside / outside / system / missing / unresolved / output), measures sizes,
                 expands frame sequences, and builds the dependency manifest the user reviews before anything is transferred.
The .hip file is never modified. Paths are never rewritten: references that cannot be satisfied are reported, not "fixed".
"""
import os, re, sys, json, glob, time, shlex, subprocess

SYSTEM_PREFIXES = ("/opt/hfs", "/opt/sidefx_packages", "/opt/sidefx", "/usr/", "/lib/", "/lib64/", "/etc/")   # identical on every farm machine: not copied
OUTPUT_PARMS = {"sopoutput", "vm_picture", "picture", "outputimage", "lopoutput", "output", "ar_picture", "usdoutput", "cacheoutput", "dopoutput",
                "vm_dcmfilename", "vm_dsmfilename", "ri_display_0", "soho_diskfile", "savepath", "path_out", "outfile", "filename_out"}
SEQ = re.compile(r"\$F\d*|\$\{F\d*\}|\$FF|<UDIM>|<udim>|%0?\d*d|\$SF|\$T\b|@@SEQ@@|@@UDIM@@")


# ------------------------------------------------------------------ inside hython
def collect(hip):
    import hou
    hou.hipFile.load(hip, suppress_save_prompt=True, ignore_load_warnings=True)
    out = {"hip": os.path.realpath(hip), "HIP": hou.getenv("HIP"), "JOB": hou.getenv("JOB"), "houdini": hou.applicationVersionString(), "refs": []}
    for parm, raw_path in hou.fileReferences():
        if not raw_path: continue
        try: raw = parm.unexpandedString() if parm is not None else raw_path
        except Exception: raw = raw_path
        try: expanded = hou.expandString(raw_path)
        except Exception: expanded = raw_path
        # hou.expandString("$HIP/a.$F4.exr") returns ONE frame's file. To see the whole sequence, protect the frame variables, expand the rest.
        prot = re.sub(r"<UDIM>|<udim>", "@@UDIM@@", re.sub(r"\$F\d*|\$\{F\d*\}|\$FF|\$SF|%0?\d*d", "@@SEQ@@", raw))
        try: pattern = hou.expandString(prot) if prot != raw and "`" not in raw else None
        except Exception: pattern = None
        node = parm.node() if parm is not None else None
        out["refs"].append({"raw": raw, "path": raw_path, "expanded": expanded, "pattern": pattern, "node": node.path() if node else None, "parm": parm.name() if parm is not None else None,
                            "node_type": node.type().name() if node else None, "category": node.type().category().name() if node else None})
    return out


# ------------------------------------------------------------------ plain python
def _sequence_glob(path):
    g = re.sub(r"\$F\d*|\$\{F\d*\}|\$FF|\$SF|%0?\d*d|@@SEQ@@", "*", path)
    g = re.sub(r"<UDIM>|<udim>|@@UDIM@@", "[0-9][0-9][0-9][0-9]", g)
    return g


def _measure(path, budget=20.0):
    """(exists, file_count, bytes, truncated) for a file, a folder, or a frame-sequence pattern. Stops after `budget` seconds on a huge folder
    and says so (truncated=True: the numbers are lower bounds), so one reference to a giant folder can never freeze the analysis."""
    t0 = time.time()
    if SEQ.search(path):
        n = tot = 0
        for p in glob.iglob(_sequence_glob(path)):
            try: tot += os.path.getsize(p); n += 1
            except OSError: pass
            if n % 256 == 0 and time.time() - t0 > budget: return True, n, tot, True
        return n > 0, n, tot, False
    if os.path.isdir(path):
        n = tot = 0
        for d, _, fs in os.walk(path):
            for f in fs:
                try: tot += os.path.getsize(os.path.join(d, f)); n += 1
                except OSError: pass
            if time.time() - t0 > budget: return True, n, tot, True
        return True, n, tot, False
    if os.path.isfile(path): return True, 1, os.path.getsize(path), False
    return False, 0, 0, False


def classify(ref, hip_dir, project_root):
    raw, exp = ref["raw"], (ref.get("pattern") or ref["expanded"] or ref["path"])      # a sequence's protected pattern beats the single-frame expansion
    r = {"node": ref.get("node"), "parm": ref.get("parm"), "raw": raw, "resolved": None, "kind": None, "files": 0, "bytes": 0}
    if "`" in exp or "`" in raw and exp == raw:
        r.update(kind="unresolved", note="contains an expression that cannot be evaluated without cooking"); return r
    if exp.startswith(("op:", "opdef:", "oplib:", "temp:")) or "://" in exp:
        r.update(kind="virtual", note="not a file on disk"); return r
    p = exp if os.path.isabs(exp) else os.path.normpath(os.path.join(hip_dir, exp))
    r["resolved"] = p
    if "$" in p and not SEQ.search(p):
        r.update(kind="unresolved", note="contains an unknown variable"); return r
    if os.path.isdir(p) and not SEQ.search(p):          # a reference to the project's own folder or a parent of it (e.g. $JOB, $HOME) is context, not data to copy
        rp = os.path.realpath(p); here = {os.path.realpath(os.path.expanduser("~")), os.path.realpath(hip_dir)}
        root = os.path.realpath(project_root or hip_dir)
        if rp in here or rp == root or root.startswith(rp.rstrip("/") + "/"):
            r.update(kind="context", exists=True, note="the project's own (or a parent) folder: a setting like $JOB, not a file to copy"); return r
    if p.startswith(SYSTEM_PREFIXES):                   # part of the Houdini/OS install on every farm machine: never measured, never copied
        r.update(kind="system", exists=os.path.exists(p)); return r
    exists, n, size, trunc = _measure(p); r.update(files=n, bytes=size, exists=exists)
    if trunc: r.update(truncated=True, note="folder is very large: scanning stopped early, the size shown is a minimum")
    is_out = (ref.get("parm") or "") in OUTPUT_PARMS
    if not exists:
        r["kind"] = "output" if is_out else "missing"; return r
    rp = os.path.realpath(p) if not SEQ.search(p) else p
    if project_root and (rp == project_root or rp.startswith(project_root.rstrip("/") + "/")): r["kind"] = "inside"
    else: r["kind"] = "outside"
    if is_out and r["kind"] != "system": r["kind"] = "output"
    return r


def analyze(collected, project_root=None):
    """Turn raw references into the manifest shown to the user. Sums are bytes; 'whole project' is everything under project_root."""
    hip = collected["hip"]; hip_dir = os.path.dirname(hip); project_root = os.path.realpath(project_root or hip_dir)
    items, seen = [], set()
    for ref in collected["refs"]:
        c = classify(ref, hip_dir, project_root)
        key = (c["resolved"], c["kind"])
        if key in seen and c["resolved"]: continue
        seen.add(key); items.append(c)
    by = lambda k: [i for i in items if i["kind"] == k]
    total = lambda lst: sum(i["bytes"] for i in lst)
    need_inside, need_outside = by("inside"), by("outside")
    _, whole_files, whole_bytes, whole_trunc = _measure(project_root, budget=900)
    hip_size = os.path.getsize(hip)
    return {
        "hip": hip, "project_root": project_root, "houdini": collected.get("houdini"), "HIP": collected.get("HIP"), "JOB": collected.get("JOB"),
        "items": items,
        "summary": {
            "references": len(items), "whole_project_files": whole_files, "whole_project_bytes": whole_bytes,
            "referenced_inside_bytes": total(need_inside) + hip_size, "referenced_inside_files": sum(i["files"] for i in need_inside) + 1,
            "outside_bytes": total(need_outside), "outside_files": sum(i["files"] for i in need_outside),
            "estimated": whole_trunc or any(i.get("truncated") for i in items),
            "missing": len(by("missing")), "unresolved": len(by("unresolved")), "system": len(by("system")), "outputs": len(by("output")),
        },
        "needs_decision": [{"raw": i["raw"], "resolved": i["resolved"], "why": {"missing": "the file does not exist", "unresolved": i.get("note", ""),
                            "outside": "lives outside the project folder; workers need it at the same path"}[i["kind"]], "kind": i["kind"], "bytes": i["bytes"]}
                           for i in items if i["kind"] in ("missing", "unresolved", "outside")],
    }


def package_files(analysis, mode="whole"):
    """Files to stage. 'whole' = the entire project folder (directory tree preserved, the safe default).
    'referenced' = the scene + only the files it references inside the project (much smaller; items found by inspection only)."""
    root = analysis["project_root"]
    if mode == "whole": return {"mode": "whole", "root": root, "files": None}
    rels = {os.path.relpath(analysis["hip"], root)}
    for i in analysis["items"]:
        if i["kind"] != "inside" or not i["resolved"]: continue
        p = i["resolved"]
        for f in (glob.iglob(_sequence_glob(p)) if SEQ.search(p) else ([p] if os.path.isfile(p) else (os.path.join(d, x) for d, _, fs in os.walk(p) for x in fs))):
            rels.add(os.path.relpath(os.path.realpath(f), root))
    return {"mode": "referenced", "root": root, "files": sorted(rels)}


def inspect(hip, project_root=None, hfs=None, timeout=900):
    """Run the Houdini-side collector with the farm's usual environment, then analyse. Needs a free Houdini licence seat."""
    hfs = hfs or (sorted(glob.glob("/opt/hfs*"), reverse=True) or [None])[0]
    if not hfs: raise RuntimeError("no Houdini installation found under /opt")
    out = os.path.join(os.environ.get("TMPDIR", "/tmp"), f"orgrid-deps-{os.getpid()}.json")
    cmd = f"cd {shlex.quote(hfs)} && source ./houdini_setup_bash >/dev/null 2>&1 && hython {shlex.quote(os.path.abspath(__file__))} --collect {shlex.quote(hip)} {shlex.quote(out)}"
    r = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, timeout=timeout)
    if not os.path.exists(out):
        raise RuntimeError("Houdini could not inspect the scene: " + ((r.stderr or r.stdout).strip().splitlines() or ["no output"])[-1][:200])
    try: return analyze(json.load(open(out)), project_root)
    finally: os.remove(out)


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--collect":
        json.dump(collect(sys.argv[2]), open(sys.argv[3], "w"))
    elif len(sys.argv) >= 2:
        a = inspect(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None); print(json.dumps({"summary": a["summary"], "needs_decision": a["needs_decision"][:10]}, indent=1))
    else:
        print(__doc__)
