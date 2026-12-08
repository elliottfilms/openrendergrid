# Windows support: groundwork and plan

**Status: not working on Windows.** Nothing here has been run on Windows. What exists:

- `farm/farm_platform.py`: the single place that answers "what does this OS do?" (paths, `.exe` names, how to run a script, how to open a browser window, notifications, where launchers go). New code (`orgrid`, the updater) uses it; the existing scripts do not yet.
- `farm/farm_win.py`: one-PC bring-up (database + Deadline worker as the current user, no admin, no services). **Written, never run on Windows.**
- `orgrid install` has an **untested** Windows branch that creates a Start Menu shortcut.
- `orgrid`, the updater and their tests use only the Python standard library and `git`, so they are the first pieces that should run unchanged on Windows.

## What still assumes Linux (audit of `farm/`)
| Area | Where | Needed for Windows |
|---|---|---|
| Keeping services alive | `farm-svc` uses `systemd-run --user`, and `unshare` for a private `/var/lib` | Task Scheduler (or NSSM) for database, worker and dashboard; `farm_platform.service_backend()` is the hook |
| Starting things on other machines | `farm-up`, `farm-down`, `farm-open`, `farm-api`, `farm-rejoin`, `farm-release` (bash + `ssh`) | rewrite in Python; remote start needs OpenSSH Server, WinRM or a self-starting agent on each PC |
| Shell scripts | 12 scripts start with `#!/bin/bash` | port to Python (preferred) |
| Houdini location | `/opt/hfs*`, `hython`, `houdini_setup_bash` in 8 files | `C:\Program Files\Side Effects Software\Houdini x.y.z`, `hython.exe`, `houdini_setup.bat`; add a `farm_platform.houdini_dirs()` |
| Process control | `pgrep`/`pkill` (4 files), `/proc` (2 files: load, RAM inventory) | `psutil`, or `tasklist`/WMI |
| Temp and paths | hard-coded `/tmp` (5 files), `$HOME`, `/`-separated paths | `tempfile.gettempdir()`, `os.path`, `USERPROFILE`; PDG path mapping for mixed Linux/Windows farms |
| Browser / notifications | `xdg-open` (2 files) | already handled in `farm_platform` |
| Deadline + MongoDB | Linux installers under `~/Thinkbox` | Windows Deadline Client/Worker and MongoDB; `deadlinecommand.exe` |
| Lock screen overlay | Qt overlay (`farm_lock_qt.py`) | probably portable; untested |
| Shared storage | one shared home folder | UNC paths or drive letters, same on every machine |

## Suggested order
1. Run `python -m unittest discover -s tests` on a Windows machine and fix what fails (expect `/tmp`, `bash` and path assumptions).
2. Move the existing scripts onto `farm_platform` one at a time, each with a test that mocks the OS.
3. Port bring-up (`farm-up`/`farm-down`) to Python with a `windows-task` service backend.
4. Houdini discovery and `hython.exe` for PDG/ROP submission.
5. Then a mixed Linux/Windows test farm.

Please do not advertise Windows support until step 5 has been done on real machines.
