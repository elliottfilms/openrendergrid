# Changelog
## 0.3.0 – unreleased
- Lock screen always has an on-screen Unlock button: asks for the PIN if one is set, otherwise it must be held for 2 seconds. You can no longer be locked out at the machine itself.
- **Project Storage & Submission** (dashboard section + `farm storage`): large Houdini projects can be rendered without copying them into the home folder. Dependency inspection through Houdini's own API, storage probing (including each worker's own mount-namespace view), recommendation with reasons, resumable chunked hash-verified transfer engine, persistent project records and state machine, lease-based reference tracking, strictly scoped cleanup, scheduling restricted to workers that can read the project.
- Workers are started with `--propagation slave` so university `/net/<host>/transfer` automounts are visible to tasks (without it, tasks saw an empty `/net`).
- Scenes may now live on connected drives and transfer drives as well as in home (`under_home` replaced by an approved-places check; links are still resolved first).
- New machines trust themselves: on login each machine adds its own ssh host keys to the shared known_hosts (`farm_trust.py`), so the farm can reach it with no prompt and nothing accepted from the network.
- Rendered frames go to the master machine's transfer drive by default (`output_host` in `storage.json`); workers must be able to write there as well as read the project.
- One broken machine can no longer fail a job: display check in the task, machines without a desktop session left out of Karma jobs, failing machines taken off a running job (`farm_guard.py`), no job-level error limit.
- `/transfer/...` scene and output paths chosen in the dashboard are rewritten to `/net/<master>/transfer/...` (a plain /transfer path is a different disk on every machine, so frames were scattered over the workers' own drives); explicit frame lists for resubmitting only missing frames.
- Staged projects: files the scene reaches only by the original drive's path are found in the staged copy automatically (per render, nothing saved); the New Render sheet shows them and the output folder.
- Tests no longer leave HOME pointing at a temp folder (it made a later Houdini start its licence daemon without the licence-server preference).
- Safe mode for irreplaceable originals (never opens the scene on the original drive; inspects the staged copy), and reviewed per-render parameter overrides (`farm_remap.py`) for files a worker cannot see.
- Fixes found while testing: dependency scan of a folder reference to `$HOME` no longer walks the whole home; verify is allowed from every state that offers the button.
## 0.2.0 – unreleased
- App: `orgrid` launcher and desktop entry (`orgrid install`), starts the farm and opens the dashboard in its own window; `status`, `stop`.
- Online updates from GitHub (`orgrid update`, dashboard header button): tests the new version first, waits for running jobs, keeps a backup, never downgrades, `orgrid rollback`.
- App: clicking it now takes over as the farm host when the previous host is off (single machine is fine) and always opens the default browser.
- Dashboard: version / update pill, Houdini seat counter, faster polling, instant button feedback, summarised task grid.
- PDG: tasks now get the real HOME/USER (they ran as root, so `$HOME` output paths broke); spread cooks respect free Houdini seats; Service cook type is run out-of-process.
- Windows groundwork: `farm_platform.py` seam and `docs/windows.md` (not working on Windows yet).
## 0.1.0 – unreleased
First extraction of the working prototype: dashboard, Houdini integration, validation, PDG cook, task DAG, lock screen, CLI. See README for what is and is not implemented.
