#!/bin/bash
# Copy the working prototype (~/.farm) into this repo layout. Review `git diff` before committing.
S=${1:-$HOME/.farm}; R=$(cd "$(dirname "$0")/.." && pwd)
for f in "$S"/bin/*; do [ "$(basename "$f")" = farm-license ] || cp "$f" "$R/farm/"; done   # farm-license handles passwords: never published
mkdir -p "$R/farm/dlwrap"; cp "$S/dlwrap/deadlinecommand" "$R/farm/dlwrap/"
cp "$S/ui/index.html" "$S/ui/icon.svg" "$R/dashboard/"; cp -r "$S/houdini/." "$R/integrations/houdini/"
cp "$S"/tests/*.py "$R/tests/"; cp "$S"/docs/*.md "$R/docs/"; cp "$S/QUICKSTART.md" "$R/docs/quickstart.md"
sed -i 's#"\.\.", "bin"#"..", "farm"#; s#, "bin")#, "farm")#; s#/\.\./bin#/../farm#' "$R"/tests/*.py
sed -i 's/ (see the farm-license script)/ (sign in to SideFX in Houdini or the licence administrator)/' "$R/dashboard/index.html"
find "$R" -name __pycache__ -prune -exec rm -rf {} +
