"""Appeals: submit / list / resolve — DB lifecycle and per-guild isolation."""
import asyncio

from candorbot.db import Database


def test_appeal_lifecycle():
    async def scenario():
        db = await Database.open(":memory:")
        try:
            aid = await db.add_appeal(1, 42, "I said 'class', not a slur")
            opens = await db.open_appeals(1)
            ap = await db.get_appeal(1, aid)
            ok = await db.resolve_appeal(1, aid, "overturned", 99)
            after = await db.open_appeals(1)
            twice = await db.resolve_appeal(1, aid, "upheld", 99)   # already resolved
            return aid, len(opens), ap, ok, len(after), twice
        finally:
            await db.close()
    aid, n_open, ap, ok, n_after, twice = asyncio.run(scenario())
    assert n_open == 1
    assert ap["member_id"] == 42 and ap["status"] == "open"
    assert ok is True and n_after == 0      # resolved → no longer open
    assert twice is False                   # can't re-resolve a closed appeal


def test_appeals_isolated_per_guild():
    async def scenario():
        db = await Database.open(":memory:")
        try:
            await db.add_appeal(1, 10, "guild 1 appeal")
            await db.add_appeal(2, 20, "guild 2 appeal")
            return len(await db.open_appeals(1)), len(await db.open_appeals(2))
        finally:
            await db.close()
    g1, g2 = asyncio.run(scenario())
    assert g1 == 1 and g2 == 1
