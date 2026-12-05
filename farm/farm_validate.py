"""Frame validation shared by the farm runners (pure stdlib, no Houdini needed)."""
import os

EXR_MAGIC = b"\x76\x2f\x31\x01"


def check_file(path, min_bytes=None):
    """Return None if the file looks like a finished frame, else a short reason."""
    if not os.path.isfile(path):
        return "missing"
    if min_bytes is None:
        min_bytes = 512 if path.lower().endswith(".exr") else 16
    size = os.path.getsize(path)
    if size < min_bytes:
        return f"only {size} bytes"
    if path.lower().endswith(".exr"):
        with open(path, "rb") as fh:
            if fh.read(4) != EXR_MAGIC:
                return "not a valid EXR header"
    return None


def validate(paths, min_bytes=None):
    """paths: {frame: path}. Returns [(frame, reason), ...] for every bad frame."""
    bad = []
    for frame, path in paths.items():
        why = check_file(path, min_bytes)
        if why:
            bad.append((frame, why))
    return bad
