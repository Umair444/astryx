"""The live SHIMS of the shipped triggers, ONE source (plan-10224 add-org-parity): the text init.sh writes into a
one-org checkout's triggers/seed/ and devtools/cog_add_org.py writes into a cog org's HOME/triggers/seed/. Each shim
only imports its tracked module (one writer of the logic); the text is the installer's, byte for byte as init.sh's
heredocs were (init.sh at 788825e).

    python -m astryx.pulse.shipped_triggers.shims write <shim> <dir>    # writes <dir>/<shim>.py; exit 0, or 2 unknown
    python -m astryx.pulse.shipped_triggers.shims names <shim>          # the trigger names it registers, one per line

NAMES: the trigger names each shim's import registers (trigger_names' model: `from M import a` registers ALL of M's
triggers), the names an installer's deferential check asks about: if ANY is installed, the shim stands down.
"""
from __future__ import annotations
# shipped-optional: not a trigger, the shims' TEXT (one source for init.sh and cog_add_org)

import sys
from pathlib import Path

SHIMS: dict[str, str] = {
    'context_compact': '''"""Live install of the shipped context-compact trigger. The logic lives TRACKED in
src/astryx/pulse/shipped_triggers/context_compact.py (one writer; this shim only deploys it).
Installed by init.sh at founding; the org may replace it with an agent-authored one.
To retire it: `trigger action=retire name=context_compact` (a tombstone the pulse honours). Deleting this file
does NOT retire it: init.sh would install it again."""
from astryx.pulse.shipped_triggers.context_compact import context_compact  # noqa: F401
''',
    'pr_review': '''"""Live install of the shipped pr-review trigger (one writer:
src/astryx/pulse/shipped_triggers/pr_review.py). Reviewer seat at founding is the seed; move this
file to the immune-system agent (steward) once one exists — proposer and reviewer must
never be the same mind. To retire it: `trigger action=retire name=pr_review` (a tombstone the pulse honours).
Deleting this file does NOT retire it: init.sh would install it again."""
from astryx.pulse.shipped_triggers.pr_review import pr_review  # noqa: F401
''',
    'phone_resume_sweep': '''"""Live install of the shipped phone resume sweep (one writer: src/astryx/pulse/shipped_triggers/phone_resume_sweep.py).
Installed by init.sh where ANDROID_ENABLED=1; move it to another agent if one should own the alarm."""
from astryx.pulse.shipped_triggers.phone_resume_sweep import phone_resume_sweep  # noqa: F401
''',
    'windows_idle_stop': '''"""Live install of the shipped Windows idle stop (one writer: src/astryx/pulse/shipped_triggers/windows_idle_stop.py).
Installed by init.sh where a Windows container exists; move it to another agent if one should own it."""
from astryx.pulse.shipped_triggers.windows_idle_stop import windows_idle_stop  # noqa: F401
''',
    'agent_heal': '''"""Live install of the shipped agent heal (one writer: src/astryx/pulse/shipped_triggers/agent_heal.py). To retire it:
`trigger action=retire name=agent_heal` (a tombstone the pulse honours). Deleting this file does NOT retire it: init.sh would reinstall."""
from astryx.pulse.shipped_triggers.agent_heal import agent_heal  # noqa: F401
''',
    'upstream_prs': '''"""Live install of the shipped upstream PR watch (one writer: src/astryx/pulse/shipped_triggers/upstream_prs.py). To retire it:
`trigger action=retire name=upstream_prs` (a tombstone the pulse honours). Deleting this file does NOT retire it: init.sh would reinstall."""
from astryx.pulse.shipped_triggers.upstream_prs import upstream_prs  # noqa: F401
''',
    'org_backup': '''"""Live install of the shipped org backup (one writer: src/astryx/pulse/shipped_triggers/org_backup.py): the daily
dump and the weekly restore-verify of THIS org (its database, its HOME's backups/). Installed by
init.sh (one org) and devtools/cog_add_org.py (a cog org) into the seed. To retire it: `trigger action=retire name=run_backup` and `the trigger tool's retire
run_restore_verify` (tombstones the pulse honours). Deleting this file does NOT retire it: the reconcile would
reinstall."""
from astryx.pulse.shipped_triggers.org_backup import run_backup, run_restore_verify  # noqa: F401
''',
    'usage_idle': '''"""Live install of the shipped idle usage reading (one writer: src/astryx/pulse/shipped_triggers/usage_idle.py): reads each
login's limits when no turn has, and says when no reading has landed in 3 h. To retire it:
`trigger action=retire name=usage_idle` (a tombstone the pulse honours). Deleting this file does NOT retire it: init.sh would reinstall."""
from astryx.pulse.shipped_triggers.usage_idle import usage_idle  # noqa: F401
''',
    'connection_sweep': '''"""Live install of the shipped connection sweep (one writer: src/astryx/pulse/shipped_triggers/connection_sweep.py): ends
an agent's connection (connect) when no one has written for its idle time and tells the agent. To retire it:
`trigger action=retire name=connection_sweep` (a tombstone the pulse honours). Deleting this file does NOT retire it: init.sh would reinstall."""
from astryx.pulse.shipped_triggers.connection_sweep import connection_sweep  # noqa: F401
''',
    'influence_nightly': '''"""Live install of the shipped influence nightly (one writer: src/astryx/pulse/shipped_triggers/influence_nightly.py): keeps
the influence graph computed so the floor's influence view has something to draw. To retire it:
`trigger action=retire name=influence_nightly` (a tombstone the pulse honours). Deleting this file does NOT retire it: init.sh would reinstall."""
from astryx.pulse.shipped_triggers.influence_nightly import influence_nightly  # noqa: F401
''',
    'late_failure_notice': '''"""Live install of the shipped late failure notice (one writer: src/astryx/pulse/shipped_triggers/late_failure_notice.py): tells
an agent when a message it sent failed after its send stopped waiting. To retire it:
`trigger action=retire name=late_failure_notice` (a tombstone the pulse honours). Deleting this file does NOT retire it: init.sh would reinstall."""
from astryx.pulse.shipped_triggers.late_failure_notice import late_failure_notice  # noqa: F401
''',
    'disk_filling': '''"""Live install of the shipped disk watch (one writer: src/astryx/pulse/shipped_triggers/disk_filling.py): says the disk is filling while there is still
room to say it. To retire it:
`trigger action=retire name=disk_filling` (a tombstone the pulse honours). Deleting this file does NOT retire it: init.sh would reinstall."""
from astryx.pulse.shipped_triggers.disk_filling import disk_filling  # noqa: F401
''',
    'timers_failing': '''"""Live install of the shipped timer watch (one writer: src/astryx/pulse/shipped_triggers/timers_failing.py): names an enabled systemd timer that
stopped doing its work. To retire it:
`trigger action=retire name=timers_failing` (a tombstone the pulse honours). Deleting this file does NOT retire it: init.sh would reinstall."""
from astryx.pulse.shipped_triggers.timers_failing import timers_failing  # noqa: F401
''',
    'channel_unlinked': '''"""Live install of the shipped channel watch (one writer: src/astryx/pulse/shipped_triggers/channel_unlinked.py): tells the owner, on his other
channels, when a channel's plugin is signed out. To retire it:
`trigger action=retire name=channel_unlinked` (a tombstone the pulse honours). Deleting this file does NOT retire it: init.sh would reinstall."""
from astryx.pulse.shipped_triggers.channel_unlinked import channel_unlinked  # noqa: F401
''',
    'channel_parity': '''"""Live install of the shipped channel parity (one writer: src/astryx/pulse/shipped_triggers/channel_parity.py): names a message lost
between a channel's platform and the wire, either way. To retire it:
`trigger action=retire name=channel_parity` (a tombstone the pulse honours). Deleting this file does NOT retire it: init.sh would reinstall."""
from astryx.pulse.shipped_triggers.channel_parity import channel_parity  # noqa: F401
''',
    'plugin_unexplained': '''"""Live install of the shipped plugin watch (one writer: src/astryx/pulse/shipped_triggers/plugin_unexplained.py): names a plugin call
nothing explains. To retire it:
`trigger action=retire name=plugin_unexplained` (a tombstone the pulse honours). Deleting this file does NOT retire it: init.sh would reinstall."""
from astryx.pulse.shipped_triggers.plugin_unexplained import plugin_unexplained  # noqa: F401
''',
    'login_ending': '''"""Live install of the shipped login watch (one writer: src/astryx/pulse/shipped_triggers/login_ending.py): tells the owner before
the Claude login his agents run on ends, and when it has. To retire it:
`trigger action=retire name=login_ending` (a tombstone the pulse honours). Deleting this file does NOT retire it: init.sh would reinstall."""
from astryx.pulse.shipped_triggers.login_ending import login_ending  # noqa: F401
''',
}

NAMES: dict[str, tuple[str, ...]] = {
    'context_compact': ('context_compact',),
    'pr_review': ('pr_review',),
    'phone_resume_sweep': ('phone_resume_sweep',),
    'windows_idle_stop': ('windows_idle_stop',),
    'agent_heal': ('agent_heal',),
    'upstream_prs': ('upstream_prs',),
    'org_backup': ('run_backup', 'run_restore_verify'),
    'influence_nightly': ('influence_nightly',),
    'usage_idle': ('usage_idle',),
    'connection_sweep': ('connection_sweep',),
    'late_failure_notice': ('late_failure_notice',),
    'disk_filling': ('disk_filling',),
    'timers_failing': ('timers_failing',),
    'channel_unlinked': ('channel_unlinked',),
    'channel_parity': ('channel_parity',),
    'plugin_unexplained': ('plugin_unexplained',),
    'login_ending': ('login_ending',),
}


def write(shim: str, d: Path) -> Path:
    p = Path(d) / f"{shim}.py"
    p.write_text(SHIMS[shim])
    return p


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[0] in ("write", "names") and argv[1] in SHIMS:
        if argv[0] == "names":
            print("\n".join(NAMES[argv[1]]))
            return 0
        if len(argv) == 3:
            write(argv[1], Path(argv[2]))
            return 0
    print(f"usage: shims write <shim> <dir> | shims names <shim>  (shims: {', '.join(SHIMS)})", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
