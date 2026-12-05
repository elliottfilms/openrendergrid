"""Home-folder render farm tools for Houdini (used by the Farm Submit node and the shelf tools).

Talks to the farm through ~/.farm/bin/farm-api, so it works from any signed-in lab machine.
"""
import json
import os
import re
import shutil
import subprocess
import time

import hou

FARM = os.path.expanduser("~/.farm")
HOME = os.path.expanduser("~")
_FRAME_RE = re.compile(r"\$F\d?|\$FF")
_cache = {"t": 0, "state": None}


def _env():
    """Houdini sets PYTHONHOME for its own Python, which breaks the system python3 used by the helper scripts."""
    e = dict(os.environ)
    for k in ("PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP", "LD_LIBRARY_PATH"):
        e.pop(k, None)
    return e


# --------------------------------------------------------------------------- plumbing
def _api(method, path, body=None, timeout=150):
    r = subprocess.run([f"{FARM}/bin/farm-api", method, path], input=json.dumps(body) if body is not None else None,
                       capture_output=True, text=True, timeout=timeout, env=_env())
    try:
        return json.loads(r.stdout)
    except ValueError:
        return {"error": (r.stdout + r.stderr).strip()[-300:] or "no answer from the farm"}


def _state(max_age=20):
    if _cache["state"] is None or time.time() - _cache["t"] > max_age:
        s = _api("GET", "/api/state", timeout=30)
        if "workers" in s:
            _cache.update(t=time.time(), state=s)
        elif _cache["state"] is None:
            return s
    return _cache["state"]


def _msg(text, title="Render Farm", severity=hou.severityType.Message, details=None):
    if hou.isUIAvailable():
        hou.ui.displayMessage(text, title=title, severity=severity, details=details)
    else:
        print(f"[{title}] {text}")


def _confirm(text, buttons=("OK", "Cancel"), title="Render Farm"):
    if not hou.isUIAvailable():
        return 0
    return hou.ui.displayMessage(text, buttons=buttons, default_choice=0, close_choice=len(buttons) - 1, title=title)


def _guard(fn):
    def wrapper(*a, **k):
        try:
            return fn(*a, **k)
        except hou.OperationFailed as e:
            _msg(str(e), severity=hou.severityType.Error)
        except Exception as e:  # noqa
            _msg(f"{type(e).__name__}: {e}", severity=hou.severityType.Error)
    return wrapper


# --------------------------------------------------------------------------- menu for the Houdini version parm
def hfs_menu():
    """Menu items for the node's Houdini version: ['auto', 'Auto …', 'hfs22.0.387', 'hfs22.0.387 (all 12 machines)', …]"""
    items = ["auto", "Auto (best version that every machine has)"]
    s = _state(60)
    if s and "hfsHosts" in s:
        live = sum(1 for w in s.get("workers", []) if w.get("live")) or 1
        for v in s.get("hfs", []):
            n = len(s["hfsHosts"].get(v, []))
            items += [v, f"{v}  ({'all machines' if n >= live else f'only {n} of {live} machines'})"]
    return items


def _auto_hfs():
    s = _state()
    if not s or "hfsHosts" not in s:
        return ""
    live = sum(1 for w in s.get("workers", []) if w.get("live")) or 1
    common = [v for v in s["hfs"] if len(s["hfsHosts"].get(v, [])) >= live]
    mine = "hfs" + hou.applicationVersionString()
    if mine in common:
        return mine
    return common[0] if common else (s["hfs"][0] if s["hfs"] else "")


# --------------------------------------------------------------------------- reading the render node
_OUT_PARMS = ("picture", "vm_picture", "sopoutput", "outputimage", "copoutput", "ri_display_0")


def _frame_dependent(parm):
    try:
        f0 = hou.frame()
        a = parm.eval()
        hou.setFrame(f0 + 1)
        b = parm.eval()
        hou.setFrame(f0)
        return a != b or "$F" in parm.unexpandedString()
    except Exception:  # noqa
        return True


def inspect_rop(rop):
    """Which parm redirects this node's output, what it writes now, and does that name contain a frame number."""
    out = parm = raw = ""
    for pn in _OUT_PARMS:
        p = rop.parm(pn)
        if p is not None:
            try:
                v = p.eval()
            except Exception:  # noqa
                v = ""
            if v and not v.startswith("op:"):
                out, parm, raw = v, pn, p.unexpandedString()
                break
    if not out and rop.parm("outputimage") is not None:       # Solaris usdrender_rop: settings prim decides, this overrides it
        parm, raw = "outputimage", "$HIPNAME.$F4.exr"
        stage = hou.node("/stage")
        for c in (stage.children() if stage else []):
            if c.type().name().split("::")[0] in ("karmarendersettings", "rendersettings", "renderproduct", "karmarenderproducts") and c.parm("picture") is not None:
                raw, out = c.parm("picture").unexpandedString(), c.parm("picture").eval()
                break
    has_frame = True
    if out and parm and rop.parm(parm) is not None and parm != "outputimage":
        has_frame = _frame_dependent(rop.parm(parm))
    elif out:
        has_frame = bool(_FRAME_RE.search(raw))
    return {"parm": parm, "raw": raw, "out": out, "hasFrame": has_frame}


def _rop_range(rop):
    f1, f2 = rop.parm("f1"), rop.parm("f2")
    if f1 is not None and f2 is not None:
        try:
            if not rop.parm("trange") or rop.evalParm("trange") != 0:
                return rop.evalParm("f1"), rop.evalParm("f2"), (rop.evalParm("f3") if rop.parm("f3") else 1)
        except Exception:  # noqa
            pass
    return None


def _playbar():
    a, b = hou.playbar.playbackRange()
    return a, b, 1


def _expand(tpl, rop):
    hip = hou.getenv("HIPNAME") or "scene"
    for a, b in (("${HIPNAME}", hip), ("$HIPNAME", hip), ("${OS}", rop.name()), ("$OS", rop.name())):
        tpl = tpl.replace(a, b)
    return tpl


# --------------------------------------------------------------------------- the buttons
def _snapshot(path, name):
    d, base = os.path.split(path)
    stem, ext = os.path.splitext(base)
    stem = re.sub(r"_farm_v\d+$", "", stem)
    n = 1
    while os.path.exists(os.path.join(d, f"{stem}_farm_v{n:03d}{ext}")):
        n += 1
    dst = os.path.join(d, f"{stem}_farm_v{n:03d}{ext}")
    shutil.copy2(path, dst)
    return dst


@_guard
def send(node):
    """Save the scene, (optionally) keep a versioned copy, and submit it to the farm."""
    rop = node.parm("rop").evalAsNode()
    if rop is None:
        return _msg("Pick a render node in the “Render node” field first (for example /out/karma1 or a /stage render node).", severity=hou.severityType.Warning)
    hip = hou.hipFile.path()
    if hou.hipFile.isNewFile() or not os.path.exists(hip):
        return _msg("Save the scene first (File ▸ Save As), so the farm has a file to render.", severity=hou.severityType.Warning)
    if not hip.startswith(HOME + "/"):
        return _msg("The scene must be inside your home folder so every machine can read it.", severity=hou.severityType.Warning)

    info = inspect_rop(rop)
    outdir = node.evalParm("outdir").strip().rstrip("/")
    tpl = _expand(node.parm("outname").unexpandedString().strip(), rop)   # unexpanded: Houdini would turn $F4/$OS into this node's values
    if outdir:
        if not outdir.startswith(HOME + "/"):
            return _msg("The output folder must be inside your home folder.", severity=hou.severityType.Warning)
        if not info["parm"]:
            return _msg(f"{rop.path()} has no output setting the farm can redirect.\nClear the output folder to use the node's own, or pick another render node.", severity=hou.severityType.Warning)
        if not _FRAME_RE.search(tpl):
            fixed = re.sub(r"(\.[A-Za-z0-9]+)$", r".$F4\1", tpl) if "." in tpl else tpl + ".$F4.exr"
            if _confirm(f"“{tpl}” has no frame number, so every frame would overwrite the same file.\n\nUse “{fixed}” instead?", ("Use it and continue", "Cancel")) != 0:
                return
            tpl = fixed
            node.parm("outname").set(fixed)
    elif not info["hasFrame"]:
        return _msg("This render node's own output has no frame number, so every frame would overwrite the same file.\n\nSet an Output folder and a File name containing $F4 on this node.", severity=hou.severityType.Warning)

    mode = node.evalParm("rangemode")
    rng = (_rop_range(rop) if mode == 0 else _playbar() if mode == 1 else tuple(node.parmTuple("range").eval())) or _playbar()
    f1, f2, step = int(rng[0]), int(rng[1]), max(1, int(rng[2]))
    if f2 < f1:
        return _msg("The last frame is before the first frame.", severity=hou.severityType.Warning)

    # existing files in the output folder
    if outdir:
        ex = _api("GET", "/api/existing?dir=" + _q(outdir) + "&name=" + _q(tpl), timeout=30)
        if ex.get("count") and _confirm(f"{ex['count']} files in that folder already match this name and will be overwritten.\n(e.g. {', '.join(ex.get('files', [])[:3])})", ("Overwrite and send", "Cancel")) != 0:
            return

    hou.hipFile.save()
    scene = hip
    if node.evalParm("snapshot"):
        scene = _snapshot(hip, "")
    hfs = node.evalParm("hfs")
    if hfs in ("", "auto"):
        hfs = _auto_hfs()
    name = _expand(node.parm("jobname").unexpandedString().strip() or "$HIPNAME", rop)
    payload = {"scene": scene, "rop": rop.path(), "f1": f1, "f2": f2, "step": step, "chunk": max(1, node.evalParm("chunk")), "name": name,
               "hfs": hfs, "priority": node.evalParm("priority"), "nice": 10 if node.evalParm("lowprio") else 0, "suspended": bool(node.evalParm("paused")),
               "renderLicense": False, "parm": info["parm"], "raw": info["raw"], "out": info["out"], "hasFrame": info["hasFrame"]}
    if outdir:
        payload.update(outDir=outdir, nameTpl=tpl)
    else:
        d, g = os.path.split(info["out"]) if info["out"] else (None, None)
        payload.update(dir=d, glob=re.sub(r"\d+(?!.*\d)", "*", g) if g else None)

    hou.ui.setStatusMessage("Sending to the farm…") if hou.isUIAvailable() else None
    res = _api("POST", "/api/submit", payload)
    if res.get("error"):
        return _msg("The farm did not accept the job:\n\n" + res["error"], severity=hou.severityType.Error)
    node.parm("lastjob").set(f"{name} — {res['id'][:8]}  ({time.strftime('%H:%M:%S')})")
    where = (f"{outdir}/{tpl}" if outdir else (info["out"] or "the node's own output"))
    if hou.isUIAvailable():
        hou.ui.setStatusMessage(f"Sent “{name}” to the farm.", severity=hou.severityType.ImportantMessage)
        if _confirm(f"Sent “{name}” to the farm.\n\nFrames {f1}–{f2}  •  Houdini {hfs.replace('hfs', '')}\nOutput: {where}", ("Open dashboard", "OK")) == 0:
            open_dashboard()


def _q(s):
    from urllib.parse import quote
    return quote(s, safe="")


@_guard
def open_dashboard(*_):
    subprocess.Popen([f"{FARM}/bin/farm-open"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, env=_env())
    if hou.isUIAvailable():
        hou.ui.setStatusMessage("Opening the render farm dashboard…")


@_guard
def release_all(*_):
    s = _state(5) or {}
    n = sum(1 for w in s.get("workers", []) if w.get("live"))
    if _confirm(f"Release all machines?\n\nThis stops the farm workers on {n or 'every'} signed-in machine{'' if n == 1 else 's'} so they are free for other people. "
                "Tasks that are rendering right now go back in the queue.\n\nNothing is logged out or closed on those machines, and auto-join stays off until you press “Rejoin machines”.",
                ("Release all machines", "Cancel")) != 0:
        return
    subprocess.Popen([f"{FARM}/bin/farm-release"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, env=_env())
    if hou.isUIAvailable():
        hou.ui.setStatusMessage("Releasing all machines…", severity=hou.severityType.ImportantMessage)


@_guard
def rejoin_all(*_):
    subprocess.Popen([f"{FARM}/bin/farm-rejoin"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, env=_env())
    if hou.isUIAvailable():
        hou.ui.setStatusMessage("Putting the machines back on the farm…", severity=hou.severityType.ImportantMessage)


@_guard
def create_node(*_):
    """Shelf tool: create (or select) a Farm Submit node in /out and point it at the selected render node."""
    out = hou.node("/out")
    existing = [n for n in out.children() if n.type().name().startswith("farm_submit")]
    node = existing[0] if existing else out.createNode("farm_submit", "farm_submit1")
    sel = [n for n in hou.selectedNodes() if n != node and (n.type().category() == hou.ropNodeTypeCategory() or n.type().name().startswith("usdrender"))]
    if sel:
        node.parm("rop").set(sel[0].path())
    node.setSelected(True, clear_all_selected=True)
    node.moveToGoodPosition()
    if hou.isUIAvailable():
        for pane in hou.ui.paneTabs():
            if pane.type() == hou.paneTabType.NetworkEditor:
                pane.setCurrentNode(node)
                break
    return node
