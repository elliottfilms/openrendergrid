# Project Storage & Submission (large projects)

Render projects far bigger than your home-folder quota without copying them into your home folder.

## What it does
1. You connect your drive (or pick a folder on a transfer drive) and press **Stage a project…** in the dashboard (or `farm storage analyze <folder>`).
2. **Check:** the farm opens the scene in Houdini (headless) and lists every file it uses: inside the project, outside it, missing, unresolvable, system files, outputs. Nothing is silently left out; the scene is never modified.
3. **Choose storage:** the farm tests every candidate place (write, fsync, read back, hash, speed, free space) and asks every worker over ssh whether *its own Deadline worker* can read it. It recommends one place and says why; you can override.
4. **Copy once, verify every file:** one staged copy on one machine's transfer drive, reachable from every machine at the **same path** (`/net/<machine>/transfer/.orgrid/<you>/projects/<id>/…`), so no path inside any Houdini file has to be rewritten.
5. **Render:** pick the staged scene in *New Render* as usual. Only machines that can really read the project get tasks; output goes to the farm's own `out` folder, not into the staged data.
6. **Clean up** only when you say so (Remove…), or keep it for future renders.

Home-folder sync is unchanged and independent: logging in somewhere else never moves project data.

## Where data lives
| Place | Used for | Notes |
|---|---|---|
| External drive (`/run/media/<you>/…`) | **source only** | workers cannot read a USB drive |
| Transfer drive (`/transfer`, per machine) | staging | 1 TB class, shared by all students on that PC; exported to the lab network by IT |
| `/net/<machine>/transfer` | the same drive seen from any machine (university automounter, NFS v4.2) | identical path on every machine |
| Home | small projects only (default ≤ 25 % of the quota left) | 100 GB quota |
| `~/.farm/storage/` | small index + analyses | rebuilt from the records next to the data if lost |

The farm writes and deletes **only** inside `<drive>/.orgrid/<you>/`, and only paths listed in its own records.

## Transfers
- Streams in 4 MiB blocks (RAM stays small whatever the file size; measured ~60 MiB RSS while copying an 8 GiB file).
- Files ≥ 1 GiB are copied in 64 MiB chunks, each read back and hash-verified, each logged with an fsync'd journal line: a crash resumes at the first unverified chunk (the last two are re-checked on disk).
- Every file is read back and compared (SHA-256) before it counts as transferred; large files are verified per chunk, with a per-file digest of the chunk hashes.
- Unchanged files are skipped by **content**, not date. `--rehash` (CLI engine option) also re-reads the source to catch edits that kept the same date and size.
- Identical files inside a project are sent once and the duplicates are copied on the destination machine (ssh `cp`), so no second transfer over the network.
- State lives in a manifest (atomic replace). The copy runs as its own service, so it survives closing the browser, restarting the dashboard and logging out of the dashboard machine; a watchdog restarts it after a reboot.
- If the source disappears (drive unplugged) the transfer pauses and continues by itself when it returns. If space runs out it pauses and says how much is missing.
- Speed is limited by the machine's ~1 Gbit/s network link; one 300 GB copy is ~50 minutes at best. All workers reading from one machine share that link.

## Project states
`preparing → inspecting → awaiting-confirmation → transferring → verifying → staged → queued → rendering → completed | failed → awaiting-cleanup → archived → deleting → deleted`. Each change is written before the work starts, so a restart continues from the right place. Cancelling a transfer returns the project to *awaiting-confirmation* (resume or remove it).

## Cleanup rules (enforced in code and tested)
Never deleted: anything while a render is queued/rendering, or while a worker holds a lease on it; anything marked *Keep for future renders* unless you confirm; anything because a job failed or because you logged out; your originals; anything outside `<drive>/.orgrid/<you>/projects/<id>/`; anything if the folder is a symbolic link, the record was tampered with, the managed-folder marker is missing, or the source lies inside it. The Remove… button shows exactly what will go (files, size, path) before it does anything.

## Configuration (`~/.farm/storage.json`, all optional)
`home_max_fraction` (0.25), `margin` (0.10 extra space required), `output_headroom_fraction` (0.05), `probe_mib` (16), `min_free_gib` (2).

## Command line
`farm storage list | analyze <folder> | recommend <analysis-id> | stage <analysis-id> [--to transfer:<machine>] [--mode whole|referenced] | cancel|resume|verify|archive <project> | remove <project> [--yes]`

## If something goes wrong
| Message | Meaning / fix |
|---|---|
| "not visible to the worker on this machine (… started before the storage update)" | that machine's worker predates this feature: `farm-svc restart worker` there |
| "failed the access test: folder not found or not mounted" | that machine is off or its drive is unmounted |
| "Paused: source missing" | the drive was unplugged; plug it back, nothing is lost |
| "Paused: out of space" | free space on the staging drive or choose another place |
| "N file(s) failed verification" | re-read mismatch; the farm re-sends those files once, then reports them by name |
| Project shows *unreachable* | the machine holding it is off; it returns when that machine does |
| A file you did not expect is missing from the staged folder | other students can modify `/transfer`; press **Verify** to re-check and repair from the source |

## Run-through: render a staged project (frames to the master machine's drive)
1. Open the dashboard (click **OpenRenderGrid**). Make sure the machines you want show *Idle*. Under **Project Storage & Submission** your project must say **staged** (or **completed**). If it does not exist yet, stage it first (Safe mode on).
2. **New Render**, **Choose…**, pick the staged scene inside the project folder (the staged project's *Render…* button fills it in). A box appears: *Staged project detected*, the folder the frames will be written to (on the master's drive), and, if the scene reaches any file by the original drive's path, a ticked line *Use the staged copy of N file(s)…* with each file listed. Leave it ticked.
3. **Find nodes**, choose the render node, the frame range (try 2 frames or every 10th first), file name with `$F4`, Houdini version, **Submit**. The confirmation shows the exact output folder.
4. Watch it in **Jobs**. Frames appear in `/net/<master>/transfer/.orgrid/<you>/out/<project>/<date-time>/` (on the master itself: `/transfer/…`).
5. Copy the frames where you need them with `rsync -a <that folder>/ <destination>/` (read-only on the source). Nothing in `out/` is ever deleted by the farm.

## Gotcha: /transfer is a different disk on every machine
A path that starts with `/transfer/` names the transfer drive **of whichever machine opens it**. A render sent to `/transfer/Render` ends up scattered over the local drives of all the machines that rendered it, and only the master's share shows up on the master. The farm now rewrites any `/transfer/…` scene or output path chosen in the dashboard to `/net/<master>/transfer/…` (the same disk from every machine) and tells you in the submit message. For a render that was already submitted the old way: pause it, copy `Return*.exr` from each machine's `/net/<machine>/transfer/<folder>/` to one place, and resubmit the missing frames with an explicit frame list (`"frames": "405,563-2630"` in the submit request).

## One broken machine must never stop a render
Karma needs the machine's desktop (X) session. If someone signs out at a lab PC while its worker keeps running, every task there dies in seconds, the machine grabs the next task and fails again, and Deadline used to fail the **whole job** after 100 such errors (this stopped a 2,316-frame render at frame 854). Now: (1) a task checks the display first and says so plainly; (2) when you submit a Karma/Solaris render the farm leaves out machines whose session has gone and tells you which; (3) the dashboard watches running jobs and takes a machine off a job after 4 failed tasks in 10 minutes; (4) farm jobs no longer fail because of the total error count, and a single frame is only given up after 25 tries. To bring a left-out machine back, sign in on its desktop.

## Where rendered frames go
By default to the **master machine's** transfer drive: the machine running the farm (the one named in `~/.farm/dbhost`, normally the one you sit at): `/net/<master>/transfer/.orgrid/<you>/out/<project>/<date-time>/` (on the master itself the same folder is `/transfer/.orgrid/<you>/out/…`). Not in your home folder, not on your external drive (the farm only reads that), and not mixed into the staged project, so removing the project never removes renders.
Before a job is accepted the farm creates its folder on that drive, proves it can write there, and asks every worker whether it can read the project **and** write the output; workers that cannot are left out and named. If the master's drive cannot be used, frames go next to the project instead and the dashboard says so. The submit answer and the dashboard toast show the exact folder.
Change it in `~/.farm/storage.json`: `"output_host": "master"` (default), `"staging"` (next to the project), or a machine name. Frames are large; check free space on that drive (the dashboard shows it when you stage; a 2,316-frame EXR run can need several hundred GB).

## Irreplaceable originals: safe mode
Tick **Safe mode** (CLI: `farm storage analyze --no-inspect`) and the farm only *looks* at the folder (sizes and file list) and never opens the scene on the original drive. Everything it writes goes to the staging drive; after the copy is verified, Houdini inspects the **copy** and the dependency report is attached to the project. Before and after, compare a listing of the original (`find … -printf '%P\t%s\t%T@\n' | sort | sha256sum`) to see that nothing changed.

## Files the render machines cannot see (per-render overrides)
A scene that points at a file by an absolute path that exists only on the machine it was made on (for example `/run/media/<you>/<drive>/…`) cannot find that file on a worker. The analysis lists these as *outside the project folder*. Instead of editing the scene (original or copy), a job can carry a reviewed list of overrides (`"remap": [{"node": "/stage/mat/tex", "parm": "file", "value": "$HIP/tex/a.png"}]` in the submit request). The render process sets exactly those parameters after loading the scene, prints every change in the job log, and saves nothing.

## Limits and honest caveats
- `/transfer` has **no per-user permissions**: any student can read, change or delete files there. Staged data is therefore readable by others on the same lab network; integrity is protected by hash verification, confidentiality is not.
- A transfer drive may be wiped by IT (re-image, maintenance). Keep your originals.
- Dependencies that Houdini cannot resolve without cooking (expressions) are listed as *unresolved*, not guessed.
- Absolute references to a USB drive path cannot exist on workers; use `$HIP`/`$JOB`-relative paths or keep assets inside the project folder.
