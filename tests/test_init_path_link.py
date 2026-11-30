#!/usr/bin/env python3
"""Oracle for `astryx` on PATH (plan-10224 S3): ~/.local/bin/astryx is this checkout's CLI, written only where nothing
else owns it, and `astryx <verb>` through it reaches the Python CLI (src/astryx/cli.py), never init.sh.

`ln -sf "$PWD/init.sh" ~/.local/bin/astryx` ran on every setup and replaced the pip console script with init.sh. The
blocks `# >>> path link` and `# >>> cli entry` (venv/bin/astryx, the launcher) are extracted and run with HOME pointed
at a temp dir, against each state the name can be in. Hermetic: no database, no network, never the real ~/.local/bin.
"""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
INIT = Path(os.environ.get("INIT_PATH_LINK_SRC") or (REPO / "init.sh"))
fails = []


def arm(name, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        fails.append(name)


def main():
    src = INIT.read_text()
    m = re.search(r"^# >>> path link.*?^# <<< path link$", src, re.S | re.M)
    e = re.search(r"^# >>> cli entry.*?^# <<< cli entry$", src, re.S | re.M)
    arm("init.sh carries the path-link and cli-entry blocks between their markers", bool(m and e))
    arm("setup reconciles the cli node (venv/bin/astryx) right after the deps", '"deps|interior" "cli|interior"' in src)
    if not (m and e):
        print("\nFAIL: init path link")
        return 1
    arm("setup calls _link_path, and no line outside the block links ~/.local/bin/astryx",
        "\n  _link_path\n" in src and not re.search(r'ln -s\w*[^\n]*\.local/bin/astryx', src.replace(m.group(0), "")))

    with tempfile.TemporaryDirectory() as td:
        t = Path(td)
        repo, home = t / "repo", t / "home"
        repo.mkdir()
        (repo / "init.sh").write_text("#!/bin/sh\n")
        binp = home / ".local" / "bin"
        link = binp / "astryx"

        def run(path=None):
            env = {"HOME": str(home), "PATH": path or f"{binp}:/usr/bin:/bin"}
            # own-env: init.sh's cli-entry (_CLI_MARK) and path-link blocks alone (readlink/ln/grep, no python)
            return subprocess.run(["bash", "-c", "say() { echo \"$*\"; }\n" + e.group(0) + "\n" + m.group(0)
                                   + "\n_link_path\n"], cwd=repo, env=env, capture_output=True, text=True, timeout=30)

        home.mkdir()
        r = run(path="/usr/bin:/bin")
        want = str(repo / "venv" / "bin" / "astryx")
        arm("no ~/.local/bin (a fresh box): it is made and linked", link.is_symlink() and os.readlink(link) == want,
            r.stdout + r.stderr)
        arm("~/.local/bin not on PATH: one line says how to add it", "isn't on your PATH" in r.stdout
            and 'export PATH="$HOME/.local/bin:$PATH"' in r.stdout, r.stdout)
        link.unlink()
        r = run()
        arm("on PATH: no PATH line", "PATH" not in r.stdout, r.stdout)
        arm("absent: linked to this checkout's CLI (venv/bin/astryx)", link.is_symlink() and os.readlink(link) == want,
            os.readlink(link) if link.is_symlink() else "no link")
        st = os.lstat(link).st_mtime_ns
        run()
        arm("already ours: left untouched", os.lstat(link).st_mtime_ns == st)
        link.unlink()
        os.symlink("/old/clone/init.sh", link)
        run()
        arm("a link to an init.sh (the link before the CLI was `astryx`) is re-pointed here", os.readlink(link) == want,
            os.readlink(link))
        old = t / "old" / "venv" / "bin"
        old.mkdir(parents=True)
        (old / "astryx").write_text(subprocess.run(["bash", "-c", e.group(0) + "\n_cli_entry\n"], cwd=t / "old",
                                                   capture_output=True, text=True).stdout)
        link.unlink()
        os.symlink(str(old / "astryx"), link)
        run()
        arm("a stale launcher of ANOTHER checkout (its marker line) is re-pointed here", os.readlink(link) == want,
            os.readlink(link))
        proj = t / "otherproject" / "venv" / "bin"
        proj.mkdir(parents=True)
        (proj / "astryx").write_text("#!/opt/py\nfrom astryx.cli import main\nmain()\n")   # a foreign pip install
        link.unlink()
        os.symlink(str(proj / "astryx"), link)
        run()
        arm("a FOREIGN */venv/bin/astryx (pip install in another project's venv) is never replaced",
            os.readlink(link) == str(proj / "astryx"), os.readlink(link))
        link.unlink()
        script = "#!/usr/bin/python3\nfrom astryx.cli import main\nmain()\n"
        link.write_text(script)
        r = run()
        arm("a regular file (the pip console script) is never replaced",
            not link.is_symlink() and link.read_text() == script and "linked" not in r.stdout, r.stdout)
        link.unlink()
        pipx = Path(link.parent.parent / "pipx" / "venvs" / "astryx" / "bin" / "astryx")   # a live pipx console script
        pipx.parent.mkdir(parents=True, exist_ok=True)
        pipx.write_text(script)
        os.symlink(pipx, link)
        run()
        arm("a link to something this script didn't write (pipx) is never replaced",
            os.readlink(link) == str(pipx), os.readlink(link))
        link.unlink()
        os.symlink(link.parent.parent / "gone" / "venv" / "bin" / "astryx", link)   # a deleted checkout's launcher
        run()
        arm("a dead link (its target is gone: nobody's live command) is re-pointed to this checkout",
            os.readlink(link).endswith("/venv/bin/astryx") and Path(os.readlink(link)).parent.parent.parent != link.parent.parent / "gone",
            os.readlink(link))

        # the launcher: `astryx <verb>` through the PATH link runs the CLI (the root shim astryx.py), with the args
        (repo / "venv" / "bin").mkdir(parents=True)
        py = repo / "venv" / "bin" / "python"
        py.write_text('#!/bin/sh\necho "PY $*"\n')
        py.chmod(0o755)

        def entry(fn):
            return subprocess.run(["bash", "-c", e.group(0) + f"\n{fn}\n"], cwd=repo, capture_output=True, text=True,
                                  timeout=30)
        arm("cli node RED before the launcher exists", entry("_chk_cli").returncode != 0)
        entry("_act_cli")
        arm("cli node GREEN after its act (idempotent: a re-run acts on nothing)", entry("_chk_cli").returncode == 0)
        link.unlink()
        os.symlink(want, link)
        r = subprocess.run([str(link), "status", "--home", "a b"], cwd=t, capture_output=True, text=True, timeout=30)
        arm("`astryx status` through the PATH link reaches the CLI (astryx.py), args intact, never init.sh",
            r.stdout.strip() == f"PY {repo / 'astryx.py'} status --home a b" and "init.sh" not in r.stdout,
            r.stdout + r.stderr)
        (repo / "venv" / "bin" / "astryx").write_text("#!/bin/sh\nexec ./init.sh \"$@\"\n")
        arm("a launcher that drifted (an old checkout's) reads RED, so setup rewrites it", entry("_chk_cli").returncode != 0)
    print(f"\n{'FAIL' if fails else 'ALL PASS'}: init path link ({len(fails)} failing)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
