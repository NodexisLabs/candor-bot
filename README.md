# Candor Bot

Transparent, obfuscation-resistant Discord moderation. Every action cites the exact
rule, members can appeal, and the bot never auto-bans.

## What it does

- Catches slurs **and their evasions** — leetspeak, spacing, zero-width characters,
  homoglyphs, repeats, emoji-letters, symbol swaps (`fr#bnik`), and terms spelled
  across several messages.
- **Detains, doesn't ban** — progressive timeouts; repeat offenders escalate to human
  staff; it never issues an automatic ban.
- **Cites the rule** for every action, in the mod-log and a DM to the member.
- **Appeals** — `/appeal` → mod review → an overturn lifts the timeout *and* teaches
  the filter the false positive.
- **Per-server** — enforcement presets (relaxed / standard / strict), a tunable
  evasion-catch dial, custom word lists, offline catch-up.
- **Transparent** — `/status` shows sanitized health + the rulebook; `/help` lists
  every command; `docs/WIKI.md` is the full guide.

## Design principles

- **Every decision returns a trace.** Moderation hits carry an auditable explanation
  (stored as JSON) — what matched, how it de-obfuscated, which rule applied.
- **Fail loud.** A failed action is logged, never silently swallowed; a member the bot
  can't action (they outrank it) is flagged for manual review, not dropped.
- **Detain, don't ban; humans make the heavy calls.** The bot slows things down and
  surfaces them; bans and repeat-offender decisions stay a person's.
- **Inspectable core.** The moderation logic is fully open — no secret sauce in whether
  your message gets flagged.

## Quick start

Python 3.13. On Windows, `./run.ps1` handles token + pre-flight + run. Manually:

```sh
cp config.example.toml config.toml        # then edit it
export DISCORD_TOKEN="your-bot-token"      # PowerShell: $env:DISCORD_TOKEN = "..."
python bot.py --check                       # pre-flight
python bot.py                               # run
```

Full setup is in `docs/DEPLOY.md`; the command reference is in `docs/WIKI.md`.
Moderation runs with **no external services** — just Python and a Discord token.

## Architecture: open core + optional analytics

The moderation bot is open source. **Constellation** — the local-first analytics layer
(`/insights`, per-member tracking, reputation) — is a separate, optionally installed
plugin. The bot runs fully without it: if the `candorbot.constellation` module isn't
present, the analytics commands report that it isn't installed and everything else
works. This keeps the data-processing layer independently licensable, and keeps a clean
promise — the moderation logic is fully inspectable; the analytics that turn a server's
data into insight are a distinct, opt-in component.

## Tests

```sh
python -m pytest -q
```

## Contributing

Issues and PRs welcome. Two house rules: every new command must appear in `/help`
(enforced by `tests/test_help.py`) and in `docs/WIKI.md`.

## License

Licensed under the Apache License 2.0 — see [LICENSE](LICENSE). Permissive by design:
the moderation core is meant to be adopted, forked, and built on freely. The
Constellation analytics plugin is a separate work under its own terms.
