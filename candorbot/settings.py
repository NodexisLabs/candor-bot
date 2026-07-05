"""Per-guild settings, resolved over instance defaults.

Each server stores only the settings it has changed (in the ``guild_settings``
table); anything it hasn't set falls back to the instance ``config.toml``
defaults. ``resolve`` does that merge into a flat, typed object the bot reads on
every message — so one bot serves many servers, each with its own channels,
roles, and moderation policy, configured from inside Discord.
"""
from __future__ import annotations

from dataclasses import dataclass

# The columns an admin can set per guild (mirrors db.Database._SETTING_COLUMNS).
SETTING_COLUMNS = ("mod_log_channel", "escalations_channel", "ranked_channel",
                   "moderator_role", "tier1_timeout", "tier2_timeout",
                   "delete_on_match", "tier2_flag_only", "catchup_mode", "fuzz_level")


@dataclass
class GuildSettings:
    mod_log_channel: int
    escalations_channel: int
    ranked_channel: int
    moderator_role: int
    tier1_timeout: int
    tier2_timeout: int
    delete_on_match: bool
    tier2_flag_only: bool
    catchup_mode: str = "recommend"   # off | recommend | remove
    fuzz_level: int = 0               # 0 off | 1 lenient | 2 aggressive (symbol-evasion catch)


def resolve(row: dict | None, cfg) -> GuildSettings:
    """A guild's stored row (may be partial/empty) merged over instance defaults."""
    row = row or {}

    def g(key, default):
        v = row.get(key)
        return default if v is None else v

    return GuildSettings(
        mod_log_channel=g("mod_log_channel", cfg.channels.mod_log),
        escalations_channel=g("escalations_channel", cfg.channels.escalations),
        ranked_channel=g("ranked_channel", cfg.channels.ranked_debates),
        moderator_role=g("moderator_role", cfg.roles.moderator),
        tier1_timeout=g("tier1_timeout", cfg.moderation.timeout_seconds_tier1),
        tier2_timeout=g("tier2_timeout", cfg.moderation.timeout_seconds_tier2),
        delete_on_match=bool(g("delete_on_match", cfg.moderation.delete_on_match)),
        tier2_flag_only=bool(g("tier2_flag_only", cfg.moderation.tier2_flag_only)),
        catchup_mode=g("catchup_mode", "recommend"),
        fuzz_level=int(g("fuzz_level", 0) or 0),
    )
