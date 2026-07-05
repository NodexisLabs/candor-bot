"""Async SQLite storage (aiosqlite). Single local file, no server.

Multi-tenant: every row is scoped to a ``guild_id`` so one bot serves many
servers without their data ever mixing — every query filters by guild, and
``purge_guild`` wipes a server cleanly when the bot is removed. Holds the
moderation log (actions with their traces), per-guild settings and wordlist
overrides, member records, and appeals. Traces are stored as JSON so any past
decision can be re-audited.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass

import aiosqlite

# A member can be in many servers, so members/ratings are keyed by (guild_id,
# member_id). message_id and the autoincrement ids are globally unique already;
# they still carry guild_id so everything is guild-scoped and guild-purgeable.
SCHEMA = """
CREATE TABLE IF NOT EXISTS members (
    guild_id    INTEGER NOT NULL,
    member_id   INTEGER NOT NULL,
    display     TEXT,
    opted_in    INTEGER NOT NULL DEFAULT 0,   -- profiling/scoring outside ranked
    first_seen  REAL NOT NULL,
    PRIMARY KEY (guild_id, member_id)
);

CREATE TABLE IF NOT EXISTS messages (
    message_id  INTEGER PRIMARY KEY,
    guild_id    INTEGER NOT NULL,
    author_id   INTEGER NOT NULL,
    channel_id  INTEGER NOT NULL,
    content     TEXT NOT NULL,
    ts          REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_guild_author ON messages(guild_id, author_id);

CREATE TABLE IF NOT EXISTS judgments (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id    INTEGER NOT NULL,
    message_id  INTEGER NOT NULL,
    author_id   INTEGER NOT NULL,
    delta       REAL NOT NULL,
    escalated   INTEGER NOT NULL DEFAULT 0,
    trace_json  TEXT NOT NULL,
    ts          REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_judgments_guild_author ON judgments(guild_id, author_id);

CREATE TABLE IF NOT EXISTS ratings (
    guild_id     INTEGER NOT NULL,
    member_id    INTEGER NOT NULL,
    rating       REAL NOT NULL,
    last_active  REAL NOT NULL,
    PRIMARY KEY (guild_id, member_id)
);

CREATE TABLE IF NOT EXISTS debates (
    guild_id     INTEGER NOT NULL,
    context_id   TEXT NOT NULL,
    format_tag   TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'open',   -- open | closed
    opened_ts    REAL NOT NULL,
    closed_ts    REAL,
    PRIMARY KEY (guild_id, context_id)
);

CREATE TABLE IF NOT EXISTS mod_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id    INTEGER NOT NULL,
    member_id   INTEGER NOT NULL,
    message_id  INTEGER,
    tier        INTEGER,
    action      TEXT NOT NULL,
    trace_json  TEXT NOT NULL,
    ts          REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_modlog_guild ON mod_log(guild_id);
CREATE INDEX IF NOT EXISTS idx_modlog_guild_member ON mod_log(guild_id, member_id);

CREATE TABLE IF NOT EXISTS guild_settings (
    guild_id            INTEGER PRIMARY KEY,
    mod_log_channel     INTEGER,   -- NULL on any column = use the instance default
    escalations_channel INTEGER,
    ranked_channel      INTEGER,
    moderator_role      INTEGER,
    tier1_timeout       INTEGER,
    tier2_timeout       INTEGER,
    delete_on_match     INTEGER,
    tier2_flag_only     INTEGER,
    fuzz_level          INTEGER,   -- 0 off | 1 lenient | 2 aggressive (symbol-evasion catch)
    catchup_mode        TEXT,      -- off | recommend | remove (default recommend)
    last_online         REAL,      -- heartbeat; the offline catch-up scans the gap
    updated_ts          REAL
);

CREATE TABLE IF NOT EXISTS guild_terms (
    guild_id  INTEGER NOT NULL,
    term      TEXT NOT NULL,
    kind      TEXT NOT NULL,   -- tier1 | tier2 | allow | remove (a suppressed default)
    PRIMARY KEY (guild_id, term, kind)
);
CREATE INDEX IF NOT EXISTS idx_guild_terms ON guild_terms(guild_id);

CREATE TABLE IF NOT EXISTS appeals (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id    INTEGER NOT NULL,
    member_id   INTEGER NOT NULL,
    reason      TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'open',   -- open | overturned | upheld
    created_ts  REAL NOT NULL,
    resolved_ts REAL,
    resolver_id INTEGER
);
CREATE INDEX IF NOT EXISTS idx_appeals_guild_status ON appeals(guild_id, status);
"""


@dataclass
class Database:
    conn: aiosqlite.Connection

    @classmethod
    async def open(cls, path: str) -> "Database":
        conn = await aiosqlite.connect(path)
        conn.row_factory = aiosqlite.Row
        await conn.executescript(SCHEMA)
        # Idempotent column migrations — CREATE TABLE IF NOT EXISTS won't add
        # columns to a table that already exists, so older DBs upgrade here.
        for stmt in (
            "ALTER TABLE guild_settings ADD COLUMN catchup_mode TEXT",
            "ALTER TABLE guild_settings ADD COLUMN last_online REAL",
            "ALTER TABLE guild_settings ADD COLUMN fuzz_level INTEGER",
        ):
            try:
                await conn.execute(stmt)
            except Exception:
                pass   # column already exists
        await conn.commit()
        return cls(conn)

    async def close(self) -> None:
        await self.conn.close()

    # --- members / opt-in -----------------------------------------------------

    async def ensure_member(self, guild_id: int, member_id: int, display: str) -> None:
        await self.conn.execute(
            "INSERT INTO members(guild_id, member_id, display, first_seen) VALUES(?,?,?,?) "
            "ON CONFLICT(guild_id, member_id) DO UPDATE SET display=excluded.display",
            (guild_id, member_id, display, time.time()),
        )
        await self.conn.commit()

    async def set_optin(self, guild_id: int, member_id: int, opted_in: bool) -> None:
        await self.conn.execute(
            "UPDATE members SET opted_in=? WHERE guild_id=? AND member_id=?",
            (1 if opted_in else 0, guild_id, member_id),
        )
        await self.conn.commit()

    async def is_opted_in(self, guild_id: int, member_id: int) -> bool:
        async with self.conn.execute(
            "SELECT opted_in FROM members WHERE guild_id=? AND member_id=?",
            (guild_id, member_id),
        ) as cur:
            row = await cur.fetchone()
        return bool(row and row["opted_in"])

    # --- messages -------------------------------------------------------------

    async def store_message(self, guild_id: int, message_id: int, author_id: int,
                            channel_id: int, content: str, ts: float) -> None:
        await self.conn.execute(
            "INSERT OR REPLACE INTO messages(message_id, guild_id, author_id, channel_id, content, ts) "
            "VALUES(?,?,?,?,?,?)",
            (message_id, guild_id, author_id, channel_id, content, ts),
        )
        await self.conn.commit()

    async def messages_for(self, guild_id: int, author_id: int,
                           limit: int = 200) -> list[aiosqlite.Row]:
        async with self.conn.execute(
            "SELECT message_id, content, ts FROM messages "
            "WHERE guild_id=? AND author_id=? ORDER BY ts DESC LIMIT ?",
            (guild_id, author_id, limit),
        ) as cur:
            return list(await cur.fetchall())

    async def purge_member(self, guild_id: int, member_id: int) -> int:
        """Right-to-be-forgotten: delete this member's content + scores in this guild."""
        cur = await self.conn.execute(
            "DELETE FROM messages WHERE guild_id=? AND author_id=?", (guild_id, member_id))
        deleted = cur.rowcount
        await self.conn.execute(
            "DELETE FROM judgments WHERE guild_id=? AND author_id=?", (guild_id, member_id))
        await self.conn.execute(
            "DELETE FROM ratings WHERE guild_id=? AND member_id=?", (guild_id, member_id))
        await self.conn.execute(
            "DELETE FROM members WHERE guild_id=? AND member_id=?", (guild_id, member_id))
        await self.conn.commit()
        return deleted

    async def purge_older_than(self, guild_id: int, cutoff_ts: float) -> int:
        cur = await self.conn.execute(
            "DELETE FROM messages WHERE guild_id=? AND ts < ?", (guild_id, cutoff_ts))
        await self.conn.commit()
        return cur.rowcount

    async def purge_guild(self, guild_id: int) -> None:
        """Delete ALL of a guild's data — used when the bot is removed from a server."""
        for table in ("messages", "judgments", "ratings", "members", "debates",
                      "mod_log", "guild_settings", "guild_terms", "appeals"):
            await self.conn.execute(f"DELETE FROM {table} WHERE guild_id=?", (guild_id,))
        await self.conn.commit()

    # --- judgments ------------------------------------------------------------

    async def store_judgment(self, guild_id: int, message_id: int, author_id: int,
                            delta: float, escalated: bool, trace: dict) -> None:
        await self.conn.execute(
            "INSERT INTO judgments(guild_id, message_id, author_id, delta, escalated, trace_json, ts) "
            "VALUES(?,?,?,?,?,?,?)",
            (guild_id, message_id, author_id, delta, 1 if escalated else 0,
             json.dumps(trace), time.time()),
        )
        await self.conn.commit()

    async def recent_judgments(self, guild_id: int, author_id: int,
                               limit: int = 5) -> list[aiosqlite.Row]:
        async with self.conn.execute(
            "SELECT delta, escalated, trace_json, ts FROM judgments "
            "WHERE guild_id=? AND author_id=? ORDER BY ts DESC LIMIT ?",
            (guild_id, author_id, limit),
        ) as cur:
            return list(await cur.fetchall())

    async def judgments_by_message(self, guild_id: int, author_id: int) -> dict[int, dict]:
        """Latest candor judgment per message for this author (message_id -> fields).

        Used by the live dossier to bucket each stored message. A message can be
        re-judged; rows are read oldest-first so the most recent wins.
        """
        async with self.conn.execute(
            "SELECT message_id, delta, escalated, trace_json FROM judgments "
            "WHERE guild_id=? AND author_id=? ORDER BY id ASC",
            (guild_id, author_id),
        ) as cur:
            rows = await cur.fetchall()
        return {
            r["message_id"]: {"delta": r["delta"], "escalated": r["escalated"],
                              "trace_json": r["trace_json"]}
            for r in rows
        }

    # --- ratings --------------------------------------------------------------

    async def get_rating(self, guild_id: int, member_id: int) -> aiosqlite.Row | None:
        async with self.conn.execute(
            "SELECT member_id, rating, last_active FROM ratings "
            "WHERE guild_id=? AND member_id=?",
            (guild_id, member_id),
        ) as cur:
            return await cur.fetchone()

    async def upsert_rating(self, guild_id: int, member_id: int, rating: float,
                            last_active: float) -> None:
        await self.conn.execute(
            "INSERT INTO ratings(guild_id, member_id, rating, last_active) VALUES(?,?,?,?) "
            "ON CONFLICT(guild_id, member_id) DO UPDATE SET rating=excluded.rating, "
            "last_active=excluded.last_active",
            (guild_id, member_id, rating, last_active),
        )
        await self.conn.commit()

    async def leaderboard(self, guild_id: int, limit: int = 20) -> list[aiosqlite.Row]:
        async with self.conn.execute(
            "SELECT r.member_id, r.rating, m.display FROM ratings r "
            "LEFT JOIN members m ON m.guild_id = r.guild_id AND m.member_id = r.member_id "
            "WHERE r.guild_id=? ORDER BY r.rating DESC LIMIT ?",
            (guild_id, limit),
        ) as cur:
            return list(await cur.fetchall())

    # --- debates --------------------------------------------------------------

    async def open_debate(self, guild_id: int, context_id: str, format_tag: str) -> None:
        await self.conn.execute(
            "INSERT OR REPLACE INTO debates(guild_id, context_id, format_tag, status, opened_ts) "
            "VALUES(?,?,?, 'open', ?)",
            (guild_id, context_id, format_tag, time.time()),
        )
        await self.conn.commit()

    async def close_debate(self, guild_id: int, context_id: str) -> None:
        await self.conn.execute(
            "UPDATE debates SET status='closed', closed_ts=? WHERE guild_id=? AND context_id=?",
            (time.time(), guild_id, context_id),
        )
        await self.conn.commit()

    # --- mod log --------------------------------------------------------------

    async def log_mod_action(self, guild_id: int, member_id: int, message_id: int | None,
                            tier: int | None, action: str, trace: dict) -> None:
        await self.conn.execute(
            "INSERT INTO mod_log(guild_id, member_id, message_id, tier, action, trace_json, ts) "
            "VALUES(?,?,?,?,?,?,?)",
            (guild_id, member_id, message_id, tier, action, json.dumps(trace), time.time()),
        )
        await self.conn.commit()

    async def mod_log_for(self, guild_id: int, member_id: int,
                          limit: int = 200) -> list[aiosqlite.Row]:
        """This member's moderation actions in this guild — the dossier's bannable history.

        Slur hits are deleted before they're stored as messages, so the live
        dossier reconstructs them from here (the trace holds the normalized text
        + matched terms).
        """
        async with self.conn.execute(
            "SELECT message_id, tier, action, trace_json, ts FROM mod_log "
            "WHERE guild_id=? AND member_id=? ORDER BY ts DESC LIMIT ?",
            (guild_id, member_id, limit),
        ) as cur:
            return list(await cur.fetchall())

    async def mod_log_tier_ts(self, guild_id: int) -> list[tuple[int | None, float]]:
        """The PUBLISH-SAFE projection of a guild's mod log: only ``(tier, ts)`` per action.

        Deliberately selects no member id, message id, action string, or trace —
        so the public snapshot built from this physically cannot leak who or what.
        """
        async with self.conn.execute(
            "SELECT tier, ts FROM mod_log WHERE guild_id=? ORDER BY ts ASC",
            (guild_id,),
        ) as cur:
            return [(r["tier"], r["ts"]) for r in await cur.fetchall()]

    async def offense_count(self, guild_id: int, member_id: int) -> int:
        """Prior moderation incidents logged for this member in this guild — the
        escalation ladder uses it to escalate repeat offenders to staff."""
        async with self.conn.execute(
            "SELECT COUNT(*) c FROM mod_log WHERE guild_id=? AND member_id=?",
            (guild_id, member_id),
        ) as cur:
            return (await cur.fetchone())["c"]

    async def mod_log_since(self, guild_id: int, since_ts: float) -> list[dict]:
        """Recent moderation actions for analytics (Constellation)."""
        async with self.conn.execute(
            "SELECT member_id, tier, action, trace_json, ts FROM mod_log "
            "WHERE guild_id=? AND ts>=?", (guild_id, since_ts),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def appeals_since(self, guild_id: int, since_ts: float) -> list[dict]:
        """Recent appeals (any status) for analytics — created_ts aliased to ts."""
        async with self.conn.execute(
            "SELECT member_id, status, created_ts AS ts FROM appeals "
            "WHERE guild_id=? AND created_ts>=?", (guild_id, since_ts),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    # --- per-guild settings ---------------------------------------------------

    _SETTING_COLUMNS = ("mod_log_channel", "escalations_channel", "ranked_channel",
                        "moderator_role", "tier1_timeout", "tier2_timeout",
                        "delete_on_match", "tier2_flag_only", "catchup_mode", "fuzz_level")

    async def get_guild_settings(self, guild_id: int) -> dict:
        """This guild's stored settings (only the columns it has set); {} if none."""
        async with self.conn.execute(
            "SELECT * FROM guild_settings WHERE guild_id=?", (guild_id,)
        ) as cur:
            row = await cur.fetchone()
        return dict(row) if row else {}

    async def set_guild_settings(self, guild_id: int, **values) -> None:
        """Upsert the provided settings for a guild. Column names are whitelisted."""
        cols = [k for k in values if k in self._SETTING_COLUMNS]
        if not cols:
            return
        await self.conn.execute(
            "INSERT OR IGNORE INTO guild_settings(guild_id) VALUES(?)", (guild_id,))
        assignments = ", ".join(f"{c}=?" for c in cols)   # cols whitelisted above
        params = [values[c] for c in cols] + [time.time(), guild_id]
        await self.conn.execute(
            f"UPDATE guild_settings SET {assignments}, updated_ts=? WHERE guild_id=?", params)
        await self.conn.commit()

    async def set_last_online(self, guild_id: int, ts: float) -> None:
        """Heartbeat: record when the bot was last alive for this guild (the offline
        catch-up scans messages newer than this on reconnect)."""
        await self.conn.execute(
            "INSERT INTO guild_settings(guild_id, last_online) VALUES(?,?) "
            "ON CONFLICT(guild_id) DO UPDATE SET last_online=excluded.last_online",
            (guild_id, ts))
        await self.conn.commit()

    # --- per-guild wordlist deltas --------------------------------------------

    _TERM_KINDS = ("tier1", "tier2", "allow", "remove")

    async def add_guild_term(self, guild_id: int, term: str, kind: str) -> None:
        """Add a per-guild term: a banned term (tier1/tier2), an allowlist word, or
        a 'remove' marker that suppresses a shipped-default term."""
        if kind not in self._TERM_KINDS:
            raise ValueError(f"unknown term kind: {kind}")
        await self.conn.execute(
            "INSERT OR IGNORE INTO guild_terms(guild_id, term, kind) VALUES(?,?,?)",
            (guild_id, term.lower().strip(), kind))
        await self.conn.commit()

    async def remove_guild_term(self, guild_id: int, term: str, kind: str) -> int:
        cur = await self.conn.execute(
            "DELETE FROM guild_terms WHERE guild_id=? AND term=? AND kind=?",
            (guild_id, term.lower().strip(), kind))
        await self.conn.commit()
        return cur.rowcount

    async def guild_terms(self, guild_id: int) -> list[tuple[str, str]]:
        """This guild's wordlist deltas as (term, kind) pairs."""
        async with self.conn.execute(
            "SELECT term, kind FROM guild_terms WHERE guild_id=?", (guild_id,)
        ) as cur:
            return [(r["term"], r["kind"]) for r in await cur.fetchall()]

    # --- appeals --------------------------------------------------------------

    async def add_appeal(self, guild_id: int, member_id: int, reason: str) -> int:
        cur = await self.conn.execute(
            "INSERT INTO appeals(guild_id, member_id, reason, created_ts) VALUES(?,?,?,?)",
            (guild_id, member_id, reason, time.time()))
        await self.conn.commit()
        return cur.lastrowid

    async def open_appeals(self, guild_id: int, limit: int = 25) -> list[aiosqlite.Row]:
        async with self.conn.execute(
            "SELECT id, member_id, reason, created_ts FROM appeals "
            "WHERE guild_id=? AND status='open' ORDER BY created_ts ASC LIMIT ?",
            (guild_id, limit),
        ) as cur:
            return list(await cur.fetchall())

    async def get_appeal(self, guild_id: int, appeal_id: int) -> dict | None:
        async with self.conn.execute(
            "SELECT * FROM appeals WHERE guild_id=? AND id=?", (guild_id, appeal_id)
        ) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def resolve_appeal(self, guild_id: int, appeal_id: int, status: str,
                             resolver_id: int) -> bool:
        """Mark an open appeal overturned/upheld. Returns False if it wasn't open."""
        cur = await self.conn.execute(
            "UPDATE appeals SET status=?, resolved_ts=?, resolver_id=? "
            "WHERE guild_id=? AND id=? AND status='open'",
            (status, time.time(), resolver_id, guild_id, appeal_id))
        await self.conn.commit()
        return cur.rowcount > 0
