"""The media store's layout (src/astryx/core/media.py): media/<source>/<yyyy>/<mm>/<dd>/<token>-<name>, the sender's
name never a path, a content hash one file, and the display rule that reads a stored name back."""
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from astryx.core import media  # noqa: E402

fails = 0


def arm(name, ok, detail=""):
    global fails
    print(("  ok   " if ok else "  FAIL ") + name + ("" if ok else f": {detail}"))
    fails += not ok


root = Path(tempfile.mkdtemp())
day = datetime(2026, 11, 30, 23, 59, tzinfo=timezone.utc)
p = media.place(root, "telegram", "photo.jpg", now=day)
arm("a channel's file lands under <source>/<yyyy>/<mm>/<dd>/ with a 24-hex token",
    p.parent == root / "telegram/2026/11/30" and p.parent.is_dir() and re.fullmatch(r"[0-9a-f]{24}-photo\.jpg", p.name), p)
arm("two files of one name never collide", media.place(root, "telegram", "photo.jpg", now=day) != p)
e = media.place(root, "upload", ".png", now=day)
arm("an extension-only name is <token><ext>", re.fullmatch(r"[0-9a-f]{24}\.png", e.name), e.name)
v = media.place(root, "cv/owner", "../../.env", now=day)
arm("the sender's name is never a path", v.parent == root / "cv/owner/2026/11/30" and re.fullmatch(r"[0-9a-f]{24}\.env", v.name), v)
arm("a name is reduced to [A-Za-z0-9._-]", media.place(root, "discord", "my file (1).pdf").name.endswith("-my_file__1_.pdf"))
for bad in ("../x", "/abs", "Up", "a//b", ""):
    try:
        media.place(root, bad, "x")
        arm(f"source {bad!r} is refused", False, "accepted")
    except ValueError:
        arm(f"source {bad!r} is refused", True)
sha = "ab" + "0" * 62
h = media.by_hash(root, "upload", sha, ".md")
arm("a content hash is one path: <source>/sha256/<2>/<32><ext>",
    h == root / "upload/sha256/ab" / (sha[:32] + ".md") and h == media.by_hash(root, "upload", sha, ".md"), h)
arm("display drops the token", media.display(p.name) == "photo.jpg", media.display(p.name))
arm("display drops an old flat file's prefix", media.display("tg-" + "0" * 24 + "-photo.jpg") == "photo.jpg")
arm("display keeps a name with no token", media.display("report.pdf") == "report.pdf")
print(f"{'PASS' if not fails else 'FAIL'}: media store ({fails} failing)")
sys.exit(1 if fails else 0)
