# Distributed simulation and staged pipelines - investigation and what exists

## Reality check
A FLIP/pyro/vellum **solve is sequential in time** (frame N needs the state of frame N-1) and the particle set is one coupled dataset. It cannot be cut into independent frame chunks. What can be distributed:

| Stage | Parallel across machines? | How |
|---|---|---|
| FLIP solve | No (one machine, big RAM) | Single task with a **checkpointed cache** (write every frame; restart from last good frame). Spatial domain splitting exists only via Houdini's own distributed sim (Tractor/"Sim Tracker"/Houdini Engine slices) - needs a network-capable setup not available here |
| Particle meshing / surfacing | Yes, per frame | chunked frame tasks |
| Attribute delete / optimise | Yes, per frame | chunked frame tasks |
| Whitewater | Source emission per frame is independent; the whitewater **solve** is again sequential | solve = one task, meshing = chunks |
| Final combine / render | Yes, per frame | chunked frame tasks |

## Implemented: `bin/farm_dag.py` (+ `submit_dag` in `farm-ui`, `/api/dag/submit`)
- Task = id, command, deps, inputs, outputs, frames/chunk, software (e.g. `hfs22.0.466`), cpu/ram/gpu/vram.
- Validated DAG (cycles, unknown/self dependencies rejected), topological order and levels, parallel branches.
- A task is **done only when its output files exist and are non-empty**; otherwise it fails and is retried (default 2 retries); a failed task **blocks** its dependants.
- **Reuse:** fingerprint (command + input sizes/mtimes); unchanged tasks with valid outputs are not repeated. State saved atomically; `recover()` resumes after a restart.
- Placement check `Dag.fits` (software version, cores, RAM, GPU, VRAM): a 24 GB job never matches an 8 GB GPU.
- Submission maps each task to a Deadline job with `JobDependencies` (verified live: dependent job stays *Pending* until its parent completes). Outputs must be inside your home folder.
- Tests: `tests/test_dag.py`, `tests/test_machines.py`.

Example (`POST /api/dag/submit`): sim (1 task, hfs22) -> mesh (chunked frames) + whitewater-mesh (chunked) -> combine.

## Not built (needs design / hardware this session did not have)
Automatic detection of a Houdini network's dependencies, `farm` CLI for DAGs, GPU/VRAM discovery in the scheduler (`fits` is ready; machine inventory is not collected yet), AI/CUDA job types, spatial sim splitting, multi-GPU training. A generic task API for other applications is simply the `/api/dag/submit` JSON.
