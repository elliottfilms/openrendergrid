# Houdini PDG / TOPs on the farm

## What is implemented and tested (Houdini 22.0.466, headless)
- `bin/farm-tops inspect <hip>` lists TOP networks, nodes, schedulers and static work-item counts.
- `bin/farm-tops cook <hip> <node> [--clean]` cooks a TOP node (and everything upstream) with PDG's local scheduler on one machine. Exit 4 if any work item failed or the node did not finish cooking (so Deadline retries it on another machine). Tested: success (4 items) and failure (script raising an exception).
- Dashboard API `/api/tops-info` and `/api/submit-tops` (no web form yet). A real farm job ran end-to-end.
- PDG's own caching applies: already-cooked work items are reused unless `--clean`.

## Spreading ONE network over several machines (Deadline Scheduler TOP) - TESTED on one machine
Houdini's own **Deadline Scheduler** TOP node works with this farm, with three settings that are easy to miss:
1. The scheduler starts `deadlinecommand` with an **empty environment**, so it cannot find our user-level Deadline. `farm-tops cook --spread` (or the "Spread work items" switch in the web form) points `DEADLINE_PATH` at `~/.farm/dlwrap`, a wrapper that restores the environment.
2. A `Python Script` TOP defaults to cook type *Generate* (runs inside Houdini, never reaches the farm). Set the node's **Cook Type** to *Out-of-Process* (or use ROP Fetch etc.) and set its **TOP Scheduler Override** to the Deadline Scheduler node.
3. Set the scheduler's **Working Directory** inside your home folder (shared storage).

Result of the test: 3 work items -> one Deadline job "PDG TASKS", 3/3 tasks completed, outputs written, farm job exit 0. **Only one machine was online, so spreading over several machines is not yet proven** (Deadline distributes the job's tasks like any other job, so it should).
Caveat: the "spread" cook itself occupies one worker while it waits. With a single online machine it can wait forever for a free worker - use "spread" only with 2+ machines online.

## Not yet built
Node-level DAG export of a TOP network, per-work-item monitoring in the dashboard.

## How to use TOPs on the farm (step by step)
1. In Houdini build your TOP network (`/obj/topnet1` or `/stage/...`). Add a **Deadline Scheduler** node inside it and set its **Working Directory** to a folder in your home.
2. On every node that does real work (Python Script, ROP Fetch, HDA Processor...): set **TOP Scheduler Override** to the Deadline Scheduler node and make the node cook **Out-of-Process** (Python Script's "Cook Type"; ROP Fetch does this already). *Generate* / *In-Process* nodes run inside the cook and are NOT distributed.
3. Save the .hip inside your home folder.
4. Dashboard -> New job -> scene = your .hip -> switch on **This is a TOP network** -> **Find nodes**.
5. Choose a node marked **END OF CHAIN** (cooking a node cooks everything upstream of it, not what comes after - picking the first node only generates its items).
6. Switch on **Spread work items across machines** and submit.
7. Two jobs appear: the *cook* (holds one machine, coordinates) and **PDG TASKS** (one task per work item, shared out like any farm job). Need 2+ machines idle.
Notes: only machines that have the same Houdini version as the cook are used (others fail with "hython does not exist"; the form picks the machines automatically). Output files should be written to your home folder.

## Worked example: "scatter buildings -> run my building HDA on each machine -> combine"
Tested locally (12 buildings -> 12 files -> one combined file with 72 prims): scene `farm_test/city.hipnc` (generator script `farm_test/mk_city.py`).
- `/obj/city/OUT_POINTS` = scattered points (one per building).
- TOP net `/obj/buildings`: **Generic Generator** (Item Count = `npoints("/obj/city/OUT_POINTS")`) -> **ROP Geometry Output** (SOP = your building generator, output `.../building_`@pdg_index`.bgeo.sc`) -> **Wait for All** -> **Python Script** (merges all `building_*.bgeo.sc` into one file; In-Process).
- Inside the generator, pick the item's own point with the environment variable `$PDG_INDEX` (Blast SOP: group `$PDG_INDEX`, grouptype Points, Delete Non Selected). Feed that point's attributes (P, pscale, seed...) into your HDA's parameters.
- For the farm: add a **Deadline Scheduler** node, set the ROP Geometry Output's TOP Scheduler Override to it, and set the scheduler's **Machine List** (whitelist) to machines that have your Houdini version.


## Spreading over several machines (ssh bridge) - tested
The lab firewalls reject every TCP connection between machines except ssh, so PDG tasks on other machines could not call back to the cook
("PDGnet RPC ... Destination unreachable"). `farm-tops cook --spread` therefore:
1. starts a private `mqserver` bound to 127.0.0.1 on random ports (a pair in 40000-59999),
2. opens a reverse ssh forward of those two ports to every machine in the whitelist, using the farm's own tunnel-only key `~/.ssh/id_farm`
   (it can forward ports but cannot run commands); the user name, config and known_hosts are passed explicitly because workers run as fake root,
3. switches the Deadline Scheduler to "Connect" mode at `127.0.0.1` with those ports (in memory only; your .hip is not saved),
4. stops the forwards and the mqserver when the cook ends. Machines whose forward fails are dropped from the whitelist.
Test: 12 work items -> one "PDG TASKS" job, 12/12 completed, 3 tasks on each of 4 machines. Note `--clean` rewrites outputs.
