# OpenRenderGrid

An independent, early-stage distributed rendering and task-execution tool for VFX and animation, built around Houdini and Amazon Deadline. It is **not** affiliated with, endorsed by, or maintained by any university.

> **Status: 0.1.0 – pre-release, single-site prototype.** Read "Implemented" vs "Planned" below; nothing in "Planned" works yet.

## What it is / why
Lab computers that share one home folder can be turned into a render farm without administrator rights: Deadline workers run as user services, MongoDB runs as a user process, and a web dashboard plus Houdini shelf tools sit on top. OpenRenderGrid is that layer.

## Implemented
- User-level farm bring-up/shutdown (`farm-up`, `farm-down`, `farm-release`, `farm-rejoin`), no admin rights
- Web dashboard: machines, jobs, live status, output folder picker, per-machine Identify / live screen, remove stalled machines
- Houdini: ROP/Solaris/Husk submission, frame validation (exit code 4 on bad frames), Houdini shelf + "Farm Submit" HDA (Houdini 21/22 tested headless)
- PDG/TOPs: pick a TOP node in the web form (or API) and cook it as a farm job on one machine (`farm-tops`)
- Task DAG engine with dependencies, output validation, retries, reuse, restart recovery (`farm/farm_dag.py`)
- RAM/VRAM inventory per machine; pipeline tasks are only placed on machines that fit (tested with mocks); `farm dag submit|status`; symlink-safe path checks
- Cold database backup script `farm-backup` (written, NOT yet run)
- Qt lock-screen overlay (deterrent only, not OS security)
- Opt-in idle guard and webhook notifications; `farm` command line client
- 61 unit tests (`python3 -m unittest discover -s tests`)

## Planned (NOT implemented)
GitHub-release updater with signed releases and rollback · Windows support · authenticated multi-user mode · AI/CUDA job types · spatial simulation splitting · Nuke/Blender integrations · database backup tooling · formal data-protection test suite.

## Architecture (today)
Deadline 10 (repository on shared storage) + MongoDB on one host + a Python `ThreadingHTTPServer` dashboard (`farm/farm-ui`, `dashboard/index.html`) + per-machine systemd *user* services. Houdini pieces live in `integrations/houdini`. **Single point of failure:** the database/dashboard host.

## Requirements
Linux (tested on RHEL 9), Python 3.9+, Amazon Deadline 10 (you must obtain it yourself), Houdini 21/22 installed under `/opt/hfs*` with a licence you are entitled to use on a farm. Check your licence terms before running a farm. This project does **not** include or redistribute Houdini, Deadline or any proprietary software.

## Install / configure
Paths are currently assumed under `~/.farm` and `~/Thinkbox`; copy `farm/` to `~/.farm/bin`. See `docs/quickstart.md`. A proper installer is planned.

## Development
```bash
python3 -W ignore -m unittest discover -s tests
```
See CONTRIBUTING.md and SECURITY.md.

## Licence
Apache-2.0 (see LICENSE and docs/licensing.md).
