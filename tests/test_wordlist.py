"""Per-guild wordlists: a guild's deltas merge over the default matcher, isolated."""
import asyncio

import bot as botmod
from candorbot.config import load_config
from candorbot.db import Database


async def _bot():
    b = botmod.build_bot(load_config("config.example.toml"))
    b.db = await Database.open(":memory:")
    return b


def test_added_term_flags_only_in_that_guild():
    async def scenario():
        b = await _bot()
        try:
            await b.db.add_guild_term(1, "zzcustom", "tier1")
            b.invalidate_matcher(1)
            m1, m2 = await b.matcher_for(1), await b.matcher_for(2)
            return (m1.check("you zzcustom")[0].flagged,
                    m2.check("you zzcustom")[0].flagged)
        finally:
            await b.db.close()
    f1, f2 = asyncio.run(scenario())
    assert f1 is True and f2 is False          # guild 1 banned it; guild 2 unaffected


def test_allow_suppresses_a_match():
    async def scenario():
        b = await _bot()
        try:
            await b.db.add_guild_term(1, "zzword", "tier2")
            b.invalidate_matcher(1)
            before = (await b.matcher_for(1)).check("a zzword here")[0].flagged
            await b.db.add_guild_term(1, "zzword", "allow")
            b.invalidate_matcher(1)
            after = (await b.matcher_for(1)).check("a zzword here")[0].flagged
            return before, after
        finally:
            await b.db.close()
    before, after = asyncio.run(scenario())
    assert before is True and after is False    # allowlist wins over the ban


def test_no_deltas_returns_the_shared_base_matcher():
    async def scenario():
        b = await _bot()
        try:
            return (await b.matcher_for(999)) is b.matcher
        finally:
            await b.db.close()
    assert asyncio.run(scenario()) is True      # no per-guild rebuild when unchanged
