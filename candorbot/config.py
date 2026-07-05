"""Typed config loader. Reads config.toml (stdlib tomllib, Python 3.11+).

Fails loud: a missing config file or a malformed section raises rather than
silently falling back to defaults that would mask a misconfiguration.
"""
from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class GuildCfg:
    guild_id: int


@dataclass(frozen=True)
class ChannelsCfg:
    mod_log: int
    escalations: int
    ranked_debates: int


@dataclass(frozen=True)
class RolesCfg:
    moderator: int


@dataclass(frozen=True)
class ModerationCfg:
    timeout_seconds_tier1: int
    timeout_seconds_tier2: int
    delete_on_match: bool
    tier2_flag_only: bool


@dataclass(frozen=True)
class StorageCfg:
    db_path: str


@dataclass(frozen=True)
class FeaturesCfg:
    """Which jobs are live. Optional section — the default keeps moderation on,
    so existing configs are unaffected."""
    moderation_enabled: bool = True


@dataclass(frozen=True)
class SupportCfg:
    """Instance-level support routing (the bot owner's own server). ``webhook_url``
    is a Discord webhook that ``/bug`` reports post to (empty disables /bug).
    ``announce_channel_id`` is your Announcement channel that the changelog CLI
    posts + publishes to (0 disables it)."""
    webhook_url: str = ""
    announce_channel_id: int = 0


@dataclass(frozen=True)
class Config:
    guild: GuildCfg
    channels: ChannelsCfg
    roles: RolesCfg
    moderation: ModerationCfg
    storage: StorageCfg
    features: FeaturesCfg = FeaturesCfg()
    support: SupportCfg = SupportCfg()


def load_config(path: str | Path = "config.toml") -> Config:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(
            f"Config not found at {p}. Copy config.example.toml to {p} and fill it in."
        )
    with p.open("rb") as fh:
        raw = tomllib.load(fh)

    try:
        return Config(
            guild=GuildCfg(**raw["guild"]),
            channels=ChannelsCfg(**raw["channels"]),
            roles=RolesCfg(**raw["roles"]),
            moderation=ModerationCfg(**raw["moderation"]),
            storage=StorageCfg(**raw["storage"]),
            features=FeaturesCfg(**raw.get("features", {})),
            support=SupportCfg(**raw.get("support", {})),
        )
    except (KeyError, TypeError) as exc:
        raise ValueError(
            f"Malformed config {p}: {exc}. Compare against config.example.toml."
        ) from exc
