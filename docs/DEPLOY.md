# Deploying Candor Bot — v1 (moderation MVP)

v1 is the **moderation filter only**: it detects slurs and their obfuscations
(leetspeak, spacing, zero-width chars, homoglyphs, repeats, and letter-per-message
spelling), deletes the message, times the author out, and logs the action — with a
full audit trace — to a mod channel. It needs **no LLM / GPU**: just Python and a
Discord token.

## 1. Prerequisites

- Python 3.11+
- A Discord bot application + token (https://discord.com/developers/applications)
- A box that can stay running (the bot is a long-lived process)

```bash
pip install -r requirements.txt        # discord.py, aiosqlite, httpx
```

## 2. Create the bot in Discord

1. Developer Portal → New Application → **Bot** → copy the token.
2. **Privileged Gateway Intents** → enable **Message Content Intent**.
3. **OAuth2 → URL Generator**: scopes `bot` + `applications.commands`; bot
   permissions: **Manage Messages** (delete), **Moderate Members** (timeout),
   **View Channels**, **Read Message History**. Invite the bot with that URL.
4. Make sure the bot's role is **above** the roles it must action, or Discord will
   reject the timeout (the bot logs that failure loudly rather than hiding it).

## 3. Configure

```bash
cp config.example.toml config.toml
```

Fill in `config.toml` (IDs are right-click → *Copy ID* with Developer Mode on):

- `[features]` — keep `moderation_enabled = true`.
- `[guild] guild_id` — your server id (makes slash sync instant; not strictly needed
  in moderation-only mode since there are no slash commands).
- `[channels] mod_log` — the channel where actions are posted for mods.
- `[roles] moderator` — your mod role.
- `[moderation]` — timeout durations; `tier2_flag_only = true` makes tier-2 matches
  *flag for review* instead of auto-timeout (gentler default for borderline lists).

The token is **not** in the file — set it in the environment:

```bash
export DISCORD_TOKEN="your-token"      # PowerShell: $env:DISCORD_TOKEN = "..."
```

## 4. Supply real wordlists (the one load-bearing step)

The repo ships only harmless `*.example.txt` placeholders. **Until you add real
lists the filter is a no-op.** Create, one plain spelling per line, lowercase:

- `candorbot/wordlists/tier1.local.txt` — hard slurs (24h timeout)
- `candorbot/wordlists/tier2.local.txt` — borderline / contextual (1h timeout)

These are gitignored. You only list *plain* spellings — the matcher de-obfuscates,
so `n1gg3r`, `n.i.g.g.e.r`, and `n i g g e r` are all caught from one root.
Edit `candorbot/wordlists/allowlist.txt` to whitelist innocent words your community
uses that happen to contain a banned substring (the "Scunthorpe problem").

## 5. Pre-flight, then run

```bash
python bot.py --check     # validates config, wordlists, token, intents; exits non-zero on any ERROR
python bot.py             # go live
```

`--check` is safe to gate a deploy on. The check you must not ignore: a **wordlists**
WARN means you're about to run a filter that catches nothing.

## 6. Keep it running

It's a single process with a local SQLite file (`candorbot.sqlite3`) holding the
mod-log. Run it under `systemd`, `pm2`, `screen`/`tmux`, or a container — anything
that restarts it on reboot. The DB persists the audit trail across restarts.

## Day-to-day on Windows (helper scripts)

Three PowerShell scripts make the local loop one command each. They pull the
token from Bitwarden (item `candor-bot`) so you never re-paste it:

- **`.\run.ps1`** — pre-flight check, then start the bot (Ctrl+C to stop).
- **`.\restart.ps1`** — the *update* button: stops a running bot and restarts it
  on the current code. Run it after any code change. **No DB reset needed** — new
  tables auto-create on start and the mod-log persists across restarts.
- **`.\dash.ps1`** — run the operator dashboard (http://127.0.0.1:8344) in its own
  terminal.

So the whole update loop is: change code → **`.\restart.ps1`**. That's it.
