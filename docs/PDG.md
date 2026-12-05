# Houdini PDG / TOPs on the farm

## What is implemented and tested (Houdini 22.0.466, headless)
- `bin/farm-tops inspect <hip>` lists TOP networks, nodes, schedulers and static work-item counts.
- `bin/farm-tops cook <hip> <node> [--clean]` cooks a TOP node (and everything upstream) with PDG's local scheduler on one machine. Exit 4 if any work item failed or the node did not finish cooking (so Deadline retries it on another machine). Tested: success (4 items) and failure (script raising an exception).
- Dashboard API `/api/tops-info` and `/api/submit-tops` (no web form yet). A real farm job ran end-to-end.
- PDG's own caching applies: already-cooked work items are reused unless `--clean`.

## Spreading ONE network over several machines
Do not rebuild this: Houdini ships a **Deadline Scheduler TOP node**. Drop it in your TOP network, set it as the default scheduler; each work item then becomes a Deadline task on this farm. It needs `DEADLINE_PATH` (the `~/Thinkbox/Deadline10/bin` folder) and the repository. NOT yet tested here (the shared home/fake-root worker setup may need extra environment) - first test: a network of 4 `pythonscript` items, check each runs on a different machine.

## Not yet built
Web form for TOPs, node-level DAG export of a TOP network, per-work-item monitoring in the dashboard.
