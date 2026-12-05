#!/usr/bin/env python3
"""Build dist/openrendergrid-<version>.tar.gz plus manifest.json with SHA-256 checksums (no network, no signing yet)."""
import hashlib, json, os, tarfile, sys
root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ver = open(os.path.join(root, "VERSION")).read().strip()
files = sorted(os.path.join(d, f) for top in ("farm", "dashboard", "integrations", "docs")
               for d, _, fs in os.walk(os.path.join(root, top)) for f in fs if "__pycache__" not in d)
os.makedirs(os.path.join(root, "dist"), exist_ok=True)
arc = os.path.join(root, "dist", f"openrendergrid-{ver}.tar.gz")
with tarfile.open(arc, "w:gz") as t:
    for f in files: t.add(f, arcname=os.path.relpath(f, root))
sha = lambda p: hashlib.sha256(open(p, "rb").read()).hexdigest()
manifest = {"version": ver, "os": ["linux"], "houdini": ["21", "22"], "channel": "beta" if "-" in ver or ver.startswith("0.") else "stable",
            "files": {os.path.relpath(f, root): sha(f) for f in files}, "archive": {"name": os.path.basename(arc), "sha256": sha(arc)}}
json.dump(manifest, open(os.path.join(root, "dist", "manifest.json"), "w"), indent=1)
open(os.path.join(root, "dist", "SHA256SUMS"), "w").write(f"{sha(arc)}  {os.path.basename(arc)}\n")
print("built", arc)
