#!/usr/bin/env python3
"""Oracle for the 3499 economy-integrity CORE — funded_by ATTRIBUTION (naming, NOT prevention).

The economy's W is born when goals.done_at is stamped (econ.py). 3499's buildable-now core does
NOT try to PREVENT a forged stamp (a genesis superuser forges any in-DB gate — ratified
DO-NOT-BUILD); it makes the funding of each W-mint ATTRIBUTABLE and labels the boundary honestly.

This proves, on a throwaway postgres (never the org's own):
  MIGRATION   · schema.sql adds goals.funded_by + the funded_by_watermark, and is IDEMPOTENT
                (re-applying it never errors, never moves the watermark, never dups the column).
  WATERMARK   · the legacy sentinel is max(goals.id) at migration → on a FRESH clone (empty
                goals) it is 0 (nothing is legacy); it separates legacy-NULL from new-unfunded.
  W-BIRTH     · the →done/shipped transition STILL stamps done_at — the funder-naming must not
                break the mint (this is seed's live-probe invariant, proven hermetically here).
  NAMING      · RETIRED at goal 4227 S3 (no budgets): a goal closed with no funder is no longer
                stamped '(unfunded)' — funded_by is frozen read-only (tests/test_goal_budget_frozen.py).
                A funder already recorded is v1 history and is kept, unrevised. All still stamp done_at.
  NOT-PREVENTION · the trigger never REJECTS a transition (a superuser is unstoppable here) — a
                direct done_at write and an unfunded ship both succeed; the goal is NAMED, not
                blocked. The honesty is in the label, checked by test_funded_by_labeling parity.

Throwaway DB only (role must CREATE DATABASE, else SKIP 77). Run by check.sh; RED-first against
the pre-migration schema (funded_by absent), GREEN after.
"""
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
from astryx.security.sqlguard.estate import gate  # noqa: E402
gate("test_funded_by", REPO, deps=("psycopg",), env=False)      # the admin DSN may come by env (fixture.live_dsn)
import psycopg  # noqa: E402

from astryx.security.sqlguard.fixture import FixtureUnavailable, fixture_db  # noqa: E402

SCHEMA_SQL = (REPO / "src" / "astryx" / "sql" / "schema.sql").read_text()
fails: list[str] = []


def want(label, cond):
    print(f"  {'ok  ' if cond else 'FAIL'} {label}")
    if not cond:
        fails.append(label)


def col_exists(conn, table, col):
    return conn.execute(
        "SELECT 1 FROM information_schema.columns WHERE table_name=%s AND column_name=%s",
        (table, col)).fetchone() is not None


def ship(conn, gid):
    """Transition a goal to done (the W-birth path) and return (done_at, funded_by)."""
    conn.execute("UPDATE goals SET state='done' WHERE id=%s", (gid,))
    return conn.execute("SELECT done_at, funded_by FROM goals WHERE id=%s", (gid,)).fetchone()


def main(fx):
    with psycopg.connect(fx["dsn"], autocommit=True, connect_timeout=5) as conn:
        want("MIGRATION: goals.funded_by column exists", col_exists(conn, "goals", "funded_by"))
        wm_rows = conn.execute("SELECT count(*), coalesce(max(legacy_max_id),-1) FROM funded_by_watermark").fetchone()
        want("WATERMARK: exactly one watermark row after double-apply", wm_rows[0] == 1)
        want("WATERMARK: fresh clone (empty goals) → watermark 0 (nothing legacy)", wm_rows[1] == 0)

        # ── NAMING + W-BIRTH: control the watermark, straddle it with legacy & new goals ──
        # simulate a populated migration: watermark = 100, so id<=100 is legacy, id>100 is new.
        conn.execute("UPDATE funded_by_watermark SET legacy_max_id = 100")

        def mkgoal(gid, funder=None):
            # v1 HISTORY rows (a budget, maybe a funder): seeded with the S3 freeze off, the way
            # the live table already holds them; the freeze is back on before anything is tested.
            conn.execute("ALTER TABLE goals DISABLE TRIGGER goals_budget_frozen")
            conn.execute("INSERT INTO goals (id,title,owner,state,budget_tokens,funded_by) "
                         "VALUES (%s,%s,'forge','active',1000,%s)", (gid, f"g{gid}", funder))
            conn.execute("ALTER TABLE goals ENABLE TRIGGER goals_budget_frozen")

        mkgoal(50)                 # LEGACY (<=100), no funder
        mkgoal(150)                # NEW (>100), no funder
        mkgoal(160, "steward")     # NEW (>100), funded

        d50, f50 = ship(conn, 50)
        d150, f150 = ship(conn, 150)
        d160, f160 = ship(conn, 160)

        want("W-BIRTH: legacy goal ship stamps done_at", d50 is not None)
        want("W-BIRTH: new-unfunded goal ship stamps done_at", d150 is not None)
        want("W-BIRTH: funded goal ship stamps done_at", d160 is not None)
        want("NAMING: LEGACY goal (id<=watermark) stays NULL, not revised", f50 is None)
        want("NAMING RETIRED (4227 S3): a NEW unfunded goal is NOT stamped '(unfunded)'", f150 is None)
        want("NAMING: a funder already recorded (v1 history) is kept", f160 == "steward")

        # ── NOT-PREVENTION: the trigger names, it never REJECTS the transition ──
        mkgoal(170)
        raised = False
        try:
            ship(conn, 170)
        except Exception:                                          # noqa: BLE001
            raised = True
        want("NOT-PREVENTION: an unfunded ship is NAMED, never blocked", not raised)
        # a direct done_at write (the second forgeable path) is not prevented either
        mkgoal(200)
        blocked = False
        try:
            conn.execute("UPDATE goals SET done_at=now() WHERE id=200")
        except Exception:                                          # noqa: BLE001
            blocked = True
        want("NOT-PREVENTION: a direct done_at write still succeeds (attribution, not a gate)", not blocked)


try:
    # schema.sql TWICE on an empty database (a fresh clone, then its re-apply), by the one applier: extra= runs after it
    with fixture_db(extra=(SCHEMA_SQL,)) as fx:
        want("MIGRATION: re-applying schema.sql is idempotent (no error)", True)
        main(fx)
except FixtureUnavailable as e:
    print(f"SKIP: {e}")
    sys.exit(77)
except psycopg.Error as e:
    want(f"MIGRATION: re-applying schema.sql is idempotent ({type(e).__name__}: {str(e).splitlines()[0][:120]})", False)

print()
if fails:
    print(f"test_funded_by: {len(fails)} FAIL — {fails}")
    sys.exit(1)
print("test_funded_by: ALL PASS — migration idempotent, W-birth intact, funder-naming retired (4227 S3), "
      "v1 funders kept, no close prevented")
sys.exit(0)
