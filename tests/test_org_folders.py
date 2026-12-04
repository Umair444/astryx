#!/usr/bin/env python3
"""plan-12849, the launch switch's other hostile arm (docs/design/public-astryx.md): ONE org's Linux user can't reach
ANOTHER org's folders. Two throwaway org users on a scratch tree laid out as the cog's (orgs/<key>, arun's
workspaces/<key> and homes/<key>), each granted by devtools/cog/astryx-org's OWN grant() (the script, sourced, with
its paths pointed at the scratch tree and its service user at the invoking user); then, as org A's user:

  F1 control       A reads its own .env, and writes in its own workspace (a red F2 means something only if F1 is green)
  F2 B's secrets   A can't read B's .env, list B's HOME, or read B's harness home
  F3 B's later     a file B's service writes AFTER the grant (the default ACL's case) is unreadable to A
  F4 write         A can't create a file in B's workspace or HOME
Red here = the public cog launches in approval mode. Needs passwordless sudo (it makes and removes two system users
and a group); exit 77 without it. Exit 0 · 1 · 77.
"""
import getpass
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TOOL = REPO / "devtools" / "cog" / "astryx-org"
TAG = f"t{os.getpid() % 100000}"
GROUP = f"axorgs-{TAG}"
KEYS = {"A": f"u9{TAG[1:]}1-hosta", "B": f"u9{TAG[1:]}2-hostb"}
USER = {k: f"ax-{v}" for k, v in KEYS.items()}
fails = []


def check(name, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        fails.append(name)


def root(*argv, inp=None) -> subprocess.CompletedProcess:
    return subprocess.run(["sudo", "-n", *argv], input=inp, capture_output=True, text=True, timeout=60)


def as_org(who: str, script: str) -> bool:
    """True if `script` (sh) succeeds as org `who`'s user."""
    return root("-u", USER[who], "sh", "-c", script).returncode == 0


def main() -> int:
    if shutil.which("setfacl") is None or subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode != 0:
        print("SKIP: needs setfacl and passwordless sudo")
        return 77
    me = getpass.getuser()
    tree = Path(tempfile.mkdtemp(prefix="axfolders-", dir="/var/tmp"))
    orgs, arun = tree / "orgs", tree / "arun"
    made = []
    try:
        r = root("groupadd", "--system", GROUP)
        if r.returncode:
            print(f"SKIP: groupadd refused ({r.stderr.strip()})")
            return 77
        made.append(("group", GROUP))
        for k in KEYS:
            r = root("useradd", "--system", "--user-group", "--no-create-home", "--home-dir", str(orgs / KEYS[k]),
                     "--shell", "/usr/sbin/nologin", "-G", GROUP, USER[k])
            if r.returncode:
                check(f"useradd {USER[k]}", False, r.stderr.strip())
                return 1
            made.append(("user", USER[k]))
        # the tree as the cog has it: the service user owns every org folder (mode 700, .env 600); the parents let the
        # org group pass through (shared_access's part, on the cog's own parents)
        for k, key in KEYS.items():
            for d in (orgs / key, arun / "workspaces" / key, arun / "homes" / key):
                d.mkdir(parents=True, mode=0o700)
            (orgs / key / ".env").write_text(f"SECRET_{k}=1\n")
            os.chmod(orgs / key / ".env", 0o600)
            (arun / "homes" / key / "credentials.json").write_text("{}")
        for d in (tree, orgs, arun, arun / "workspaces", arun / "homes"):
            r = root("setfacl", "-m", f"g:{GROUP}:x", str(d))
            if r.returncode:
                print(f"SKIP: this filesystem takes no ACLs ({r.stderr.strip()})")
                return 77
        drive = (f'. "{TOOL}"; ORGS="{orgs}"; ARUN_SRV="{arun}"; SVC="{me}"; ORG_GROUP="{GROUP}"; '
                 f'org_user() {{ echo "ax-$1"; }}; grant "$1"')
        for k, key in KEYS.items():
            r = root("bash", "-c", drive, "grant", key)
            check(f"astryx-org grant() for {k}", r.returncode == 0, r.stderr.strip()[-300:])
        later = orgs / KEYS["B"] / "var"
        later.mkdir()
        (later / "notes.md").write_text("B's later file\n")
        a, b = KEYS["A"], KEYS["B"]

        print("F1 control")
        check("A reads its own .env", as_org("A", f'cat "{orgs / a / ".env"}" >/dev/null'))
        check("A writes in its own workspace", as_org("A", f'touch "{arun / "workspaces" / a / "x"}"'))

        print("F2 B's secrets")
        check("A can't read B's .env", not as_org("A", f'cat "{orgs / b / ".env"}"'))
        check("A can't list B's HOME", not as_org("A", f'ls "{orgs / b}"'))
        check("A can't read B's harness home", not as_org("A", f'cat "{arun / "homes" / b / "credentials.json"}"'))

        print("F3 B's later file")
        check("A can't read a file B's service wrote after the grant", not as_org("A", f'cat "{later / "notes.md"}"'))
        check("control: B reads it (the default ACL gave it B)", as_org("B", f'cat "{later / "notes.md"}" >/dev/null'))

        print("F4 write")
        check("A can't create a file in B's workspace", not as_org("A", f'touch "{arun / "workspaces" / b / "y"}"'))
        check("A can't create a file in B's HOME", not as_org("A", f'touch "{orgs / b / "y"}"'))
    finally:
        root("rm", "-rf", str(tree))
        for kind, name in reversed(made):
            root("userdel" if kind == "user" else "groupdel", name)
    print(f"\n{'FAILED (' + str(len(fails)) + ')' if fails else 'every folder wall holds'}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
