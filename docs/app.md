# The OpenRenderGrid app

## Install (once per user)
```bash
~/.farm/bin/orgrid install --desktop     # --desktop also puts an icon on the Desktop
```
This adds `OpenRenderGrid` to the applications menu (press Super and type its name), creates `~/.local/bin/orgrid`, and installs the icon. Right-click the icon for **Farm status**, **Check for updates** and **Stop the farm**. Remove it again with `orgrid uninstall` (the farm itself in `~/.farm` is untouched).

## What the icon does
1. If the dashboard is already reachable (directly, or through an SSH tunnel it opens for you) it opens it in its own window.
2. If not, it runs `farm-up` (database, workers, dashboard on every machine) and opens the window when the dashboard answers. This takes about a minute.
3. If the machine that hosted the farm (`~/.farm/dbhost`) is switched off or no longer on the network, **this machine takes over automatically** and starts the farm itself, so it works with a single machine. The change is logged in `~/.farm/dbhost.history`; the old machine's database and job history are not touched and are used again if you point `dbhost` back at it. If that machine is on but will not let this one in (for example an unknown ssh host key), nothing is started and the message says what to fix, so the farm is never split in two.
4. At most once a day it quietly checks GitHub and shows a notification if an update exists.

The dashboard opens in your default web browser. To get its own chrome-less window instead (Chrome/Chromium `--app` mode), create `~/.farm/app.json` containing `{"window": "app"}`.

## Updates
```bash
orgrid update --check      # look only
orgrid update --dry-run    # list the files that would change
orgrid update              # install
orgrid rollback            # undo the last update
```
or click the version pill in the dashboard header (it turns orange when an update exists). An update:
- only replaces the farm's code (`bin/`, `ui/`, `houdini/`, `docs/`, `tests/`); your jobs, settings and database are never touched;
- runs the **new version's unit tests first** and installs nothing if they fail or if any file has a syntax error;
- waits while jobs are rendering (`--force` overrides);
- never downgrades: if GitHub is behind your installed version it says so and stops;
- keeps the last 5 backups in `~/.farm-backups/` (`orgrid rollback` restores the newest);
- restarts the dashboard backend afterwards (a few seconds; running renders are unaffected).

Settings are in `~/.farm/update.json` (`repo`, `branch`, `check_hours`, `keep_backups`). Use `"branch": "main"` for the stable channel. The repository must be readable by git on this machine; a private repository needs `gh auth login` (or a credential helper).
Security note: updates are fetched over HTTPS from the configured repository and are **not signature-checked yet**; only point `repo` at a repository you trust.

`~/.farm` is shared by all lab machines through the home folder, so one update updates every machine.

## New machines and ssh trust
Every lab PC shares your home folder, so `~/.ssh/known_hosts` is one file for all of them. When you sign in on a machine and open a terminal (the heartbeat starts from `~/.zshrc`), or click the app, **that machine adds its own ssh host keys to the file** (read from its own `/etc/ssh`; nothing is accepted from the network). The other machines can then ssh to it, which is what lets the farm start its worker, without the "are you sure?" question. If a machine is re-imaged and its key changes, only its own old entry is replaced. Writes are locked and atomic, so many machines can sign in at once.
A machine joins the farm when you are signed in on it; its worker stops when you sign out.
