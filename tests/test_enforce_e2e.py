"""End-to-end moderation ENFORCEMENT, driven through mocked Discord objects + a
real in-memory DB. The matcher is covered by test_moderation; this pins the wiring
_enforce does — delete + timeout + mod-log embed — and proves a permission/HTTP
failure is logged loudly, not swallowed. Closest thing to a live check without a
Discord token (and it's what catches handler bugs like the HTTPError/HTTPException
mismatch)."""
import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord

import bot as botmod
from candorbot.db import Database
from candorbot.moderation import Match, Trace, Verdict
from candorbot.rules import load_rulebook
from candorbot.settings import GuildSettings


def _fake_message(delete_exc=None, author_role_pos=1):
    member = MagicMock(spec=discord.Member)   # spec makes isinstance(..., Member) True
    member.id = 42
    member.timeout = AsyncMock()
    member.send = AsyncMock()                 # for the rule-citation DM
    member.top_role = SimpleNamespace(position=author_role_pos)
    msg = SimpleNamespace(content="you badword", id=999,
                          delete=AsyncMock(side_effect=delete_exc),
                          author=member, channel=SimpleNamespace(id=7),
                          guild=SimpleNamespace(id=100, owner_id=0,
                                                me=SimpleNamespace(top_role=SimpleNamespace(position=10))))
    return msg, member


def _fake_bot(db):
    chan = SimpleNamespace(send=AsyncMock())
    gs = GuildSettings(mod_log_channel=999, escalations_channel=0, ranked_channel=0,
                       moderator_role=0, tier1_timeout=86400, tier2_timeout=3600,
                       delete_on_match=True, tier2_flag_only=False)
    bot = SimpleNamespace(
        db=db,
        rulebook=load_rulebook(),
        settings_for=AsyncMock(return_value=gs),
        _modlog_channel=AsyncMock(return_value=chan),
    )
    return bot, chan


def _verdict_trace():
    m = Match(term="badword", tier=1, span="badword", strategy="word")
    return (Verdict(flagged=True, tier=1, matches=[m]),
            Trace(normalized="you badword", norm_steps=("lowercase",), matches=[m]))


async def _scenario(delete_exc=None):
    db = await Database.open(":memory:")
    try:
        await db.ensure_member(100, 42, "tester")
        msg, member = _fake_message(delete_exc)
        bot, chan = _fake_bot(db)
        v, t = _verdict_trace()
        await botmod._enforce(bot, msg, v, t)        # must never raise
        return msg, member, chan, await db.mod_log_for(100, 42)
    finally:
        await db.close()


def test_enforce_deletes_times_out_and_logs():
    msg, member, chan, rows = asyncio.run(_scenario())
    msg.delete.assert_awaited_once()
    member.timeout.assert_awaited_once()
    assert member.timeout.await_args.args[0] == timedelta(seconds=86400)  # tier-1 24h
    chan.send.assert_awaited_once()                                       # mod-log embed
    member.send.assert_awaited_once()                                     # rule cited to user
    assert "R1" in member.send.await_args.args[0]                         # the exact rule id
    assert len(rows) == 1
    assert "deleted" in rows[0]["action"] and "timeout" in rows[0]["action"]


def test_enforce_fails_loud_on_forbidden():
    resp = MagicMock(status=403, reason="Forbidden")
    _, _, chan, rows = asyncio.run(_scenario(discord.Forbidden(resp, "Missing Permissions")))
    assert len(rows) == 1 and "ACTION FAILED" in rows[0]["action"]   # recorded, not swallowed
    chan.send.assert_awaited_once()                                  # still posts to mod-log


def test_enforce_handles_generic_http_error():
    # regression: _enforce previously caught the nonexistent discord.HTTPError,
    # which would AttributeError on any non-Forbidden HTTP failure.
    resp = MagicMock(status=500, reason="Server Error")
    _, _, _, rows = asyncio.run(_scenario(discord.HTTPException(resp, "Service Unavailable")))
    assert len(rows) == 1 and "ACTION FAILED (http)" in rows[0]["action"]


def test_repeat_offender_escalates_instead_of_timeout():
    async def scenario():
        db = await Database.open(":memory:")
        try:
            for i in range(3):   # 3 prior incidents → the next one escalates to staff
                await db.log_mod_action(100, 42, 500 + i, 1, "deleted, timeout", {"tier": 1})
            msg, member = _fake_message()
            bot, chan = _fake_bot(db)
            v, t = _verdict_trace()
            await botmod._enforce(bot, msg, v, t)
            return msg, member, await db.mod_log_for(100, 42)
        finally:
            await db.close()
    msg, member, rows = asyncio.run(scenario())
    msg.delete.assert_awaited_once()       # still removes the message
    member.timeout.assert_not_awaited()    # but does NOT auto-timeout a repeat offender
    assert any("escalated" in r["action"] for r in rows)


def test_higher_ranked_member_message_removed_but_not_timed_out():
    async def scenario():
        db = await Database.open(":memory:")
        try:
            msg, member = _fake_message(author_role_pos=20)   # outranks the bot (pos 10)
            bot, chan = _fake_bot(db)
            v, t = _verdict_trace()
            await botmod._enforce(bot, msg, v, t)
            return msg, member, await db.mod_log_for(100, 42)
        finally:
            await db.close()
    msg, member, rows = asyncio.run(scenario())
    msg.delete.assert_awaited_once()       # message still removed from the channel
    member.timeout.assert_not_awaited()    # but no timeout — they outrank the bot
    assert any("manual review" in r["action"] for r in rows)
