"""Candor Bot entry point — discord.py client wiring all modules together.

Responsibilities:
  * Moderation: every message is normalized + matched; a hit is deleted, the
    author is timed out, and the action is logged to the mod-log channel + DB.
  * Commands: mod-only setup/config/wordlist helpers, public /status and /help,
    /appeal + appeal review, and /bug.

Run:  set DISCORD_TOKEN in the environment, copy config.example.toml ->
config.toml, then `python bot.py`.
"""
from __future__ import annotations

import asyncio
import io
import logging
import os
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import discord
from discord import app_commands

from candorbot import __version__, public_status, signals
from candorbot.config import Config, load_config
try:   # Constellation (analytics) is an optional, separately-licensed plugin.
    from candorbot.constellation import compute_insights, compute_member_insights, flagged_terms
    HAS_CONSTELLATION = True
except ImportError:   # open bot without the analytics module: moderates fully, no /insights
    HAS_CONSTELLATION = False
from candorbot.db import Database
from candorbot.moderation import Matcher, build_default_matcher, load_default_wordlists, mask_term
from candorbot.rules import category_for, load_rulebook
from candorbot.settings import GuildSettings, resolve as resolve_settings
from candorbot.stream import StreamGuard

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("candorbot")


class RateLimiter:
    """Minimal per-user calls-per-minute limiter for the public commands
    (/status, /bug, /appeal). Anti-abuse only — a sliding 60s window."""

    def __init__(self, per_minute: int):
        self.per_minute = max(1, int(per_minute))
        self._hits: dict[int, list[float]] = defaultdict(list)

    def allow(self, user_id: int) -> bool:
        now = time.time()
        window = [t for t in self._hits[user_id] if now - t < 60.0]
        if len(window) >= self.per_minute:
            self._hits[user_id] = window
            return False
        window.append(now)
        self._hits[user_id] = window
        return True

WORDLIST_DIR = Path(__file__).parent / "candorbot" / "wordlists"
# After this many prior incidents, the bot stops auto-timing-out a member and
# escalates the repeat offender to staff instead — it never auto-bans.
ESCALATE_AFTER_INCIDENTS = 3
# Set when the wiki is hosted (GitHub wiki / docs site); shown in /help when non-empty.
WIKI_URL = ""

# Standard enforcement presets. /config preset:<name> writes these knobs in bulk;
# power users still override individual knobs afterward. A level is just a sensible
# bundle of the underlying levers, ordered relaxed -> standard -> strict by aggression.
ENFORCEMENT_LEVELS = {
    "relaxed":  {"fuzz_level": 0, "tier2_flag_only": 1, "tier1_timeout": 300,   "tier2_timeout": 60},
    "standard": {"fuzz_level": 1, "tier2_flag_only": 1, "tier1_timeout": 3600,  "tier2_timeout": 600},
    "strict":   {"fuzz_level": 2, "tier2_flag_only": 0, "tier1_timeout": 86400, "tier2_timeout": 3600},
}


def _build_matcher() -> Matcher:
    """Prefer operator-supplied *.local.txt lists; fall back to *.example.txt."""
    return build_default_matcher(WORDLIST_DIR)


class CandorBot(discord.Client):
    def __init__(self, cfg: Config):
        intents = discord.Intents.default()
        intents.message_content = True                  # read message text (moderation)
        intents.members = False
        super().__init__(intents=intents)
        self.cfg = cfg
        self.tree = app_commands.CommandTree(self)
        self.base_tiers, self.base_allow = load_default_wordlists(WORDLIST_DIR)
        self.matcher = Matcher(self.base_tiers, self.base_allow)
        self._guild_matchers: dict[int, Matcher] = {}   # per-guild matcher cache
        self.rulebook = load_rulebook()          # actions cite a published rule by id
        self.stream = StreamGuard(self.matcher)  # cross-message evasion defense
        self.rate = RateLimiter(5)
        self.started_at = time.time()            # for the /status uptime readout
        self.db: Database | None = None

    async def setup_hook(self) -> None:
        self.db = await Database.open(self.cfg.storage.db_path)
        if self.cfg.guild.guild_id:
            guild = discord.Object(id=self.cfg.guild.guild_id)
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
        else:
            await self.tree.sync()
        log.info("Commands synced.")

    # --- helpers --------------------------------------------------------------

    def _is_ranked(self, channel: discord.abc.GuildChannel | discord.Thread) -> bool:
        rid = self.cfg.channels.ranked_debates
        if not rid:
            return False
        if getattr(channel, "id", None) == rid:
            return True
        parent = getattr(channel, "parent_id", None)
        return parent == rid

    def _is_mod(self, member: discord.Member) -> bool:
        if member.guild_permissions.manage_messages:
            return True
        role_id = self.cfg.roles.moderator
        return bool(role_id) and any(r.id == role_id for r in member.roles)

    def _context_id(self, channel) -> str:
        return f"thread:{channel.id}" if isinstance(channel, discord.Thread) else f"chan:{channel.id}"

    async def settings_for(self, guild_id: int) -> GuildSettings:
        """This guild's resolved settings — stored overrides over instance defaults."""
        assert self.db is not None
        return resolve_settings(await self.db.get_guild_settings(guild_id), self.cfg)

    async def matcher_for(self, guild_id: int) -> Matcher:
        """This guild's matcher = instance defaults + the guild's wordlist deltas (cached)."""
        assert self.db is not None
        cached = self._guild_matchers.get(guild_id)
        if cached is not None:
            return cached
        fuzz = (await self.settings_for(guild_id)).fuzz_level
        deltas = await self.db.guild_terms(guild_id)
        if not deltas and not fuzz:
            self._guild_matchers[guild_id] = self.matcher   # no customization → base
            return self.matcher
        t1, t2 = set(self.base_tiers[1]), set(self.base_tiers[2])
        allow, removed = set(self.base_allow), set()
        for term, kind in deltas:
            if kind == "tier1":
                t1.add(term)
            elif kind == "tier2":
                t2.add(term)
            elif kind == "allow":
                allow.add(term)
            elif kind == "remove":
                removed.add(term)
        m = Matcher({1: t1 - removed, 2: t2 - removed}, allow, fuzz=fuzz)
        self._guild_matchers[guild_id] = m
        return m

    def invalidate_matcher(self, guild_id: int) -> None:
        """Drop a guild's cached matcher after its wordlist changes."""
        self._guild_matchers.pop(guild_id, None)

    async def _modlog_channel(self, guild_id: int) -> discord.abc.Messageable | None:
        gs = await self.settings_for(guild_id)
        return self.get_channel(gs.mod_log_channel) if gs.mod_log_channel else None

    async def _escalation_channel(self, guild_id: int) -> discord.abc.Messageable | None:
        gs = await self.settings_for(guild_id)
        return self.get_channel(gs.escalations_channel) if gs.escalations_channel else None


def build_bot(cfg: Config) -> CandorBot:
    bot = CandorBot(cfg)

    # --- events ---------------------------------------------------------------

    @bot.event
    async def on_ready():
        log.info("Logged in as %s (id=%s)", bot.user, getattr(bot.user, "id", "?"))
        if not getattr(bot, "_bg_started", False):
            bot._bg_started = True
            bot.loop.create_task(_catchup(bot))     # scan the downtime gap
            bot.loop.create_task(_heartbeat(bot))   # keep last_online fresh

    @bot.event
    async def on_guild_join(guild: discord.Guild):
        log.info("Joined guild %s (%s)", guild.name, guild.id)
        intro = (
            f"👋 Thanks for adding **{bot.user.name}** to **{guild.name}**!\n\n"
            "I'm already watching for slurs and their evasions with a sensible default "
            "list — nothing to configure to start. To finish so your mods see the log:\n"
            "• **`/setup #channel`** — pick your mod-log channel\n"
            "• **`/config`** — tune timeouts and your mod role\n"
            "• **`/wordlist add`** · **`/allow`** — tailor the banned words\n"
            "• **`/help`** — everything I do\n\n"
            "Tip: make sure my role can **Send Messages** in your mod-log channel."
        )
        # Prefer the owner's DM; fall back to the server's system channel.
        try:
            owner = await guild.fetch_member(guild.owner_id)
            await owner.send(intro)
            return
        except (discord.Forbidden, discord.HTTPException) as exc:
            log.info("Could not DM owner of %s: %s", guild.id, exc)
        if guild.system_channel:
            try:
                await guild.system_channel.send(intro)
            except (discord.Forbidden, discord.HTTPException) as exc:
                log.info("Could not post intro in %s: %s", guild.id, exc)

    @bot.event
    async def on_guild_remove(guild: discord.Guild):
        log.info("Removed from guild %s (%s) — purging its data.", guild.name, guild.id)
        if bot.db is not None:
            await bot.db.purge_guild(guild.id)
        bot.invalidate_matcher(guild.id)

    @bot.event
    async def on_message(message: discord.Message):
        if message.author.bot or not message.guild:
            return
        assert bot.db is not None
        member = message.author

        gid = message.guild.id
        await bot.db.ensure_member(gid, member.id, member.display_name)

        # 1) Moderation — the v1 MVP; runs on everything and needs no LLM.
        if bot.cfg.features.moderation_enabled:
            matcher = await bot.matcher_for(gid)
            # 1a) single-message check.
            verdict, trace = matcher.check(message.content)
            if verdict.flagged:
                await _enforce(bot, message, verdict, trace)
                return  # don't score a message we just removed

            # 1b) cross-message check (letter-per-message evasion).
            sv = bot.stream.feed(member.id, message.channel.id, message.id,
                                 message.content, matcher=matcher)
            if sv.flagged:
                await _enforce_stream(bot, message, sv)
                return

    return bot


_CATCHUP_MAX_AGE = 12 * 3600     # never scan more than 12h back
_CATCHUP_PER_CHANNEL = 50        # cap fetched messages per channel


async def _heartbeat(bot: CandorBot) -> None:
    """Record last-online per guild every few minutes so the offline catch-up knows
    the downtime window on the next reconnect."""
    await bot.wait_until_ready()
    while not bot.is_closed():
        await asyncio.sleep(300)
        if bot.db is None:
            continue
        for guild in list(bot.guilds):
            try:
                await bot.db.set_last_online(guild.id, time.time())
            except Exception as exc:
                log.info("heartbeat failed for %s: %s", guild.id, exc)


async def _catchup(bot: CandorBot) -> None:
    """On reconnect, scan messages that arrived while offline and recommend/remove
    the ones the filter would have caught — never retroactively timing anyone out."""
    await bot.wait_until_ready()
    if bot.db is None or not bot.cfg.features.moderation_enabled:
        return
    now = time.time()
    for guild in list(bot.guilds):
        try:
            row = await bot.db.get_guild_settings(guild.id)
            gs = await bot.settings_for(guild.id)
            last = row.get("last_online")
            if gs.catchup_mode == "off" or not last:
                continue   # disabled, or first run for this guild (nothing to catch up)
            since_dt = datetime.fromtimestamp(max(last, now - _CATCHUP_MAX_AGE), tz=timezone.utc)
            matcher = await bot.matcher_for(guild.id)
            hits = []
            for ch in guild.text_channels:
                perms = ch.permissions_for(guild.me)
                if not (perms.view_channel and perms.read_message_history):
                    continue
                try:
                    async for msg in ch.history(after=since_dt, limit=_CATCHUP_PER_CHANNEL):
                        if msg.author.bot:
                            continue
                        verdict, _ = matcher.check(msg.content)
                        if verdict.flagged:
                            hits.append((msg, verdict))
                except (discord.Forbidden, discord.HTTPException):
                    continue
            if hits:
                await _handle_catchup_hits(bot, guild, hits, gs.catchup_mode)
        except Exception as exc:
            log.error("catch-up failed for guild %s: %s", guild.id, exc)
    for guild in list(bot.guilds):   # mark caught-up so the window isn't re-scanned
        try:
            await bot.db.set_last_online(guild.id, time.time())
        except Exception:
            pass


async def _handle_catchup_hits(bot: CandorBot, guild, hits, mode: str) -> None:
    chan = await bot._modlog_channel(guild.id)
    if mode == "remove":
        removed = 0
        for msg, _ in hits:
            try:
                await msg.delete()
                removed += 1
            except (discord.Forbidden, discord.HTTPException):
                pass
        if chan is not None:
            await chan.send(embed=discord.Embed(
                title="🕒 Offline catch-up",
                description=f"Removed **{removed}** message(s) that arrived while I was "
                            f"offline — no timeouts applied (they posted during downtime).",
                color=0xCC8800))
        return
    # recommend (default): list suggested removals, take no action
    if chan is None:
        return
    lines = []
    for msg, verdict in hits[:20]:
        terms = ", ".join(sorted({mask_term(m.term) for m in verdict.matches}))
        lines.append(f"• [jump]({msg.jump_url}) — <@{msg.author.id}> ({terms})")
    e = discord.Embed(
        title="🕒 Offline catch-up — recommended removals",
        description="While I was offline, these messages would have been flagged. "
                    "Review and remove as you see fit — I took no action:\n\n" + "\n".join(lines),
        color=0xCC8800)
    if len(hits) > 20:
        e.set_footer(text=f"+{len(hits) - 20} more")
    await chan.send(embed=e)


def _mask(term: str) -> str:
    return mask_term(term)


async def _dm_rule(member, rule, action_str: str) -> None:
    """DM the actioned member the exact rule they broke. Fail-soft (DMs may be closed)."""
    if rule is None or not isinstance(member, discord.Member):
        return
    try:
        await member.send(
            f"Your message was removed under **{rule.id} — {rule.title}**.\n"
            f"> {rule.text}\n"
            f"_Action: {action_str}. If you believe this was a mistake, contact a moderator._"
        )
    except (discord.Forbidden, discord.HTTPException) as exc:
        log.info("Could not DM member about %s: %s", rule.id, exc)


def _fmt_duration(seconds: float) -> str:
    s = int(seconds)
    d, rem = divmod(s, 86400)
    h, rem = divmod(rem, 3600)
    m, _ = divmod(rem, 60)
    if d:
        return f"{d}d {h}h"
    if h:
        return f"{h}h {m}m"
    return f"{m}m"


def _status_embed(snapshot: dict) -> discord.Embed:
    """Render the sanitized public snapshot as a Discord embed. Input is already
    aggregate-only, so nothing here can expose a member or message."""
    t = snapshot["totals"]
    e = discord.Embed(
        title="🛡️ Moderation status",
        description="Live moderation health for this server — aggregate only, "
                    "no names and no message content.",
        color=0x2B8A3E,
    )
    up = snapshot.get("uptime_seconds")
    if up is not None:
        e.add_field(name="Uptime", value=_fmt_duration(up), inline=True)
    e.add_field(name="Actions (total)", value=str(t["actions_total"]), inline=True)
    e.add_field(name="Last 24h / 7d", value=f"{t['actions_24h']} / {t['actions_7d']}", inline=True)

    by_rule = "\n".join(
        f"**{r['id']} — {r['title']}** · {r['actions_total']} total "
        f"({r['actions_7d']} this week)"
        for r in snapshot["by_rule"]
    )
    e.add_field(name="Enforcement by rule", value=by_rule or "—", inline=False)

    book = "\n".join(f"**{r['id']}** {r['title']}: {r['text']}" for r in snapshot["rulebook"])
    if len(book) > 1000:
        book = book[:1000] + "…"
    e.add_field(name="Rulebook", value=book or "—", inline=False)
    return e


def _help_embed(cfg, rulebook) -> discord.Embed:
    """What the bot does + the commands available, adapting to the enabled features.

    INVARIANT: every command and user-facing behavior must be listed here AND in
    docs/WIKI.md, in the same change. tests/test_help.py fails if a registered
    command is missing from this embed.
    """
    e = discord.Embed(
        title="🛡️ Candor Bot — Help",
        description="Automatic, transparent moderation for this server.",
        color=0x5865F2,
    )
    e.add_field(
        name="What I do automatically",
        value=("• Catch slurs **and their evasions** — leetspeak, spacing, zero-width "
               "characters, homoglyphs, repeats, emoji-letters, even spelled out "
               "across messages.\n"
               "• **Detain, don't ban** — remove the message and time out the author; "
               "repeat offenders go to staff for review, and I never auto-ban.\n"
               "• **Cite the exact rule** for every action, in the mod-log and a DM to "
               "the member — a mute is never a mystery.\n"
               "• **Appeals** — `/appeal` to contest; a mod can overturn, which lifts "
               "the timeout and teaches me the false positive.\n"
               "• **Catch up after downtime** — on reconnect I review anything posted "
               "while I was offline."),
        inline=False,
    )
    cmds = [
        "**/status** — public moderation health + the rulebook (no names or content)",
        "**/insights** — Constellation analytics for your server · *mods*",
        "**/setup** `#channel` — set where actions are logged · *mods*",
        "**/config** — view or change moderation settings · *mods*",
        "**/wordlist** `add·remove·list·test·flagged·export` — manage & inspect banned words · *mods*",
        "**/allow** `word` — allowlist an innocent word · *mods*",
        "**/appeal** `reason` — contest an action taken against you",
        "**/appeals** · **/resolve** — review & resolve appeals · *mods*",
        "**/bug** `text` — report something that broke",
        "**/help** — this message",
    ]
    e.add_field(name="Commands", value="\n".join(cmds), inline=False)
    rules = ", ".join(f"{r.id} ({r.title})" for r in rulebook.rules)
    e.add_field(name="Active rules",
                value=(rules or "—") + " — see `/status` for the full text.", inline=False)
    if WIKI_URL:
        e.add_field(name="📖 Full guide", value=WIKI_URL, inline=False)
    e.set_footer(text="Mode: moderation")
    return e


async def _report_bug(webhook_url: str, *, description: str, guild: str,
                      user_id: int, version: str) -> None:
    """POST a bug report to the bot owner's support webhook. Raises on failure."""
    import httpx
    content = (f"🐞 **Bug report** · v{version}\n"
               f"**Server:** {guild}\n**Reporter:** <@{user_id}> (`{user_id}`)\n"
               f"> {description[:1500]}")
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.post(webhook_url, json={"content": content})
    if resp.status_code >= 400:
        raise RuntimeError(f"support webhook returned {resp.status_code}")


def _can_timeout(guild, member) -> bool:
    """Discord refuses to time out the server owner or anyone whose top role sits at
    or above the bot's. Detect that up front so we log a clean 'manual review' instead
    of a raw 403 — the message still gets deleted either way."""
    me = getattr(guild, "me", None)
    if me is None:
        return False
    if getattr(member, "id", None) == getattr(guild, "owner_id", None):
        return False
    my_pos = getattr(getattr(me, "top_role", None), "position", None)
    their_pos = getattr(getattr(member, "top_role", None), "position", None)
    if my_pos is None or their_pos is None:
        return True   # unknown hierarchy → attempt and let Discord decide
    return my_pos > their_pos


async def _enforce(bot: CandorBot, message: discord.Message, verdict, trace) -> None:
    """Delete + timeout + log + cite the rule. Fails loud if Discord rejects an action."""
    assert bot.db is not None
    gs = await bot.settings_for(message.guild.id)
    tier = verdict.tier or 1
    flag_only = tier == 2 and gs.tier2_flag_only
    rule = bot.rulebook.rule_for(category_for(tier))

    trace_dict = {
        "normalized": trace.normalized,
        "norm_steps": list(trace.norm_steps),
        "matches": [vars(m) for m in trace.matches],
        "tier": tier,
        "flag_only": flag_only,
        "rule_id": rule.id if rule else None,
        "context_signals": signals.compute_signals(message.content),
    }

    offenses = await bot.db.offense_count(message.guild.id, message.author.id)
    # Repeat offenders escalate to staff instead of another auto-timeout — and the
    # bot never auto-bans, so the heavy call is always a human's.
    repeat = not flag_only and offenses >= ESCALATE_AFTER_INCIDENTS

    actions: list[str] = []
    try:
        if not flag_only and gs.delete_on_match:
            await message.delete()
            actions.append("deleted")
        if repeat:
            actions.append(f"escalated to staff — repeat offender (incident #{offenses + 1})")
        elif not flag_only and isinstance(message.author, discord.Member):
            if _can_timeout(message.guild, message.author):
                seconds = gs.tier1_timeout if tier == 1 else gs.tier2_timeout
                await message.author.timeout(
                    timedelta(seconds=seconds),
                    reason=(f"{rule.id}: {rule.title}" if rule else f"Tier {tier} term match"))
                actions.append(f"timeout {seconds}s (incident #{offenses + 1})")
            else:
                actions.append("can't timeout — member outranks me → manual review")
        if flag_only:
            actions.append("flagged (no auto-action)")
    except discord.Forbidden as exc:
        # Fail loud: surface the missing-permission failure, don't swallow it.
        actions.append(f"ACTION FAILED (permissions): {exc}")
        log.error("Moderation action failed for %s: %s", message.author, exc)
    except discord.HTTPException as exc:
        actions.append(f"ACTION FAILED (http): {exc}")
        log.error("Moderation action failed for %s: %s", message.author, exc)

    action_str = ", ".join(actions)
    await bot.db.log_mod_action(message.guild.id, message.author.id, message.id, tier,
                                action_str, trace_dict)

    chan = await bot._modlog_channel(message.guild.id)
    if chan is not None:
        terms = ", ".join(sorted({_mask(m.term) for m in verdict.matches}))
        embed = discord.Embed(title="🛡️ Moderation action", color=0xCC2222)
        embed.add_field(name="Member", value=f"<@{message.author.id}>", inline=True)
        embed.add_field(name="Tier", value=str(tier), inline=True)
        embed.add_field(name="Rule", value=(f"{rule.id} — {rule.title}" if rule else "—"), inline=True)
        embed.add_field(name="Action", value=action_str or "none", inline=False)
        embed.add_field(name="Matched (masked)", value=terms or "—", inline=False)
        if trace.norm_steps:
            embed.add_field(name="De-obfuscation", value=", ".join(trace.norm_steps), inline=False)
        sig = signals.signal_line(message.content)
        if sig != "—":
            embed.add_field(name="Context signals", value=sig, inline=False)
        await chan.send(embed=embed)

    if not flag_only and "deleted" in action_str:
        await _dm_rule(message.author, rule, action_str)


async def _enforce_stream(bot: CandorBot, message: discord.Message, sv) -> None:
    """Act on a slur reconstructed across several rapid messages.

    Best-effort deletes every implicated message (we only hold their ids),
    times out the author, logs the reconstruction, and clears the buffer so the
    same run isn't re-flagged. Failures are surfaced, not swallowed.
    """
    assert bot.db is not None
    gs = await bot.settings_for(message.guild.id)
    tier = (sv.verdict.tier if sv.verdict else 1) or 1
    rule = bot.rulebook.rule_for(category_for(tier, stream=True))
    actions: list[str] = []

    # Delete each implicated message by id (current one we already have).
    for mid in sv.implicated_ids:
        try:
            target = message if mid == message.id else message.channel.get_partial_message(mid)
            await target.delete()
        except discord.NotFound:
            continue
        except (discord.Forbidden, discord.HTTPException) as exc:
            actions.append(f"delete {mid} FAILED: {exc}")
            log.error("Stream delete failed for %s: %s", mid, exc)
    actions.append(f"deleted {len(sv.implicated_ids)} fragments")

    try:
        if isinstance(message.author, discord.Member):
            if _can_timeout(message.guild, message.author):
                seconds = gs.tier1_timeout if tier == 1 else gs.tier2_timeout
                await message.author.timeout(
                    timedelta(seconds=seconds),
                    reason=(f"{rule.id}: {rule.title} (cross-message)" if rule
                            else "Cross-message term evasion"))
                actions.append(f"timeout {seconds}s")
            else:
                actions.append("can't timeout — member outranks me → manual review")
    except (discord.Forbidden, discord.HTTPException) as exc:
        actions.append(f"timeout FAILED: {exc}")
        log.error("Stream timeout failed for %s: %s", message.author, exc)

    bot.stream.reset(message.author.id, message.channel.id)

    trace_dict = {
        "kind": "cross-message",
        "reconstructed": sv.reconstructed,
        "fragments": sv.implicated_ids,
        "matches": [vars(m) for m in (sv.verdict.matches if sv.verdict else [])],
        "tier": tier,
        "rule_id": rule.id if rule else None,
    }
    action_str = ", ".join(actions)
    await bot.db.log_mod_action(message.guild.id, message.author.id, message.id, tier,
                                f"cross-message: {action_str}", trace_dict)

    chan = await bot._modlog_channel(message.guild.id)
    if chan is not None:
        embed = discord.Embed(title="🛡️ Cross-message evasion blocked", color=0xCC2222)
        masked = ", ".join(sorted({_mask(m.term)
                                   for m in (sv.verdict.matches if sv.verdict else [])}))
        embed.add_field(name="Member", value=f"<@{message.author.id}>", inline=True)
        embed.add_field(name="Tier", value=str(tier), inline=True)
        embed.add_field(name="Rule", value=(f"{rule.id} — {rule.title}" if rule else "—"), inline=True)
        embed.add_field(name="Matched (masked)", value=masked or "—", inline=False)
        embed.add_field(name="Fragments", value=str(len(sv.implicated_ids)), inline=True)
        embed.add_field(name="Action", value=action_str or "none", inline=False)
        await chan.send(embed=embed)

    if "deleted" in action_str:
        await _dm_rule(message.author, rule, action_str)


def register_commands(bot: CandorBot) -> None:
    cfg = bot.cfg

    @bot.tree.command(name="status",
                      description="Moderation health + the rulebook (public, sanitized).")
    async def status(interaction: discord.Interaction):
        assert bot.db is not None
        if not bot.rate.allow(interaction.user.id):
            await interaction.response.send_message(
                "⏳ Rate limit — try again shortly.", ephemeral=True)
            return
        snap = await public_status.generate(
            bot.db, bot.rulebook, interaction.guild_id, now=time.time(),
            started_at=bot.started_at)
        await interaction.response.send_message(embed=_status_embed(snap))

    @bot.tree.command(name="help",
                      description="What this bot does and the commands available.")
    async def help_cmd(interaction: discord.Interaction):
        await interaction.response.send_message(embed=_help_embed(bot.cfg, bot.rulebook))

    @bot.tree.command(name="bug", description="Report a bug or something that broke.")
    @app_commands.describe(description="What went wrong?")
    async def bug(interaction: discord.Interaction, description: str):
        if not bot.rate.allow(interaction.user.id):
            await interaction.response.send_message(
                "⏳ Rate limit — try again shortly.", ephemeral=True)
            return
        url = bot.cfg.support.webhook_url
        if not url:
            await interaction.response.send_message(
                "🐞 Bug reporting isn't set up on this instance yet.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            await _report_bug(url, description=description,
                              guild=f"{interaction.guild} ({interaction.guild_id})",
                              user_id=interaction.user.id, version=__version__)
            await interaction.followup.send(
                "🐞 Thanks — your report was sent to the dev.", ephemeral=True)
        except Exception as exc:
            log.error("bug report failed: %s", exc)
            await interaction.followup.send(
                "Couldn't submit right now — please try again later.", ephemeral=True)

    @bot.tree.command(name="setup",
                      description="Set up moderation for this server (Manage Server).")
    @app_commands.describe(mod_log="Channel where moderation actions will be logged")
    async def setup_cmd(interaction: discord.Interaction, mod_log: discord.TextChannel):
        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message(
                "🔒 You need the **Manage Server** permission.", ephemeral=True)
            return
        await bot.db.set_guild_settings(interaction.guild_id, mod_log_channel=mod_log.id)
        await interaction.response.send_message(
            f"✅ Set up — moderation actions will post to {mod_log.mention}. Make sure I can "
            f"**Send Messages** there. Tune timeouts and the mod role with `/config`.",
            ephemeral=True)

    @bot.tree.command(name="config",
                      description="View or change this server's moderation settings (Manage Server).")
    @app_commands.describe(preset="Enforcement level — a standard bundle of the settings below",
                           fuzz="Evasion-catch aggressiveness (more catches more, but more false positives)",
                           mod_log="Mod-log channel", mod_role="Moderator role",
                           tier1_timeout="Tier-1 timeout in seconds",
                           tier2_timeout="Tier-2 timeout in seconds",
                           flag_only="Tier-2: flag for review instead of auto-timeout",
                           delete="Remove the offending message from the channel on a match",
                           catchup="What to do with messages from while I was offline")
    @app_commands.choices(
        preset=[
            app_commands.Choice(name="relaxed — light touch, fewest false positives", value="relaxed"),
            app_commands.Choice(name="standard — balanced (recommended)", value="standard"),
            app_commands.Choice(name="strict — aggressive, zero-tolerance", value="strict"),
        ],
        fuzz=[
            app_commands.Choice(name="off — exact + obfuscation only", value="0"),
            app_commands.Choice(name="lenient — also catch fr#bnik-style swaps", value="1"),
            app_commands.Choice(name="aggressive — catch heavier evasions (more FPs)", value="2"),
        ],
        catchup=[
            app_commands.Choice(name="recommend — list suggested removals", value="recommend"),
            app_commands.Choice(name="remove — delete them (no timeout)", value="remove"),
            app_commands.Choice(name="off", value="off"),
        ],
    )
    async def config_cmd(interaction: discord.Interaction,
                         preset: app_commands.Choice[str] | None = None,
                         fuzz: app_commands.Choice[str] | None = None,
                         mod_log: discord.TextChannel | None = None,
                         mod_role: discord.Role | None = None,
                         tier1_timeout: int | None = None,
                         tier2_timeout: int | None = None,
                         flag_only: bool | None = None,
                         delete: bool | None = None,
                         catchup: app_commands.Choice[str] | None = None):
        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message(
                "🔒 You need the **Manage Server** permission.", ephemeral=True)
            return
        updates: dict = {}
        if preset is not None:
            updates.update(ENFORCEMENT_LEVELS[preset.value])   # bulk; individual knobs below override
        if mod_log is not None:
            updates["mod_log_channel"] = mod_log.id
        if mod_role is not None:
            updates["moderator_role"] = mod_role.id
        if tier1_timeout is not None:
            updates["tier1_timeout"] = max(0, tier1_timeout)
        if tier2_timeout is not None:
            updates["tier2_timeout"] = max(0, tier2_timeout)
        if flag_only is not None:
            updates["tier2_flag_only"] = 1 if flag_only else 0
        if delete is not None:
            updates["delete_on_match"] = 1 if delete else 0
        if catchup is not None:
            updates["catchup_mode"] = catchup.value
        if fuzz is not None:
            updates["fuzz_level"] = int(fuzz.value)
        if updates:
            await bot.db.set_guild_settings(interaction.guild_id, **updates)
            if "fuzz_level" in updates:
                bot.invalidate_matcher(interaction.guild_id)
        gs = await bot.settings_for(interaction.guild_id)
        e = discord.Embed(title="⚙️ Moderation settings", color=0x5865F2)
        e.add_field(name="Mod-log channel",
                    value=(f"<#{gs.mod_log_channel}>" if gs.mod_log_channel else "— not set —"),
                    inline=False)
        e.add_field(name="Moderator role",
                    value=(f"<@&{gs.moderator_role}>" if gs.moderator_role else "—"), inline=True)
        e.add_field(name="Tier-1 timeout", value=f"{gs.tier1_timeout}s", inline=True)
        e.add_field(name="Tier-2 timeout", value=f"{gs.tier2_timeout}s", inline=True)
        e.add_field(name="Tier-2 flag-only", value=("yes" if gs.tier2_flag_only else "no"), inline=True)
        e.add_field(name="Delete on match", value=("yes" if gs.delete_on_match else "no"), inline=True)
        e.add_field(name="Offline catch-up", value=gs.catchup_mode, inline=True)
        e.add_field(name="Evasion fuzz",
                    value={0: "off", 1: "lenient", 2: "aggressive"}.get(gs.fuzz_level, str(gs.fuzz_level)),
                    inline=True)
        await interaction.response.send_message(
            content="✅ Updated." if updates else None, embed=e, ephemeral=True)

    wordlist = app_commands.Group(
        name="wordlist", description="Manage this server's banned words (Manage Server).")

    @wordlist.command(name="add", description="Ban a term.")
    @app_commands.describe(term="Word to ban (plain spelling — the matcher de-obfuscates)",
                           hard="Auto delete + timeout (tier 1) instead of flag-for-review (tier 2)")
    async def wl_add(interaction: discord.Interaction, term: str, hard: bool = False):
        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message(
                "🔒 You need the **Manage Server** permission.", ephemeral=True)
            return
        await bot.db.add_guild_term(interaction.guild_id, term, "tier1" if hard else "tier2")
        bot.invalidate_matcher(interaction.guild_id)
        kind = "tier-1 (auto delete + timeout)" if hard else "tier-2 (flag for review)"
        await interaction.response.send_message(
            f"✅ Banned `{term.lower().strip()}` as {kind}.", ephemeral=True)

    @wordlist.command(name="remove", description="Stop flagging a term (yours, or a default).")
    @app_commands.describe(term="Word to stop flagging")
    async def wl_remove(interaction: discord.Interaction, term: str):
        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message(
                "🔒 You need the **Manage Server** permission.", ephemeral=True)
            return
        for k in ("tier1", "tier2"):
            await bot.db.remove_guild_term(interaction.guild_id, term, k)
        await bot.db.add_guild_term(interaction.guild_id, term, "remove")
        bot.invalidate_matcher(interaction.guild_id)
        await interaction.response.send_message(
            f"✅ `{term.lower().strip()}` will no longer be flagged here.", ephemeral=True)

    @wordlist.command(name="list", description="Show this server's wordlist customizations.")
    async def wl_list(interaction: discord.Interaction):
        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message(
                "🔒 You need the **Manage Server** permission.", ephemeral=True)
            return
        deltas = await bot.db.guild_terms(interaction.guild_id)
        by_kind: dict[str, list[str]] = {}
        for term, kind in deltas:
            by_kind.setdefault(kind, []).append(term)
        e = discord.Embed(title="📝 Wordlist customizations", color=0x5865F2,
                          description="These sit on top of the shipped default list.")
        e.add_field(
            name="Default list (shipped)",
            value=(f"{len(bot.base_tiers.get(1, ()))} tier-1 · "
                   f"{len(bot.base_tiers.get(2, ()))} tier-2 · "
                   f"{len(bot.base_allow)} allowlisted — not dumped here (it's a wall of "
                   f"slurs); use `/wordlist test` to check a specific word."),
            inline=False)
        labels = {"tier1": "Banned — auto", "tier2": "Banned — flag",
                  "allow": "Allowlisted", "remove": "Suppressed defaults"}
        for k, label in labels.items():
            vals = by_kind.get(k)
            if vals:
                e.add_field(name=label, value=", ".join(f"`{t}`" for t in vals[:40]), inline=False)
        if not deltas:
            e.add_field(name="—", value="No customizations yet — using the default list.",
                        inline=False)
        await interaction.response.send_message(embed=e, ephemeral=True)

    @wordlist.command(name="test",
                      description="Check whether a word or phrase would be flagged here.")
    @app_commands.describe(text="Text to test against this server's active list")
    async def wl_test(interaction: discord.Interaction, text: str):
        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message(
                "🔒 You need the **Manage Server** permission.", ephemeral=True)
            return
        matcher = await bot.matcher_for(interaction.guild_id)
        verdict, trace = matcher.check(text)
        if not verdict.flagged:
            await interaction.response.send_message(
                "✅ **Not flagged** — this wouldn't be caught by your current list.",
                ephemeral=True)
            return
        gs = await bot.settings_for(interaction.guild_id)
        if verdict.tier == 1:
            action = "auto delete + timeout"
        else:
            action = "flag for review" if gs.tier2_flag_only else "delete + timeout"
        terms = ", ".join(sorted({_mask(m.term) for m in verdict.matches}))
        steps = ", ".join(trace.norm_steps) or "none"
        await interaction.response.send_message(
            f"🚩 **Would be flagged** — tier {verdict.tier} → {action}\n"
            f"Matched (masked): {terms}\nDe-obfuscation applied: {steps}",
            ephemeral=True)

    @wordlist.command(name="flagged",
                      description="See which words have actually been caught in this server.")
    async def wl_flagged(interaction: discord.Interaction):
        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message(
                "🔒 You need the **Manage Server** permission.", ephemeral=True)
            return
        if not HAS_CONSTELLATION:
            await interaction.response.send_message(
                "📊 The analytics module (Constellation) isn't installed on this instance.",
                ephemeral=True)
            return
        rows = await bot.db.mod_log_since(interaction.guild_id, 0)   # all-time
        terms = flagged_terms(rows, top=30)
        if not terms:
            await interaction.response.send_message(
                "Nothing's been flagged yet.", ephemeral=True)
            return
        body = ", ".join(f"`{t}` ×{c}" for t, c in terms)
        e = discord.Embed(title="🚩 Words caught in this server",
                          description=body[:4000], color=0x5865F2)
        e.set_footer(text="Too aggressive for your community? /wordlist remove <word>")
        await interaction.response.send_message(embed=e, ephemeral=True)

    @wordlist.command(name="export",
                      description="Download this server's full active word list as a file.")
    async def wl_export(interaction: discord.Interaction):
        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message(
                "🔒 You need the **Manage Server** permission.", ephemeral=True)
            return
        t1, t2 = set(bot.base_tiers.get(1, set())), set(bot.base_tiers.get(2, set()))
        allow, removed = set(bot.base_allow), set()
        for term, kind in await bot.db.guild_terms(interaction.guild_id):
            {"tier1": t1, "tier2": t2, "allow": allow, "remove": removed}.get(kind, set()).add(term)
        t1 -= removed
        t2 -= removed
        text = ("# Candor Bot — active word list for this server\n"
                f"# tier-1 (auto-action): {len(t1)} · tier-2 (flag/broad): {len(t2)} · "
                f"allowlist: {len(allow)}\n\n"
                "## TIER 1 — auto delete + timeout\n" + "\n".join(sorted(t1)) +
                "\n\n## TIER 2 — broad list (flag or act)\n" + "\n".join(sorted(t2)) +
                "\n\n## ALLOWLIST — never flagged\n" + "\n".join(sorted(allow)) + "\n")
        f = discord.File(io.BytesIO(text.encode("utf-8")), filename="wordlist.txt")
        await interaction.response.send_message(
            "📄 Your server's full active word list (defaults + your changes). To swap in "
            "a better base list, edit `candorbot/wordlists/`; for one-off tweaks use "
            "`/wordlist add | remove | allow`.",
            file=f, ephemeral=True)

    bot.tree.add_command(wordlist)

    @bot.tree.command(name="allow",
                      description="Allowlist an innocent word so it never flags (Manage Server).")
    @app_commands.describe(word="An innocent word that's being wrongly caught")
    async def allow_cmd(interaction: discord.Interaction, word: str):
        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message(
                "🔒 You need the **Manage Server** permission.", ephemeral=True)
            return
        await bot.db.add_guild_term(interaction.guild_id, word, "allow")
        bot.invalidate_matcher(interaction.guild_id)
        await interaction.response.send_message(
            f"✅ `{word.lower().strip()}` is allowlisted — it won't be flagged.", ephemeral=True)

    @bot.tree.command(name="insights",
                      description="Constellation — moderation analytics for this server (Manage Server).")
    @app_commands.describe(member="Optional: drill into one member's record (bad-faith tracking)")
    async def insights_cmd(interaction: discord.Interaction,
                           member: discord.Member | None = None):
        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message(
                "🔒 You need the **Manage Server** permission.", ephemeral=True)
            return
        if not HAS_CONSTELLATION:
            await interaction.response.send_message(
                "📊 The analytics module (Constellation) isn't installed on this instance.",
                ephemeral=True)
            return
        now = time.time()
        window = now - 30 * 86400
        rows = await bot.db.mod_log_since(interaction.guild_id, window)
        apps = await bot.db.appeals_since(interaction.guild_id, window)
        if member is not None:
            mi = compute_member_insights(rows, apps, member.id, now, days=30)
            offenses = await bot.db.offense_count(interaction.guild_id, member.id)
            e = discord.Embed(title="🌌 Constellation — member record",
                              description=f"<@{member.id}> · last {mi.days} days · this server only.",
                              color=0x5865F2)
            if mi.incidents == 0 and offenses == 0:
                e.add_field(name="—", value="Clean — no moderation incidents on record.",
                            inline=False)
            else:
                e.add_field(name="Incidents (30d)", value=str(mi.incidents), inline=True)
                e.add_field(name="All-time", value=str(offenses), inline=True)
                remaining = ESCALATE_AFTER_INCIDENTS - offenses
                status = (f"{offenses}/{ESCALATE_AFTER_INCIDENTS} — {remaining} more → staff"
                          if remaining > 0 else "repeat offender — auto-escalates to staff")
                e.add_field(name="Ladder status", value=status, inline=True)
                e.add_field(name="By tier",
                            value=f"tier-1 (auto): {mi.by_tier.get(1, 0)} · "
                                  f"tier-2 (flag): {mi.by_tier.get(2, 0)}", inline=False)
                if mi.by_strategy:
                    evs = " · ".join(f"{k}: {v}" for k, v in
                                     sorted(mi.by_strategy.items(), key=lambda x: -x[1]))
                    e.add_field(name="Evasions attempted (intent signal)", value=evs, inline=False)
                if mi.appeals_filed:
                    e.add_field(name="Appeals",
                                value=f"{mi.appeals_filed} filed · "
                                      f"{mi.appeals_overturned} overturned", inline=True)
                if mi.span_days:
                    e.add_field(name="Active span", value=f"{mi.span_days:.1f} days", inline=True)
            e.set_footer(text="Local-first — this server's data only, never shared.")
            await interaction.response.send_message(embed=e, ephemeral=True)
            return
        ins = compute_insights(rows, apps, now, days=30)
        e = discord.Embed(title="🌌 Constellation — moderation insights",
                          description=f"Last {ins.days} days · this server only.", color=0x5865F2)
        if ins.total_actions == 0:
            e.add_field(name="—",
                        value="No moderation actions yet — insights build up as the bot works.",
                        inline=False)
            await interaction.response.send_message(embed=e, ephemeral=True)
            return
        e.add_field(name="Actions", value=str(ins.total_actions), inline=True)
        e.add_field(name="Members actioned", value=str(ins.distinct_members), inline=True)
        e.add_field(name="Repeat offenders", value=str(ins.repeat_offenders), inline=True)
        e.add_field(name="By tier",
                    value=f"tier-1 (auto): {ins.by_tier.get(1, 0)} · "
                          f"tier-2 (flag): {ins.by_tier.get(2, 0)}", inline=False)
        if ins.by_strategy:
            evs = " · ".join(f"{k}: {v}" for k, v in
                             sorted(ins.by_strategy.items(), key=lambda x: -x[1]))
            e.add_field(name="Evasions defeated", value=evs, inline=False)
        if ins.top_terms:
            e.add_field(name="Most caught (masked)",
                        value=" · ".join(f"{t} ×{c}" for t, c in ins.top_terms), inline=False)
        if ins.busiest_day:
            e.add_field(name="Busiest day",
                        value=f"{ins.busiest_day[0]} ({ins.busiest_day[1]})", inline=True)
        if ins.appeals_filed:
            e.add_field(name="Appeals",
                        value=f"{ins.appeals_filed} filed · {ins.appeals_overturned} overturned "
                              f"({ins.overturn_rate * 100:.0f}% — a false-positive signal)",
                        inline=False)
        e.set_footer(text="Local-first — computed on your server's own data, never shared.")
        await interaction.response.send_message(embed=e, ephemeral=True)

    @bot.tree.command(name="appeal", description="Contest a moderation action taken against you.")
    @app_commands.describe(reason="Why you think the action was a mistake")
    async def appeal_cmd(interaction: discord.Interaction, reason: str):
        if not bot.rate.allow(interaction.user.id):
            await interaction.response.send_message(
                "⏳ Rate limit — try again shortly.", ephemeral=True)
            return
        aid = await bot.db.add_appeal(interaction.guild_id, interaction.user.id, reason)
        chan = await bot._modlog_channel(interaction.guild_id)
        if chan is not None:
            e = discord.Embed(title="⚖️ Appeal", color=0xCC8800, description=reason[:600])
            e.add_field(name="From", value=f"<@{interaction.user.id}>", inline=True)
            e.add_field(name="Appeal #", value=str(aid), inline=True)
            e.set_footer(text=f"Resolve with /resolve appeal_id:{aid}")
            await chan.send(embed=e)
        await interaction.response.send_message(
            "⚖️ Your appeal was sent to the staff — you'll hear back on the outcome.",
            ephemeral=True)

    @bot.tree.command(name="appeals", description="List open appeals (Manage Server).")
    async def appeals_cmd(interaction: discord.Interaction):
        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message(
                "🔒 You need the **Manage Server** permission.", ephemeral=True)
            return
        rows = await bot.db.open_appeals(interaction.guild_id)
        if not rows:
            await interaction.response.send_message("No open appeals. ✅", ephemeral=True)
            return
        e = discord.Embed(title="⚖️ Open appeals", color=0xCC8800)
        for r in rows:
            e.add_field(
                name=f"#{r['id']}",
                value=f"<@{r['member_id']}>: {r['reason'][:200]}\n"
                      f"`/resolve appeal_id:{r['id']} decision:overturn`",
                inline=False)
        await interaction.response.send_message(embed=e, ephemeral=True)

    @bot.tree.command(name="resolve", description="Resolve an appeal (Manage Server).")
    @app_commands.describe(appeal_id="The appeal number (from /appeals)",
                           decision="Overturn (lift the timeout) or uphold (keep it)",
                           allow_word="Optional: allowlist a word that was a false positive")
    @app_commands.choices(decision=[
        app_commands.Choice(name="overturn — lift the timeout", value="overturn"),
        app_commands.Choice(name="uphold — keep the action", value="uphold"),
    ])
    async def resolve_cmd(interaction: discord.Interaction, appeal_id: int,
                          decision: app_commands.Choice[str],
                          allow_word: str | None = None):
        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message(
                "🔒 You need the **Manage Server** permission.", ephemeral=True)
            return
        ap = await bot.db.get_appeal(interaction.guild_id, appeal_id)
        if not ap or ap["status"] != "open":
            await interaction.response.send_message(
                "No open appeal with that number.", ephemeral=True)
            return
        status = "overturned" if decision.value == "overturn" else "upheld"
        await bot.db.resolve_appeal(interaction.guild_id, appeal_id, status, interaction.user.id)
        notes = []
        if decision.value == "overturn":
            try:
                member = await interaction.guild.fetch_member(ap["member_id"])
                await member.timeout(None, reason=f"Appeal #{appeal_id} overturned")
                notes.append("timeout lifted")
                try:
                    await member.send(
                        f"✅ Your appeal in **{interaction.guild.name}** was approved — "
                        "your timeout has been lifted.")
                except discord.HTTPException:
                    pass
            except discord.HTTPException as exc:
                notes.append(f"couldn't lift timeout ({exc})")
            if allow_word:
                await bot.db.add_guild_term(interaction.guild_id, allow_word, "allow")
                bot.invalidate_matcher(interaction.guild_id)
                notes.append(f"allowlisted `{allow_word.lower().strip()}`")
        tail = (" — " + ", ".join(notes)) if notes else ""
        await interaction.response.send_message(
            f"✅ Appeal #{appeal_id} **{status}**{tail}.", ephemeral=True)


def main() -> None:
    import argparse

    ap = argparse.ArgumentParser(prog="candorbot")
    ap.add_argument("--check", action="store_true",
                    help="validate config / wordlists / token and exit (no Discord connection)")
    args, _ = ap.parse_known_args()

    cfg_path = os.environ.get("CANDORBOT_CONFIG", "config.toml")
    token = os.environ.get("DISCORD_TOKEN")

    if args.check:
        from candorbot import preflight
        raise SystemExit(asyncio.run(preflight.run_cli(cfg_path, token)))

    if not token:
        raise SystemExit("DISCORD_TOKEN not set in the environment. See README.")
    cfg = load_config(cfg_path)
    bot = build_bot(cfg)
    register_commands(bot)
    bot.run(token)


if __name__ == "__main__":
    main()
