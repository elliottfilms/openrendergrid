# Changelog
## 0.2.0 – unreleased
- App: `orgrid` launcher and desktop entry (`orgrid install`), starts the farm and opens the dashboard in its own window; `status`, `stop`.
- Online updates from GitHub (`orgrid update`, dashboard header button): tests the new version first, waits for running jobs, keeps a backup, never downgrades, `orgrid rollback`.
- Dashboard: version / update pill, Houdini seat counter, faster polling, instant button feedback, summarised task grid.
- PDG: tasks now get the real HOME/USER (they ran as root, so `$HOME` output paths broke); spread cooks respect free Houdini seats; Service cook type is run out-of-process.
- Windows groundwork: `farm_platform.py` seam and `docs/windows.md` (not working on Windows yet).
## 0.1.0 – unreleased
First extraction of the working prototype: dashboard, Houdini integration, validation, PDG cook, task DAG, lock screen, CLI. See README for what is and is not implemented.
