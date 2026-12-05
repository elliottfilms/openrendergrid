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
