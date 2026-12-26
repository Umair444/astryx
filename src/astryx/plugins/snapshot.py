"""astryx · plugins · snapshot: what the backup keeps of the installed plugins, and the proof that it comes back.

  python -m astryx.plugins.snapshot take DEST     DEST/plugins: installed.json, and each plugin's secrets.json and data/
  python -m astryx.plugins.snapshot verify TGZ    a state artifact's plugins/, unpacked to a scratch folder and opened

scripts/backup.sh stages `take` into its state artifact; scripts/restore_verify.sh runs `verify` on it weekly.

  - No plugin is named: the folders under store.root() are the list, so an uninstalled plugin's kept data is in it too.
  - A plugin runs while it is copied, so an SQLite file goes through SQLite's own backup, never a file copy.
  - What can't be read is named as missing, and the rest is kept: one plugin's broken file never costs the org its backup.
  - data/cache is what the plugin can fetch again: not kept, and its size is said each time. Bulk anywhere else is kept.
  - A link is kept as a link and never followed: what a plugin points at is not its data.
  - A COPY NEVER GOES ONLINE BY ITSELF. It is written without the owner's acceptance, and a plugin has no network until it
    is accepted (runtime.networked): a restored one can't join its service beside the live one before he says so.

What verify proves: the databases open whole, with the tables the live ones have. Not that a session (a WhatsApp link) still
holds: only its server can say, and asking with a second client can end the first."""
from __future__ import annotations

import os
import shutil
import sqlite3
import stat
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from urllib.parse import quote

from . import runtime, store

MAGIC = b"SQLite format 3\0"
SIDE = ("-wal", "-shm", "-journal")            # an SQLite file's own companions: its backup already holds what they do


def _is_db(p: Path) -> bool:
    try:
        with open(p, "rb") as f:
            return f.read(len(MAGIC)) == MAGIC
    except FileNotFoundError:
        return False


def _open(p: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{quote(str(p))}?mode=ro", uri=True, timeout=30)


def _copy_db(src: Path, dst: Path) -> None:
    a, b = _open(src), sqlite3.connect(dst)
    try:
        a.backup(b)
    finally:
        a.close()
        b.close()


def _size(d: Path) -> int:
    return sum(p.lstat().st_size for p in d.rglob("*") if not p.is_dir())


def _copy_tree(src: Path, dst: Path, skip: Path, bad: list[Path]) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for p in sorted(src.iterdir()):
        to = dst / p.name
        try:
            mode = p.lstat().st_mode
            if p == skip:
                continue
            if stat.S_ISLNK(mode):
                to.symlink_to(os.readlink(p))
            elif stat.S_ISDIR(mode):
                _copy_tree(p, to, skip, bad)
            elif not stat.S_ISREG(mode):
                continue                                         # a socket or a pipe holds nothing
            elif _is_db(p):
                _copy_db(p, to)
            elif not (p.name.endswith(SIDE) and _is_db(p.with_name(p.name.rsplit("-", 1)[0]))):
                shutil.copy2(p, to, follow_symlinks=False)
        except FileNotFoundError:
            continue                                             # gone since the folder was listed: a running plugin's own act
        except (OSError, sqlite3.Error):
            bad.append(p)
            if not to.is_dir():
                to.unlink(missing_ok=True)                       # never half a file


def take(dest: Path, base: Path | None = None) -> tuple[list[str], list[str]]:
    """(notes, missing): DEST/plugins written; what was left out, and what should have been there and isn't."""
    b, out, notes, missing = base or store.root(), dest / "plugins", [], []
    kept = store._file(b)
    rows = store.read(b)
    store._write(out / "installed.json", {**kept, "plugins": [{k: v for k, v in r.items() if k != "accepted"} for r in rows]}, 0o600)
    here = {d.name for d in b.iterdir() if d.is_dir() and not d.is_symlink()}
    for pid in sorted(here | {r["id"] for r in rows}):
        data = runtime.data_dir(pid, b)
        if data.is_dir():
            cache = data / "cache"
            bad: list[Path] = []
            _copy_tree(data, out / pid / "data", cache, bad)
            missing += [f"plugins/{p.relative_to(b)}" for p in bad]
            if cache.is_dir() and (n := _size(cache)):
                notes.append(f"{pid}: data/cache not kept ({n // 1_000_000} MB it can fetch again)")
        elif store.get(pid, b):
            missing.append(f"plugins/{pid}/data")
        sec = b / pid / "secrets.json"
        if sec.is_file():
            store._write(out / pid / "secrets.json", store.secrets(pid, b), 0o600)
        elif store.get(pid, b):
            missing.append(f"plugins/{pid}/secrets.json")
    return notes, missing


def _tables(p: Path) -> set[str]:
    c = _open(p)
    try:
        return {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    finally:
        c.close()


def _whole(p: Path) -> str:
    c = _open(p)
    try:
        return c.execute("PRAGMA integrity_check").fetchone()[0]
    except sqlite3.DatabaseError as e:
        return type(e).__name__
    finally:
        c.close()


def verify(tgz: Path, base: Path | None = None) -> tuple[list[str], list[str]]:
    """(proven, wrong) for a state artifact's plugins/, against the live ones."""
    b, proven, wrong = base or store.root(), [], []
    made = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(tgz.stat().st_mtime))
    live = [r for r in store.read(b) if str(r.get("installed") or "") < made]          # one installed since is no loss
    with tempfile.TemporaryDirectory(dir=tgz.parent, prefix=".plugins-verify-") as t:
        with tarfile.open(tgz) as a:
            a.extractall(t, [m for m in a if m.name.split("/", 1)[0] == "plugins"], filter="tar")
        got = Path(t) / "plugins"
        back = {r["id"]: r for r in store.read(got)}
        for r in live:
            pid = r["id"]
            if pid not in back:
                wrong.append(f"{pid}: installed, and not in this backup")
                continue
            if "accepted" in back[pid]:                              # on or off: one switched on later must ask him again
                wrong.append(f"{pid}: the copy still carries the owner's acceptance: restored, it could go online without him")
            if store.token_of(pid, b) and not store.token_of(pid, got):
                wrong.append(f"{pid}: its token is not in this backup")
            data, kept = runtime.data_dir(pid, b), runtime.data_dir(pid, got)
            dbs = [p for p in sorted(data.rglob("*")) if (data / "cache") not in p.parents and p.is_file()
                   and not p.is_symlink() and _is_db(p)]
            for p in dbs:
                rel = p.relative_to(data)
                if not (kept / rel).is_file():
                    wrong.append(f"{pid}: {rel} is not in this backup")
                elif (said := _whole(kept / rel)) != "ok":
                    wrong.append(f"{pid}: {rel} does not open whole ({said[:80]})")
                elif lost := _tables(p) - _tables(kept / rel):
                    wrong.append(f"{pid}: {rel} lacks {len(lost)} table(s) the live one has (made since, or lost)")
                else:
                    proven.append(f"{pid}: {rel} opens whole, with every table")
    return proven, wrong


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] not in ("take", "verify"):
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    if argv[0] == "take":
        said, bad = take(Path(argv[1]))
        bad = [f"MISSING {x}" for x in bad]
    else:
        said, bad = verify(Path(argv[1]))
    for x in said:
        print(x)
    for x in bad:
        print(x, file=sys.stderr)
    return 3 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
