# Project Storage & Submission: test evidence

Run on 2026-12-19 on lab PCs (RHEL 9, three machines signed in, ~1 Gbit/s links) with a real external SSD (exFAT) and the two transfer drives involved. 166 automated tests pass (`python3 -W ignore -m unittest discover -s tests`); the table lists the ten required scenarios and what was really run.

| # | Scenario | Result |
|---|---|---|
| 1 | Existing workflow | **Passed.** A TOPs cook spread over three machines (12 work items) completed 12/12 with the new code, home-folder scene as before. |
| 2 | External SSD submission | **Passed (staging + gate).** A 26.1 GiB, 6,637-file project was selected from the SSD, analysed (Houdini inspected the scene), staged to a transfer drive (not home: only 18 GiB of home quota was free), verified, and removed again. Nothing was written to the SSD. A full render of that particular scene was not run (it is a 3,972-item city generator); rendering from staged storage was run with test scene below (#7). |
| 3 | Larger than the home quota | **Passed with real data:** the 26.1 GiB SSD project and a 14 GiB synthetic project both exceeded the remaining home quota (18 GiB left) and were staged on transfer drives; the recommendation rejected home with the reason. |
| 4 | 300 GB project | **Not run.** It needs your 300 GB project and about an hour. Measured: 196 MiB/s local ingest (26 GiB in 2 min), ~60 MiB/s to another PC's drive including read-back verification; memory stayed ~60 MiB while copying an 8 GiB file. Extrapolation: ~25 min local, ~1.5 h to a remote drive. The 300 GB size appears nowhere in the code. |
| 5 | Interrupted transfer | **Passed.** The transfer service was killed with SIGKILL mid-way through an 8 GiB file; systemd restarted it and the copy continued from ~17 % (not from zero), then verified. Also unit-tested: hard process crash, torn last chunk, cancel, drive unplug (simulated). Physically unplugging the SSD was not done. |
| 6 | Data integrity | **Passed.** `rsync -c` (independent checksum comparison) of both projects against their sources: 0 differing files. One file that failed on the first real run (a race, fixed) was repaired by Resume without re-sending the rest. |
| 7 | Multi-machine rendering | **Passed after a fix.** A staged project on one PC's drive was rendered by three PCs (12 PDG tasks, 12/12). The first attempt failed: workers run in a private mount namespace and could not see the `/net` automounts; fixed (`--propagation slave`) and the access probe now checks each worker's *own* view. Lease files appeared while rendering and disappeared afterwards; project state went queued, rendering, completed. |
| 8 | Worker failure | **Passed.** A task process was killed mid-render on one machine; the job recorded one error, retried, completed 12/12; re-verification of the staged project afterwards: 0 failed files. |
| 9 | Storage cleanup | **Passed on real drives.** Removing one staged project deleted exactly its 3,404 files; the other project, the SSD, and every other entry on both transfer drives were unchanged. Refusals demonstrated: retained project without confirmation, worker lease present, jobs still active. |
| 10 | Login on another PC | **Passed by inspection.** No login hook, autostart entry or shell profile touches storage; transfers start only from an explicit Stage/Resume/Verify, or from the watchdog restarting one already running. Project data is never synchronised into home. |

## Defects found by these tests (all fixed, each with a regression test)
1. Workers could not see `/net/<host>/transfer` (private mount namespace) and the ssh-based probe did not notice. The probe now looks through the worker process's own mount namespace.
2. Duplicate files copied by two threads at once raced on the same temporary file (seen on the real SSD project).
3. Lock folders on the NTFS transfer drives could linger after removal and block the next update; the lock is now released by renaming.
4. Empty folders were not recreated.
5. A deleted render job kept a project locked forever; a killed task's lease could outlive it (leftover backup copy of the lease file).
6. A half-created project stayed stuck when starting a transfer failed.
7. "Verify" was refused from states that offered the button.
8. A dependency scan followed a reference to the home folder and walked all of it.
