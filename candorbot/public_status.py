"""Publish-safe status snapshot — the only data that may leave for the public page.

SAFETY BY CONSTRUCTION: the snapshot is built from just two per-action fields,
``(tier: int, ts: float)``, plus the public rulebook. Member ids, message content,
and matched terms are never passed in, so they cannot appear in the output. The
result is aggregates + the rulebook + health — never a per-action record. The
public connects to a static host serving this JSON; it never reaches the bot.
"""
from __future__ import annotations

import json
from pathlib import Path

from candorbot.rules import Rulebook, category_for

_DAY = 86400.0
_WEEK = 7 * _DAY


def build_snapshot(rulebook: Rulebook, tier_ts, *, now: float,
                   started_at: float | None = None) -> dict:
    """Pure: ``(tier, ts)`` rows + the rulebook -> a publish-safe snapshot.

    Counts enforcement per rule, overall and in the last 24h / 7d. Rules with
    zero actions are still listed (transparency: the community sees the whole
    rulebook, not only what fired).
    """
    overall: dict[str, int] = {}
    last24: dict[str, int] = {}
    last7d: dict[str, int] = {}
    for tier, ts in tier_ts:
        rule = rulebook.rule_for(category_for(tier))
        rid = rule.id if rule else "unmapped"
        overall[rid] = overall.get(rid, 0) + 1
        if now - ts <= _DAY:
            last24[rid] = last24.get(rid, 0) + 1
        if now - ts <= _WEEK:
            last7d[rid] = last7d.get(rid, 0) + 1

    by_rule = [{
        "id": r.id, "title": r.title, "severity": r.severity,
        "actions_total": overall.get(r.id, 0),
        "actions_24h": last24.get(r.id, 0),
        "actions_7d": last7d.get(r.id, 0),
    } for r in rulebook.rules]
    if overall.get("unmapped"):
        by_rule.append({
            "id": "unmapped", "title": "(no rule mapped)", "severity": "unknown",
            "actions_total": overall["unmapped"],
            "actions_24h": last24.get("unmapped", 0),
            "actions_7d": last7d.get("unmapped", 0),
        })

    snap = {
        "schema": "candorbot.public_status/1",
        "generated_at": round(now, 3),
        "status": "ok",
        "totals": {
            "actions_total": len(tier_ts),
            "actions_24h": sum(last24.values()),
            "actions_7d": sum(last7d.values()),
        },
        "by_rule": by_rule,
        "rulebook": rulebook.public_dict(),
    }
    if started_at is not None:
        snap["uptime_seconds"] = round(now - started_at, 1)
    return snap


async def generate(db, rulebook: Rulebook, guild_id: int, *, now: float,
                   started_at: float | None = None) -> dict:
    """Read a guild's publish-safe ``(tier, ts)`` projection from the DB, build the snapshot."""
    tier_ts = await db.mod_log_tier_ts(guild_id)
    return build_snapshot(rulebook, tier_ts, now=now, started_at=started_at)


def write_snapshot(path: str | Path, snapshot: dict) -> None:
    """Write the snapshot JSON. This file is what gets pushed to the static host."""
    Path(path).write_text(json.dumps(snapshot, ensure_ascii=False, indent=2),
                          encoding="utf-8")
