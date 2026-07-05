"""Per-guild settings: stored overrides merge over instance defaults; DB round-trip."""
import asyncio
from types import SimpleNamespace

from candorbot.db import Database
from candorbot.settings import resolve


def _cfg():
    return SimpleNamespace(
        channels=SimpleNamespace(mod_log=111, escalations=222, ranked_debates=333),
        roles=SimpleNamespace(moderator=444),
        moderation=SimpleNamespace(timeout_seconds_tier1=86400, timeout_seconds_tier2=3600,
                                   delete_on_match=True, tier2_flag_only=False),
    )


def test_resolve_empty_uses_instance_defaults():
    gs = resolve({}, _cfg())
    assert gs.mod_log_channel == 111 and gs.moderator_role == 444
    assert gs.tier1_timeout == 86400 and gs.delete_on_match is True


def test_resolve_overrides_win():
    gs = resolve({"mod_log_channel": 999, "tier2_flag_only": 1}, _cfg())
    assert gs.mod_log_channel == 999            # override applied
    assert gs.escalations_channel == 222        # untouched → default
    assert gs.tier2_flag_only is True


def test_db_round_trip_and_partial_update(tmp_path):
    async def scenario():
        db = await Database.open(":memory:")
        try:
            assert await db.get_guild_settings(7) == {}        # nothing set yet
            await db.set_guild_settings(7, mod_log_channel=555, tier1_timeout=120)
            return await db.get_guild_settings(7)
        finally:
            await db.close()
    row = asyncio.run(scenario())
    assert row["mod_log_channel"] == 555 and row["tier1_timeout"] == 120
    assert row["moderator_role"] is None                       # unset column stays NULL


def test_db_set_ignores_unknown_keys():
    async def scenario():
        db = await Database.open(":memory:")
        try:
            await db.set_guild_settings(7, mod_log_channel=1, bogus=999)
            return await db.get_guild_settings(7)
        finally:
            await db.close()
    row = asyncio.run(scenario())
    assert row["mod_log_channel"] == 1 and "bogus" not in row


def test_catchup_default_is_recommend():
    assert resolve({}, _cfg()).catchup_mode == "recommend"
    assert resolve({"catchup_mode": "off"}, _cfg()).catchup_mode == "off"


def test_last_online_and_catchup_persist():
    async def scenario():
        db = await Database.open(":memory:")
        try:
            await db.set_last_online(5, 123.0)
            await db.set_guild_settings(5, catchup_mode="remove")
            row = await db.get_guild_settings(5)
            return row.get("last_online"), row.get("catchup_mode")
        finally:
            await db.close()
    last, mode = asyncio.run(scenario())
    assert last == 123.0 and mode == "remove"


def test_migration_adds_new_columns_to_existing_db(tmp_path):
    """An older DB (pre-catchup schema) upgrades on open — no reset needed."""
    import sqlite3
    p = str(tmp_path / "old.db")
    con = sqlite3.connect(p)
    con.execute(
        "CREATE TABLE guild_settings (guild_id INTEGER PRIMARY KEY, mod_log_channel INTEGER, "
        "escalations_channel INTEGER, ranked_channel INTEGER, moderator_role INTEGER, "
        "tier1_timeout INTEGER, tier2_timeout INTEGER, delete_on_match INTEGER, "
        "tier2_flag_only INTEGER, updated_ts REAL)")
    con.commit(); con.close()

    async def scenario():
        db = await Database.open(p)   # runs the ALTER migrations
        try:
            await db.set_last_online(1, 9.0)
            await db.set_guild_settings(1, catchup_mode="remove", tier1_timeout=42)
            return await db.get_guild_settings(1)
        finally:
            await db.close()
    row = asyncio.run(scenario())
    assert row["last_online"] == 9.0 and row["catchup_mode"] == "remove" and row["tier1_timeout"] == 42


def test_fuzz_level_persists():
    async def scenario():
        db = await Database.open(":memory:")
        try:
            await db.set_guild_settings(7, fuzz_level=2)
            return resolve(await db.get_guild_settings(7), _cfg()).fuzz_level
        finally:
            await db.close()
    assert asyncio.run(scenario()) == 2


def test_enforcement_preset_bundle_applies():
    import bot as botmod
    async def scenario():
        db = await Database.open(":memory:")
        try:
            await db.set_guild_settings(8, **botmod.ENFORCEMENT_LEVELS["strict"])
            return resolve(await db.get_guild_settings(8), _cfg())
        finally:
            await db.close()
    gs = asyncio.run(scenario())
    assert gs.fuzz_level == 2 and gs.tier2_flag_only is False and gs.tier1_timeout == 86400


def test_two_guilds_isolated_settings():
    async def scenario():
        db = await Database.open(":memory:")
        try:
            await db.set_guild_settings(1, mod_log_channel=100)
            await db.set_guild_settings(2, mod_log_channel=200)
            cfg = _cfg()
            return (resolve(await db.get_guild_settings(1), cfg).mod_log_channel,
                    resolve(await db.get_guild_settings(2), cfg).mod_log_channel,
                    resolve(await db.get_guild_settings(3), cfg).mod_log_channel)  # unset → default
        finally:
            await db.close()
    g1, g2, g3 = asyncio.run(scenario())
    assert g1 == 100 and g2 == 200 and g3 == 111
