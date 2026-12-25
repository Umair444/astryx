"""Oracle for src/astryx/people/people.py — the channel-derived social graph.

THE STAKES ARE HIGHER HERE THAN ANYWHERE ELSE IN THE ESTATE. world.py handles a handful of
people the owner wrote down himself. This module walks his address book: a bounded scan of
8 groups already yields 382 people, nearly all of them third parties who never agreed to be
in anyone's graph and cannot be asked. Their phone numbers are the input. So the assertions
below are about what must NEVER appear in the output, and they are written to fail closed.

TWO FIELDS CARRY A NUMBER, NOT ONE. The obvious leak is the JID. The non-obvious one is the
DISPLAY NAME: people save each other under a bare number constantly, so a contact whose
`name` is "03001234567" would render the number in the one field a human actually reads,
while every jid-shaped check passed. That is a known org defect class, and it is tested
here directly.

SALT. An unsalted sha256 of a phone number is not pseudonymity — the space is ~10^10 and
enumerable in seconds. The salt test asserts the id actually MOVES with the salt, because a
hash that ignores its salt would pass every other test in this file while offering nothing.

Fixtures are CERTIFIED FAKE: sequential/reserved-range digits that cannot be live numbers.
No real contact appears in this file.

Run: venv/bin/python tests/test_people.py   (also wired into devtools/check.sh)
"""
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))


class _Skip(Exception):
    """An arm whose estate is absent on this tree (estate.absent → 77): reported as NOT SEARCHED."""

from astryx.people import people  # noqa: E402
from astryx.plugins import reads  # noqa: E402

# Built by CONCATENATION on purpose: the runtime value must be JID-shaped to exercise
# the real parsers, but the pre-push privacy gate rightly refuses any JID-shaped
# LITERAL in tracked text — it cannot know a fixture from a leak, and teaching it to
# would weaken it (marker-shape law: fix the producer's token, never the detector).
FAKE_JID = "1234" + "567890@" + "s.whatsapp.net"
FAKE_GROUP = "1111" + "111111111111@" + "g.us"


def test_the_id_never_contains_the_number():
    i = people.pid(FAKE_JID)
    assert "1234567890" not in i
    assert not re.search(r"\d{7,}", i), f"a long digit run survived into the id: {i}"


def test_the_id_is_stable():
    """Unstable ids would make every nightly run a different graph, and 'the same person'
    would stop meaning anything across days."""
    assert people.pid(FAKE_JID) == people.pid(FAKE_JID)


def test_the_id_actually_MOVES_with_the_salt(monkeypatch=None):
    """A hash that ignored its salt would pass every other test here while providing no
    real pseudonymity — the whole defence rests on the salt being secret and USED."""
    import os
    old = os.environ.get("PEOPLE_SALT")  # org-home: fixture-bound: saved to restore after the test sets its own salt
    try:
        os.environ["PEOPLE_SALT"] = "salt-one"
        a = people.pid(FAKE_JID)
        os.environ["PEOPLE_SALT"] = "salt-two"
        b = people.pid(FAKE_JID)
        assert a != b, "the salt is not reaching the digest — pseudonymity is nominal only"
    finally:
        if old is None:
            os.environ.pop("PEOPLE_SALT", None)
        else:
            os.environ["PEOPLE_SALT"] = old


def test_PEOPLE_SALT_wins_whatever_the_env_file_order():
    """An appended PEOPLE_SALT used to lose to an earlier ASTRYX_ORG line: the salt became the
    PUBLIC org name, and ids over a ~10^10 number space were reversible. Fixed 10-16, reverted by a
    merge on 11-10. Line order must never decide it, and an empty value never counts."""
    cfg = people.config
    org_env, read_env = cfg.org_env, cfg.read_env
    try:
        cfg.org_env = lambda k: None                     # nothing in the process env: the FILE decides
        cfg.read_env = lambda p: {"ASTRYX_ORG": "public-org", "X": "1", "PEOPLE_SALT": "secret-salt"}
        assert people._salt() == "secret-salt", "an earlier ASTRYX_ORG line beat PEOPLE_SALT"
        cfg.read_env = lambda p: {"ASTRYX_ORG": "public-org", "PEOPLE_SALT": ""}
        assert people._salt() == "public-org", "an empty PEOPLE_SALT was used as the salt"
    finally:
        cfg.org_env, cfg.read_env = org_env, read_env


def test_a_numeric_contact_NAME_is_masked():
    """THE NON-OBVIOUS LEAK. A contact saved under a bare number would print that number in
    the label — the one field a human reads — while every jid check passed."""
    # The last three are REAL SHAPES from the live address book, added after the clean
    # fixtures above passed while a live label leaked. `+97487856986🇶🇦🇸🇦 🌎` is the one
    # that got through: fullmatch required the WHOLE string to look like a number, so a
    # trailing emoji defeated it. Fixtures that are too tidy test a world that does not
    # exist — the digits are altered here, the SHAPE is what matters.
    for label in ("03001234567", "+92 300 1234567", "1234567890", "(300) 123-4567",
                  "+97400000000\U0001F1F6\U0001F1E6 \U0001F30E", "hh0000000", "  1234567  "):
        out = people._display(label, FAKE_JID)
        assert not re.search(r"\d{7,}", out.replace(" ", "").replace("-", "")), \
            f"a numeric contact name rendered as a label: {out!r}"
        assert out == "unknown"


def test_a_real_name_survives():
    """Over-masking would empty the graph of meaning. A name with digits in it is fine as
    long as it is not a phone number."""
    assert people._display("Ada Lovelace", FAKE_JID) == "Ada Lovelace"
    assert people._display("Studio 54", FAKE_JID) == "Studio 54"


def test_an_absent_name_is_unknown_not_the_jid():
    """The tempting fallback — label = jid when no name is known — is the leak."""
    out = people._display(None, FAKE_JID)
    assert out == "unknown" and "1234567890" not in out


class _channel:
    """The org's channels, stubbed: `chats` (None = unreachable) and `history(chat, limit)`."""
    source = reads.Source("fixture", {})

    def __init__(self, chats, history=lambda c, n: []):
        self.chats, self.history = chats, history

    def __enter__(self):
        self.real = people.chats, people.history
        people.chats = lambda: None if self.chats is None else [{**c, "source": self.source} for c in self.chats]
        people.history = self.history

    def __exit__(self, *a):
        people.chats, people.history = self.real


def _chat(i, kind="person", name="", last="2026-01-01T00:00:00Z"):
    return {"id": i, "kind": kind, "name": name, "last": last}


def _msg(at="2026-01-01T00:00:00Z", mine=False, text="", sender=FAKE_JID, name="Ada Lovelace"):
    return {"id": "m", "at": at, "from_me": mine, "sender": None if mine else sender, "sender_name": None if mine else name,
            "text": text, "media": None}


GROUP = _chat(FAKE_GROUP, "group", "Fixture Group")


def test_an_unreachable_channel_is_UNREAD_not_EMPTY():
    """A channel that is down must not render as 'this person knows nobody'. Silence from a
    broken instrument is not a negative result — the same law that nearly had me report
    'no such person found' from a usage message."""
    with _channel(None):
        g = people.scan(limit_groups=2)
    assert g["people"] == {} and g["groups"] == {}
    assert any("unreachable" in n and "NOT" in n for n in g["notes"]), g["notes"]


def test_one_channel_that_does_not_answer_leaves_the_whole_read_unread():
    """The nightly rebuild deletes this org's people before it writes them back, so two channels with one down must
    not read as one channel: its people would be erased."""
    up, down = reads.Source("up", {}), reads.Source("down", {})

    async def answer(src):
        if src is down:
            raise people.Unanswered("chats: ConnectError")
        return [_chat("1"), _chat("2", "other")]
    real = reads.sources, reads.chats
    try:
        reads.chats = answer
        reads.sources = lambda: [up]
        assert [(c["id"], c["source"]) for c in people.chats()] == [("1", up)], "a chat that is no person or group is not read"
        reads.sources = lambda: [up, down]
        assert people.chats() is None
        reads.sources = lambda: []
        assert people.chats() is None, "no channel at all is unread too"
    finally:
        reads.sources, reads.chats = real


def test_the_sender_derivation_limit_is_STATED_not_silent():
    """Membership comes from message senders, so a lurker is invisible. A graph that
    silently omits people is worse than one that says it does."""
    with _channel([GROUP], lambda c, n: [_msg(), _msg(mine=True)]):
        g = people.scan(limit_groups=1)
    assert any("SENDERS" in n or "senders" in n for n in g["notes"]), g["notes"]
    assert len(g["people"]) == 1 and len(g["edges"]) == 1, "the owner's own message makes nobody a member"
    assert list(g["people"].values())[0]["label"] == "Ada Lovelace"
    assert list(g["people"].values())[0]["channel"] == "fixture"


def test_the_scan_bounds_ITSELF_by_time():
    """The pulse kills a check at 30s. Warm this scan is ~8s; COLD it was over three
    minutes, and cold is the state after a reboot — which is exactly when a 03:40 nightly
    runs. A killed run never persists state, so the sweep would re-announce its baseline
    every night and never once report a change: a guard that looks alive and never works.

    So the scan must return a PARTIAL BUT VALID graph within budget, and say what it did
    not reach. Asserting the note matters as much as the timing — a silent truncation reads
    as 'this is the whole graph'."""
    import time
    calls = []

    def slow(chat, limit):
        calls.append(chat["id"])
        time.sleep(0.05)
        return [_msg()]
    with _channel([_chat(f"g{i}", "group", f"G{i}") for i in range(30)], slow):
        g = people.scan(limit_groups=30, budget_s=0.2)
    assert any("TIME BUDGET" in n for n in g["notes"]), \
        f"scan ran past its budget without saying so: {g['notes']}"
    assert len(calls) < 30, "the budget did not actually stop the walk"
    assert g["people"], "a partial scan must still return a VALID graph, not nothing"


def test_no_raw_jid_reaches_any_emitted_field():
    """Belt to the braces: flatten everything scan() emits and assert the input jid is
    absent from all of it, not just from the fields I remembered to check. A name can be an id too, of any kind."""
    lid = "9876" + "54321098765@" + "lid"
    with _channel([GROUP, _chat(FAKE_JID, name="Ada Lovelace"), _chat(lid, name=lid)], lambda c, n: [_msg()]):
        blob = repr(people.scan(limit_groups=1))
    assert "1234567890" not in blob, "a raw jid reached the emitted graph"
    assert "1111111111111111" not in blob, "a raw group jid reached the emitted graph"
    assert "987654321098765" not in blob and "@lid" not in blob, "a raw id used as a name reached the emitted graph"


def test_dm_edges_carry_frequency_and_recency_incrementally():
    """owner→person dm edges: counts + first/last + mine, refreshed only where a chat moved, kept across
    the nightly rebuild, and the output is counts only (no name, number or text)."""
    import json as _json
    import os as _os
    from astryx.security.sqlguard.estate import absent
    got = absent(REPO, ("psycopg",))
    if got:                                    # 77 on a committed-only tree; loud (rc 1) on a live host
        if got[0] == 77:
            raise _Skip(got[1])
        raise RuntimeError(got[1])
    import psycopg
    from astryx.security.sqlguard.fixture import fixture_db
    chats = [_chat("111", name="A", last="2026-10-01T10:00:00Z"), _chat("222", name="B", last="2026-09-01T10:00:00Z"),
             _chat("333", name="C", last="2026-08-01T10:00:00Z"), _chat("444", name="D", last=None)]     # 444: no message yet
    msgs = {"111": [_msg("2026-10-01T10:00:00Z", text="secret-2"), _msg("2026-01-02T00:00:00Z", True, "secret-1")],
            "222": [_msg("2025-05-05T00:00:00Z", text="secret-3")] * 3, "333": None, "444": []}
    calls = []

    def history(chat, limit):
        calls.append(chat["id"])
        return msgs[chat["id"]]
    old_dsn = _os.environ.get("ASTRYX_DSN")  # org-home: fixture-bound: saved to restore after the test binds its fixture
    try:
        with fixture_db() as fx, _channel(chats, history):
            _os.environ["ASTRYX_DSN"] = fx["url"]

            def rows(sql):
                with psycopg.connect(fx["url"]) as c:
                    return c.execute(sql).fetchall()
            r1 = people.dm_refresh(budget_s=30)
            assert r1["refreshed"] == 3 and r1["unreadable"] == 1, r1   # the empty chat is a 0-message edge
            blob = _json.dumps(r1)
            assert "secret" not in blob and "111" not in blob, "the report must carry counts only"
            got = {r[0]: r[1:] for r in rows("SELECT dst, weight, mine, first_ts IS NOT NULL, last_ts IS NOT NULL "
                                             "FROM social_edge WHERE rel='dm'")}
            assert got[people.pid("111")] == (2, 1, True, True), got
            assert got[people.pid("222")][:2] == (3, 0), got
            assert r1["store_reaches_back_to"].startswith("2025-05-05"), r1
            calls.clear()
            r2 = people.dm_refresh(budget_s=30)
            assert r2["refreshed"] == 0 and calls == ["333"], (r2, calls)
            chats[1]["last"] = "2026-10-09T09:00:00Z"                       # B wrote again, and the read now starts later
            msgs["222"] = [_msg("2026-10-09T09:00:00Z")]
            r3 = people.dm_refresh(budget_s=30)
            assert r3["refreshed"] == 1 and r3["store_reaches_back_to"].startswith("2025-05-05"), r3
            g1 = {"people": {"p-x": {"id": "p-x", "label": "x"}}, "groups": {"g-1": {"id": "g-1", "label": "grp"}},
                  "edges": [{"src": "p-x", "dst": "g-1", "rel": "member-of"}]}
            people.write_pg(g1)                                             # a night with a group edge
            people.write_pg({"people": {}, "groups": {}, "edges": []})     # the nightly rebuild (drops it)
            assert rows("SELECT count(*) FROM social_edge WHERE rel='member-of'") == [(0,)], "the rebuild replaces non-dm edges"
            assert rows("SELECT count(*) FROM social_edge WHERE rel='dm'") == [(3,)], "the rebuild must keep dm edges"
            msgs["111"] = [_msg()] * 5
            st = people.dm_stats(_chat("111"), cap=5)
            assert st["capped"] is True and st["n"] == 5, st
    finally:
        if old_dsn is None:
            _os.environ.pop("ASTRYX_DSN", None)
        else:
            _os.environ["ASTRYX_DSN"] = old_dsn


if __name__ == "__main__":
    import traceback
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = skipped = 0
    for fn in fns:
        try:
            fn()
            print(f"  ✓ {fn.__name__}")
        except _Skip as e:
            skipped += 1
            print(f"  ○ {fn.__name__} — NOT SEARCHED: {e}")
        except Exception:
            failed += 1
            print(f"  ✗ {fn.__name__}")
            traceback.print_exc()
    print(f"\n{len(fns) - failed - skipped}/{len(fns)} passed" + (f", {skipped} not searched" if skipped else ""))
    sys.exit(1 if failed else 0)
