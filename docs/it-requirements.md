# What the large-project storage feature needs from university IT

Nothing below is required to use the feature today; it works with a normal student account using services IT already provides. These are the things that would make it safer or faster.

## Used today (please confirm this is acceptable use)
- Each lab PC exports its transfer drive to the lab network over NFS and provides the `/net/<host>` automounter; the farm reads and writes **its own folder** on those drives.
- ssh/rsync between lab PCs with the student's own key (already used by the farm for its workers).

## Requests
1. **Per-user permissions on the transfer drives.** At present every file is `root:root`, mode 777: any student can read, change or delete another student's data. Ask for per-user folders, or an NFS/ntfs mount option that applies ownership, or a group for farm users.
2. **A written retention policy for the transfer drives** (when they are cleared), so staged data is not lost during a render.
3. **Central scratch space with a per-user quota** (e.g. a project volume on the same storage system as home directories, with a quota of 1 TB or more). Today the best "central" option is one PC's local drive, which depends on that PC staying on.
4. **Network speed:** each PC has ~1 Gbit/s; a single staging host is shared by all workers reading it. Faster links, or guidance on rack/switch layout, would raise throughput for large caches.
5. **Keep user services alive after logout** (`loginctl enable-linger` or an equivalent policy) so a farm session survives logging out.
6. **USB storage policy:** confirm that mounting a student's own external drive on lab PCs is intended (it currently works through the standard desktop automounter for the logged-in user).

## What the software never does
Bypass authentication or firewalls, use administrator rights, mount remote shares by itself, touch other users' files, or delete outside its own managed folder.
