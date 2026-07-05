# Candor Bot — Guide

Automatic, transparent moderation for Discord. This is the canonical reference; the
in-Discord `/help` is the short version of it.

> **Maintaining this doc — the rule:** every new command or user-facing behavior is
> added to **both** `/help` (the `_help_embed` in `bot.py`) **and** this wiki, in the
> same change. `tests/test_help.py` fails if a registered command isn't in `/help`,
> so that half can't drift; keep this file in step by hand.

## What it does

- Catches slurs and their **evasions**: leetspeak (`b4d`), spacing (`b a d`),
  zero-width characters, homoglyphs (Cyrillic look-alikes), repeats (`baaaad`),
  regional-indicator emoji letters, and terms spelled across several messages.
- **Detains, doesn't ban.** It removes the message and times the author out; repeat
  offenders are escalated to staff for review; it **never auto-bans**.
- **Cites the exact rule** for every action — in the mod-log and a DM to the member.
- **Appeals**: a member can contest; a mod can overturn, which lifts the timeout and
  teaches the filter the false positive.
- **Catches up after downtime**: on reconnect it reviews anything posted while it was
  offline.

## Quick start

1. Invite the bot — it needs **Manage Messages**, **Moderate Members**, and
   **Read/Send Messages**.
2. Drag its role **above** the members it should moderate. Discord blocks acting on
   anyone with an equal or higher role, and never the server owner.
3. `/setup #mod-log` — pick a **private** channel for action logs.
4. Done — it's moderating with safe defaults.

## Commands

`mods` = the **Manage Server** permission.

| Command | Who | What |
|---|---|---|
| `/help` | everyone | This help |
| `/status` | everyone | Public moderation health + the rulebook (no names/content) |
| `/insights [member]` | mods | Server analytics, or one member's record (local-first) |
| `/appeal <reason>` | everyone | Contest an action taken against you |
| `/bug <text>` | everyone | Report something that broke |
| `/setup #channel` | mods | Set the mod-log channel |
| `/config …` | mods | View/change settings (below) |
| `/wordlist add·remove·list·test` | mods | Manage banned words; `test` checks if a word would be flagged |
| `/allow <word>` | mods | Allowlist an innocent word |
| `/appeals` | mods | List open appeals |
| `/resolve <id> overturn·uphold [allow_word]` | mods | Resolve an appeal |

## Configuration (`/config`)

The quickest way to set a posture is a **preset** — a standard bundle of the knobs,
ordered by aggression:

- `preset: relaxed` — light touch, fewest false positives
- `preset: standard` — balanced (recommended)
- `preset: strict` — aggressive, zero-tolerance

Then fine-tune any individual knob (all per-server, changeable anytime):

- `mod_log:` — channel where actions are posted
- `mod_role:` — the moderator role
- `tier1_timeout:` / `tier2_timeout:` — mute durations (seconds)
- `flag_only:` — tier-2 flags for review instead of auto-acting
- `delete:` — remove the offending message, or leave it
- `fuzz:` — evasion-catch aggressiveness: `off` (exact + obfuscation only) /
  `lenient` (also catches `fr#bnik`-style symbol swaps) / `aggressive` (heavier
  evasions, more false positives)
- `catchup:` — offline catch-up: `recommend` (list suggestions) / `remove` (delete,
  no timeout) / `off`

A preset just writes these in bulk; an individual knob overrides it afterward
(e.g. `preset: strict fuzz: lenient`).

## How moderation works

- **Tier 1** (severe — slurs): strict, obfuscation-tolerant match → auto-action.
- **Tier 2** (broad — the public bad-words list): substring match → **flag for
  review** by default (no auto-mute), because broad lists false-positive.
- **Allowlist** suppresses innocent words that contain a banned substring
  (Scunthorpe protection — e.g. "class", "assess").
- **Escalation ladder**: the first incidents are detained (timeout); after a few, the
  bot stops auto-acting and escalates the repeat offender to staff. It never bans.
- **Role hierarchy**: it deletes regardless of rank, but can't time out anyone who
  outranks it (or the owner) — those become "manual review" in the mod-log.

## Appeals

A member runs `/appeal <reason>`; it's posted to the mod-log. A mod runs
`/resolve <id> overturn|uphold [allow_word]`:

- **overturn** lifts the timeout, DMs the member, and (optionally) allowlists the word
  that misfired — so the filter learns.
- **uphold** keeps the action.

## Word lists & false positives

The default lists ship as plain-text files in `candorbot/wordlists/` (one term per
line, `#` for comments) — `tier1.local.txt` (severe, auto-action), `default_tier2.txt`
(the broad public list), and the allowlist. Per-server changes live in the bot's
database, not the files.

- `/wordlist list` — your server's customizations plus the default-list counts.
- `/wordlist flagged` — the words actually caught in your server, with counts (unmasked,
  mods only) — so you can see what's triggering and prune what's too aggressive.
- `/wordlist export` — download the full active list (tier-1, tier-2, allowlist) as a
  file, for review or to compare against a list you like better.
- `/wordlist test <text>` — checks whether a word or phrase would be flagged, at what
  tier, and how it de-obfuscated.
- `/wordlist add|remove` adjusts the banned list per server; `/allow` whitelists an
  innocent word. To swap the whole base list, edit the files in `candorbot/wordlists/`.

## Transparency

`/status` shows aggregate moderation health and the full rulebook with **no names,
message content, or raw terms** — safe to run in a public channel.

## Constellation (analytics)

`/insights` (mods) turns your server's own moderation record into a snapshot — total
actions, breakdown by tier, evasions defeated, most-caught terms (masked), busiest
day, repeat offenders, and your appeal overturn rate (a false-positive signal). It's
**local-first**: computed entirely on your server's own data, and never shared.

`/insights member:@someone` drills into one member's record — incidents, the evasions
they attempted (an intent signal), their ladder status, and appeals — for tracking
bad-faith actors directly. Same local-first guarantee.

## Troubleshooting

- **"can't timeout — outranks me"** — the member's top role is at or above the bot's
  (or they're the owner). Raise the bot's role. Deletes still work either way.
- **A normal word got flagged** — `/allow <word>`, or `/wordlist remove <word>`.
- **Bot isn't acting** — confirm it has Manage Messages + Moderate Members and that
  moderation is on; `/status` shows it's alive.
