"""What every bwrap sandbox of ours starts from: the host's own system folders, read-only.

A sandbox that wrote one distribution's layout down started nowhere else: `/lib64 -> usr/lib` is Arch's, and on Debian and
Ubuntu, where it is usr/lib64, no program in it found its loader (12-30: no hear() worker and no PDF there)."""
import os
from pathlib import Path

TOP = ("bin", "sbin", "lib", "lib32", "lib64", "libx32")


def system(root: Path = Path("/")) -> list[str]:
    """bwrap's arguments for /usr and the folders beside it, each as this host has it: a link into /usr, or a folder."""
    out = ["--ro-bind", str(root / "usr"), "/usr"]
    for d in TOP:
        p = root / d
        if p.is_symlink():
            out += ["--symlink", os.readlink(p), f"/{d}"]
        elif p.is_dir():
            out += ["--ro-bind", str(p), f"/{d}"]
    return out
