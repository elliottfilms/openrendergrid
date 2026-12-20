"""Targeted, reviewed, in-memory parameter overrides for ONE render (never saved into any scene file).

A scene that points at a file by an absolute path that only exists on the machine it was made on (for example a USB drive's /run/media/... path)
cannot find that file on a render worker. Rather than rewriting paths inside the scene (original or staged copy), the farm can set exactly
those parameters in the render process after the scene has loaded. The list lives in a small JSON file named by $ORGRID_REMAP_FILE:
    [{"node": "/stage/mat/tex1", "parm": "file", "value": "$HIP/tex/a.png"}]
Every override is printed in the job log.
"""
import json, os, re

NODE = re.compile(r"^/[\w./-]+$")
PARM = re.compile(r"^\w+$")


def load(path=None):
    path = path or os.environ.get("ORGRID_REMAP_FILE")
    if not path: return []
    items = json.load(open(path))
    for r in items:
        if not (isinstance(r, dict) and NODE.match(r.get("node", "")) and PARM.match(r.get("parm", "")) and isinstance(r.get("value"), str) and "\n" not in r["value"]):
            raise ValueError(f"bad override: {r!r}")
    return items


def apply(hou, items, log=print):
    """Set each override; returns how many were applied. A parameter that does not exist is reported, not guessed at."""
    n = 0
    for r in items:
        p = hou.parm(r["node"] + "/" + r["parm"])
        if p is None: log(f"REMAP skipped: {r['node']}/{r['parm']} does not exist in this scene"); continue
        old = p.unexpandedString()
        p.set(r["value"]); n += 1
        log(f"REMAP {r['node']}/{r['parm']}: {old}  ->  {r['value']}   (this render only; no file is changed)")
    return n
