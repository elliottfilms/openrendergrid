"""Command-line client for the farm (talks to the farm UI through farm-api, so it works from any machine)."""
import argparse, json, os, subprocess, sys, urllib.parse

API = os.path.join(os.path.dirname(os.path.abspath(__file__)), "farm-api")


def call(method, path, body=None):
    r = subprocess.run([API, method, path], input=json.dumps(body) if body is not None else None, capture_output=True, text=True, timeout=180)
    try:
        return json.loads(r.stdout)
    except ValueError:
        return {"error": (r.stdout + r.stderr).strip()[-300:] or "no answer from the farm"}


def resolve(jobs, refs):
    """Job ids from ids, id prefixes or exact names. Returns (ids, problems)."""
    ids, bad = [], []
    for ref in refs:
        hits = [j for j in jobs if j["id"].startswith(ref) or j["name"] == ref]
        if len(hits) == 1:
            ids.append(hits[0]["id"])
        else:
            bad.append(f"{ref!r}: {'no match' if not hits else 'ambiguous (' + ', '.join(h['id'][:8] for h in hits) + ')'}")
    return ids, bad


def fmt_jobs(jobs):
    rows = [("ID", "NAME", "STATUS", "DONE", "FAILED")] + [(j["id"][:8], j["name"][:28], j["status"], f"{j['done']}/{j['total']}", str(j["failed"])) for j in jobs]
    w = [max(len(r[i]) for r in rows) for i in range(5)]
    return "\n".join("  ".join(c.ljust(w[i]) for i, c in enumerate(r)) for r in rows)


def fmt_status(s):
    lines = [f"Farm {s.get('farm', '?')}: {len(s.get('workers', []))} machine(s)"]
    for w in s.get("workers", []):
        r = w.get("rendering") or []
        lines.append(f"  {w['name']:<10} {w['state']:<10} " + (f"{r[0]['job']} {r[0]['frames']} {r[0].get('progress', '')}" if r else ""))
    return "\n".join(lines)


def _gb(n): return "?" if n is None else f"{n / 2**30:.1f} GiB"


def storage_cmd(a, out, fail):
    import time
    if a.action in ("list", "usage"):
        r = call("GET", "/api/storage/projects")
        if "error" in r: return fail(r["error"])
        rows = [("ID", "NAME", "STATE", "SIZE", "DONE", "WHERE")] + [(p["id"], (p.get("name") or "")[:22], p["state"], _gb(p.get("size_bytes")),
                 f"{(p.get('progress') or {}).get('files_done', 0)}/{(p.get('progress') or {}).get('files_total', '?')}", p.get("destination") or "") for p in r["projects"] if p["state"] != "deleted"]
        w = [max(len(str(x[i])) for x in rows) for i in range(6)]
        out("\n".join("  ".join(str(c).ljust(w[i]) for i, c in enumerate(x)) for x in rows)); out(f"farm storage in use: {_gb(r['usage']['total_bytes'])}"); return 0
    if not a.arg: return fail("give a path (analyze) or an id")
    if a.action == "analyze":
        r = call("POST", "/api/storage/analyze", {"source": os.path.abspath(a.arg), "inspect": not a.no_inspect})
        if "error" in r: return fail(r["error"])
        for _ in range(900):
            s = call("GET", "/api/storage/analysis?id=" + r["id"])
            if s["state"] in ("done", "error", "choose-hip", "unknown"): break
            time.sleep(2)
        if s["state"] == "choose-hip": out("several scenes found; pass one path: " + ", ".join(s["hips"])); return 1
        if s["state"] != "done": return fail(s.get("error", s["state"]))
        m = s["analysis"]["summary"]
        out(f"analysis id: {r['id']}\nwhole project: {_gb(m['whole_project_bytes'])} in {m['whole_project_files']} files\nused by the scene (inside): {_gb(m['referenced_inside_bytes'])}\n"
            f"outside the folder: {_gb(m['outside_bytes'])}   missing: {m['missing']}   unresolved: {m['unresolved']}")
        for n in s["analysis"]["needs_decision"][:15]: out(f"  [{n['kind']}] {n['resolved'] or n['raw']} - {n['why']}")
        return 0
    if a.action == "recommend":
        r = call("POST", "/api/storage/recommend", {"id": a.arg, "mode": a.mode})
        if "error" in r: return fail(r["error"])
        out("recommended: " + str(r["plan"]["chosen"])); [out("  " + x) for x in r["plan"]["reasons"]]; [out(f"  not {x['id']}: {x['why']}") for x in r["plan"]["rejected"]]; return 0
    if a.action == "stage":
        loc = a.to
        if not loc:
            rec = call("POST", "/api/storage/recommend", {"id": a.arg, "mode": a.mode}); loc = (rec.get("plan") or {}).get("chosen")
            if not loc: return fail("no suitable location: " + "; ".join((rec.get("plan") or {}).get("reasons", [rec.get("error", "")])))
            out("staging on " + loc + " (" + "; ".join(rec["plan"]["reasons"][:1]) + ")")
        r = call("POST", "/api/storage/stage", {"id": a.arg, "location": loc, "mode": a.mode}); return fail(r["error"]) if "error" in r else (out("staging started: " + r["id"]) or 0)
    if a.action == "remove":
        pl = call("GET", f"/api/storage/delete-plan?id={a.arg}&override=1")
        if "error" in pl: return fail(pl["error"])
        out(f"would delete {pl['files']} file(s), {_gb(pl['bytes'])} in {pl['path']}"); real = [b for b in pl["blockers"] if "retain" not in b]
        if real: return fail("cannot remove now: " + "; ".join(real))
        if not a.yes and input("Delete these staged files? Your originals are not touched. [y/N] ").strip().lower() != "y": out("not deleted"); return 1
        r = call("POST", "/api/storage/project", {"id": a.arg, "action": "delete", "confirm": True, "override": True}); return fail(r["error"]) if "error" in r else (out("removed") or 0)
    r = call("POST", "/api/storage/project", {"id": a.arg, "action": a.action}); return fail(r["error"]) if "error" in r else (out(a.action + ": ok") or 0)


def main(argv=None, out=print):
    ap = argparse.ArgumentParser(prog="farm", description="Render farm command line")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="machines and what they are doing")
    sub.add_parser("list", help="jobs")
    p = sub.add_parser("submit", help="submit a job from a JSON file (same fields as the web UI)"); p.add_argument("file")
    for name in ("pause", "resume", "requeue"):
        p = sub.add_parser(name, help=f"{name} jobs"); p.add_argument("jobs", nargs="+")
    p = sub.add_parser("cancel", help="delete jobs (asks unless --yes)"); p.add_argument("jobs", nargs="+"); p.add_argument("--yes", action="store_true")
    p = sub.add_parser("dag", help="staged pipelines: dag submit file.json | dag status [name]"); p.add_argument("action", choices=["submit", "status"]); p.add_argument("arg", nargs="?")
    p = sub.add_parser("logs", help="tail a job's log"); p.add_argument("job"); p.add_argument("-n", type=int, default=100); p.add_argument("--errors", action="store_true")
    p = sub.add_parser("storage", help="large projects: storage list | analyze SRC | recommend ID | stage ID [--to LOC] [--mode whole|referenced] | cancel|resume|verify|archive PID | remove PID [--yes]")
    p.add_argument("action", choices=["list", "usage", "analyze", "recommend", "stage", "cancel", "resume", "verify", "archive", "remove"]); p.add_argument("arg", nargs="?")
    p.add_argument("--no-inspect", action="store_true", help="analyze: do not open the scene on the original drive (use for irreplaceable originals)"); p.add_argument("--to"); p.add_argument("--mode", default="whole", choices=["whole", "referenced"]); p.add_argument("--yes", action="store_true")
    a = ap.parse_args(argv)

    def fail(msg):
        out("error: " + msg); return 1

    if a.cmd == "storage": return storage_cmd(a, out, fail)

    if a.cmd == "status":
        s = call("GET", "/api/state"); return fail(s["error"]) if "error" in s else (out(fmt_status(s)) or 0)
    if a.cmd == "dag":
        if a.action == "submit":
            if not a.arg: return fail("give a pipeline JSON file")
            try: body = json.load(open(a.arg))
            except (OSError, ValueError) as e: return fail(f"cannot read {a.arg}: {e}")
            r = call("POST", "/api/dag/submit", body)
            if "error" in r: return fail(r["error"])
            out("submitted " + ", ".join(f"{k}={v[:8]}" for k, v in r["jobs"].items())); return 0
        r = call("GET", "/api/dag/status" + (f"?name={urllib.parse.quote(a.arg)}" if a.arg else ""))
        if "error" in r: return fail(r["error"])
        for pl in r["pipelines"]:
            out(f"{pl['file']}: " + ("FAILED/BLOCKED" if pl.get("finished") and not pl.get("succeeded") else "done" if pl.get("succeeded") else "running"))
            for t in pl.get("tasks", []): out(f"  {t['id']:<14}{t['state']:<10}{t['error']}")
        return 0
    s = call("GET", "/api/state")
    if "error" in s: return fail(s["error"])
    if a.cmd == "list": out(fmt_jobs(s["jobs"])); return 0
    if a.cmd == "submit":
        try: body = json.load(open(a.file))
        except (OSError, ValueError) as e: return fail(f"cannot read {a.file}: {e}")
        r = call("POST", "/api/submit", body); return fail(r["error"]) if "error" in r else (out("submitted " + r["id"]) or 0)
    ids, bad = resolve(s["jobs"], a.jobs if hasattr(a, "jobs") else [a.job])
    if bad: return fail("; ".join(bad))
    if a.cmd == "logs":
        r = call("GET", f"/api/joblog?id={ids[0]}&tail={a.n}" + ("&errors=1" if a.errors else "")); return fail(r["error"]) if "error" in r else (out(r["text"]) or 0)
    if a.cmd == "cancel" and not a.yes:
        if input(f"Delete {len(ids)} job(s)? This cannot be undone [y/N] ").strip().lower() != "y": out("cancelled"); return 1
    action = {"pause": "suspend", "resume": "resume", "requeue": "requeue", "cancel": "delete"}[a.cmd]
    r = call("POST", "/api/job", {"action": action, "ids": ids}); return fail(r["error"]) if "error" in r else (out(f"{a.cmd}: {len(ids)} job(s)") or 0)


if __name__ == "__main__":
    sys.exit(main())
