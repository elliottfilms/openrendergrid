"""A lab machine vouches for ITS OWN ssh identity when you sign in on it.

All lab machines share your home folder, so ~/.ssh/known_hosts is one file for all of them. When you log in on a machine, that machine adds its
own public host keys (read from /etc/ssh on that same machine, which is the authoritative source) under its names and addresses. Other machines
can then ssh to it without the "are you sure?" question, and without ever accepting a key from the network on trust.

* Nothing is accepted from the network: the key is read locally, so a machine can only vouch for itself.
* If the machine's key changed (re-imaged), the old entry for its own name is replaced; that is the one case where an entry is removed.
* Writes go through a lock folder (mkdir is atomic on NFS) and an atomic rename, so 26 machines logging in at once cannot corrupt the file.
"""
import os, re, sys, glob, time, socket, subprocess

SSH_DIR = os.path.expanduser("~/.ssh")


def local_names():
    """This machine's short name and, if it has one, its full name. (Addresses are left out on purpose: DHCP re-uses them for other machines.)"""
    short = socket.gethostname().split(".")[0]
    names = [short]
    try:
        fq = socket.getfqdn()
        if fq.split(".")[0] == short and fq != short: names.append(fq)
    except OSError: pass
    return names


def host_keys(keys_dir="/etc/ssh"):
    out = []
    for f in sorted(glob.glob(os.path.join(keys_dir, "ssh_host_*_key.pub"))):
        try: parts = open(f).read().split()
        except OSError: continue
        if len(parts) >= 2 and parts[0].startswith(("ssh-", "ecdsa-")): out.append((parts[0], parts[1]))
    return out


class _Lock:
    def __init__(self, path): self.p = path
    def __enter__(self):
        for _ in range(200):
            try: os.mkdir(self.p); return self
            except FileExistsError:
                try:
                    if time.time() - os.path.getmtime(self.p) > 120: os.rmdir(self.p)                 # a crashed writer
                except OSError: pass
                time.sleep(0.05)
        raise TimeoutError("known_hosts is busy")
    def __exit__(self, *a):
        try: os.rmdir(self.p)
        except OSError: pass


def _hosts_of(line):
    return line.split()[0].split(",") if line.strip() and not line.startswith("#") else []


def trust_self(known_hosts=None, keys_dir="/etc/ssh", names=None):
    """Make known_hosts contain exactly this machine's own host keys under its own names.
    Returns 'added', 'replaced' (its old entries differed, for example after a re-image), 'unchanged' or 'no-keys'."""
    kh = known_hosts or os.path.join(SSH_DIR, "known_hosts")
    names = list(names) if names is not None else local_names()
    keys = host_keys(keys_dir)
    if not keys or not names: return "no-keys"
    short = names[0]; want = set(keys); label = ",".join(names)
    try: lines = open(kh).read().splitlines()
    except FileNotFoundError: lines = []
    ours = [l for l in lines if short in _hosts_of(l)]
    have = {(p[1], p[2]) for p in (l.split() for l in ours) if len(p) >= 3}
    if ours and have == want and all(_hosts_of(l) == names for l in ours): return "unchanged"
    os.makedirs(os.path.dirname(kh), exist_ok=True)
    with _Lock(os.path.join(os.path.dirname(kh), ".known_hosts.farm-lock")):
        try: cur = open(kh).read().splitlines()                                   # re-read under the lock: another machine may have written meanwhile
        except FileNotFoundError: cur = []
        keep = [l for l in cur if short not in _hosts_of(l)]                      # only THIS machine's own entries are ever dropped
        tmp = f"{kh}.tmp{os.getpid()}"
        with open(tmp, "w") as f:
            f.write("\n".join(keep + [f"{label} {t} {k}" for t, k in sorted(keys)]) + "\n"); f.flush(); os.fsync(f.fileno())
        os.chmod(tmp, 0o600); os.replace(tmp, kh)
    return "replaced" if ours else "added"


if __name__ == "__main__":
    r = trust_self(); print(f"ssh host keys of this machine: {r}")
