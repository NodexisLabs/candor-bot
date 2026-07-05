"""The public status snapshot: correct per-rule aggregates, and the hard
guarantee that no member id / content / matched term can ever reach it."""
import asyncio
import json

from candorbot.db import Database
from candorbot.public_status import build_snapshot, generate
from candorbot.rules import load_rulebook


def test_build_snapshot_counts_per_rule_and_windows():
    rb = load_rulebook()
    now = 1_000_000.0
    tier_ts = [
        (1, now - 10),            # R1, within 24h
        (1, now - 2 * 86400),     # R1, within 7d, not 24h
        (2, now - 100),           # R2, within 24h
        (1, now - 30 * 86400),    # R1, older than 7d
    ]
    snap = build_snapshot(rb, tier_ts, now=now, started_at=now - 500)
    assert snap["totals"]["actions_total"] == 4
    assert snap["totals"]["actions_24h"] == 2
    assert snap["totals"]["actions_7d"] == 3
    by = {r["id"]: r for r in snap["by_rule"]}
    assert by["R1"]["actions_total"] == 3 and by["R1"]["actions_24h"] == 1
    assert by["R2"]["actions_total"] == 1 and by["R2"]["actions_24h"] == 1
    assert "uptime_seconds" in snap


def test_every_rule_listed_even_with_zero_actions():
    rb = load_rulebook()
    snap = build_snapshot(rb, [], now=1000.0)
    by = {r["id"]: r for r in snap["by_rule"]}
    assert by["R1"]["actions_total"] == 0 and by["R2"]["actions_total"] == 0
    assert snap["totals"]["actions_total"] == 0


def test_snapshot_cannot_leak_pii_or_content():
    """Seed the DB with a member id, message content, and a matched term, then
    assert NONE of them can appear in the public snapshot — while the action is
    still counted (transparency without exposure)."""
    SECRET_ID = 9_876_543_210
    SECRET_TERM = "zzsecretslur"
    SECRET_CONTENT = "this is the offending message body"

    async def scenario():
        db = await Database.open(":memory:")
        try:
            await db.log_mod_action(
                999, SECRET_ID, 555, 1, f"deleted, timeout (member {SECRET_ID})",
                {"normalized": SECRET_CONTENT, "matches": [{"term": SECRET_TERM}],
                 "rule_id": "R1"})
            return await generate(db, load_rulebook(), 999, now=1_000_000.0)
        finally:
            await db.close()

    snap = asyncio.run(scenario())
    blob = json.dumps(snap)
    assert str(SECRET_ID) not in blob
    assert SECRET_TERM not in blob
    assert SECRET_CONTENT not in blob
    assert snap["totals"]["actions_total"] == 1            # counted, not exposed
    by = {r["id"]: r for r in snap["by_rule"]}
    assert by["R1"]["actions_total"] == 1
