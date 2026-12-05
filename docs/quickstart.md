# Booting up the render farm

Run these from any lab PC you are signed in to (all machines share your home folder).

1. **Sign in on every machine you want to use** (each one needs your login to be active; the farm stops on that machine when you log out).
2. **Start everything** (database, tunnels, workers, dashboard) with one command:
   ```bash
   ~/.farm/bin/farm-up
   ```
3. **Open the dashboard:**
   ```bash
   ~/.farm/bin/farm-open
   ```
   (a browser opens on the dashboard; from another machine it tunnels automatically)
4. In **Machines**: press **Identify all** to see every machine's name on its screen. Anything not listed is not signed in or not running. Press **Remove stalled machines** to clean the list.
5. Submit work from the dashboard, from the **Houdini shelf** (Render Farm), or with `~/.farm/bin/farm submit job.json`.

Shut down / release machines: `~/.farm/bin/farm-release` (stops workers on all machines, leaves your files alone); bring them back with `~/.farm/bin/farm-rejoin`.
Check status: `~/.farm/bin/farm status`. If the dashboard looks stale after an update: `~/.farm/bin/farm-svc restart ui`.

**Lock a machine's screen while it renders:** dashboard -> Lock (per machine) or **Lock all screens**; or `~/.farm/bin/farm-lock lock` on the machine. Optional PIN: `farm-lock setpin`. Unlock from the dashboard or `farm-lock unlock`. It auto-expires after 12 h. This is a deterrent, not OS security.

Licence: never run `hserver -q` or `sesictrl logout` on these machines; the Houdini licence server is set once in your shared home.
