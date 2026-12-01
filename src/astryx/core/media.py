"""The media store: every file that reaches the org (a channel's inbound attachment, an upload, a generated image) is
kept here, forever, at a key an object store takes as it is (MinIO later: the same key in one bucket).

    media/<source>/<yyyy>/<mm>/<dd>/<token>-<name>

<source> is who brought it: a channel (whatsapp, telegram, discord, fe-<frontend>), a surface (upload: the observatory
chat; cv/<handle>: a canvas viewer's own folder, which is also what that viewer may open), or a maker (imagegen). The
day (UTC) bounds every directory however many files a second arrive, and is the prefix a retention rule will name. The
token is random, never a timestamp: a guessable name lets whoever can make the server read a path enumerate other
people's files (steward #37433). A content-addressed file (the same bytes, one file) keys on its hash instead (by_hash).
Derived caches (.preview) sit beside the sources and are not part of the store. Files written before this layout stay
where they are: a message names its file by path, and the log is never rewritten."""
from __future__ import annotations

import re
import secrets
from datetime import datetime, timezone
from pathlib import Path

_SOURCE = re.compile(r"[a-z0-9_-]+(/[a-z0-9_-]+)*")


def place(root: Path, source: str, name: str = "", now: datetime | None = None) -> Path:
    """A new file's path under `root` for `source` (its directory made), named <token>-<name>, or <token><name> when
    the name is only an extension (".png"). The name is the sender's, so it is reduced to [A-Za-z0-9._-] and never a
    path."""
    if not _SOURCE.fullmatch(source):
        raise ValueError(f"not a media source: {source!r}")
    name = re.sub(r"[^A-Za-z0-9._-]", "_", Path(name).name)[-120:]
    d = Path(root) / source / (now or datetime.now(timezone.utc)).strftime("%Y/%m/%d")
    d.mkdir(parents=True, exist_ok=True)
    token = secrets.token_hex(12)
    return d / (f"{token}{name}" if not name or name.startswith(".") else f"{token}-{name}")


def by_hash(root: Path, source: str, sha: str, ext: str) -> Path:
    """The one path for these bytes under `source`: <source>/sha256/<sha[:2]>/<sha[:32]><ext> (directory made)."""
    if not _SOURCE.fullmatch(source) or not re.fullmatch(r"[0-9a-f]{32,64}", sha):
        raise ValueError(f"not a media source or hash: {source!r} {sha!r}")
    d = Path(root) / source / "sha256" / sha[:2]
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{sha[:32]}{ext}"


def display(name: str) -> str:
    """A stored file's name as a person reads it: the token (and an old flat file's cv-/tg-/dc- source prefix) off."""
    return re.sub(r"^(?:(?:cv|tg|dc)-(?:\d+|[0-9a-f]{24})-|[0-9a-f]{24}-)", "", name)
