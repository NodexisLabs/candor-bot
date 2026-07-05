"""Pre-flight checks — can this bot actually run before it touches Discord?

``python bot.py --check`` runs these and exits without connecting. Each result is
OK / WARN / ERROR:

  * ERROR — it will not work (no token, broken config).
  * WARN  — it will run, but probably not how you intend. The load-bearing one:
            a moderation filter loaded with only the placeholder *.example.txt
            wordlists is a NO-OP — it won't catch real slurs.

Fail-loud by design: the exit code is non-zero if any ERROR is present, so this
is safe to gate a deploy on. The pure ``gather`` is unit-tested; the I/O shell
(config load) lives in ``run_cli``.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

OK, WARN, ERROR = "OK", "WARN", "ERROR"
_RANK = {OK: 0, WARN: 1, ERROR: 2}

WORDLIST_DIR = Path(__file__).resolve().parent / "wordlists"


@dataclass
class Check:
    level: str
    name: str
    detail: str


def _wordlists(wordlist_dir: Path, *, moderation_on: bool) -> Check:
    if not moderation_on:
        return Check(OK, "wordlists", "moderation disabled — wordlists not used.")
    t1 = (wordlist_dir / "tier1.local.txt").exists()
    t2 = (wordlist_dir / "tier2.local.txt").exists()
    if not (t1 or t2):
        return Check(WARN, "wordlists",
                     "Only placeholder *.example.txt lists found — the filter will "
                     "NOT catch real slurs. Add candorbot/wordlists/tier1.local.txt "
                     "(one plain spelling per line; the matcher de-obfuscates).")
    have = ", ".join(n for n, ok in (("tier1.local", t1), ("tier2.local", t2)) if ok)
    return Check(OK, "wordlists", f"operator lists present ({have}).")


def _matcher_terms(wordlist_dir: Path, *, moderation_on: bool) -> Check:
    if not moderation_on:
        return Check(OK, "matcher", "moderation disabled — matcher not built.")
    try:
        from candorbot.moderation import build_default_matcher
        m = build_default_matcher(wordlist_dir)
    except Exception as exc:  # broken/missing list, bad encoding, etc.
        return Check(ERROR, "matcher", f"could not build the matcher: {exc}")
    n = sum(len(v) for v in m.tiers.values())
    return Check(OK, "matcher",
                 f"matcher builds: {n} term(s) across tiers, "
                 f"{len(m.allowlist)} allowlisted.")


def gather(cfg, token: str | None, wordlist_dir: Path) -> list[Check]:
    """All pre-flight checks.

    Pure: no I/O beyond reading wordlist file existence.
    """
    checks: list[Check] = []
    mod_on = cfg.features.moderation_enabled

    # mode
    if not mod_on:
        checks.append(Check(ERROR, "mode", "nothing enabled — set features.moderation_enabled."))
    else:
        checks.append(Check(OK, "mode", "running mode: moderation."))

    # token
    checks.append(Check(OK if token else ERROR, "token",
                        "DISCORD_TOKEN is set." if token else
                        "DISCORD_TOKEN not set in the environment."))

    # guild (affects how fast slash commands appear; not fatal)
    if not cfg.guild.guild_id:
        checks.append(Check(WARN, "guild",
                            "guild_id = 0 — slash commands sync globally (can take ~1h). "
                            "Set your server id for instant, scoped sync."))
    else:
        checks.append(Check(OK, "guild", f"guild_id set ({cfg.guild.guild_id})."))

    # moderation needs a mod-log channel to be useful (audit trail)
    if mod_on:
        if not cfg.channels.mod_log:
            checks.append(Check(WARN, "mod_log",
                                "channels.mod_log = 0 — actions still happen, but won't "
                                "be posted anywhere for mods to review."))
        else:
            checks.append(Check(OK, "mod_log", f"mod-log channel set ({cfg.channels.mod_log})."))
        checks.append(_wordlists(wordlist_dir, moderation_on=mod_on))
        checks.append(_matcher_terms(wordlist_dir, moderation_on=mod_on))

    # intents reminder (can't verify without connecting)
    checks.append(Check(OK, "intents",
                        "reminder: enable the Message Content intent in the Discord "
                        "developer portal, or events won't fire."))
    return checks


def worst(checks: list[Check]) -> str:
    return max((c.level for c in checks), key=lambda lvl: _RANK[lvl], default=OK)


def format_report(checks: list[Check]) -> str:
    icon = {OK: "✓", WARN: "!", ERROR: "✗"}
    lines = ["Candor Bot — pre-flight check", "=" * 30]
    for c in checks:
        lines.append(f"[{icon[c.level]}] {c.name:11} {c.detail}")
    w = worst(checks)
    lines.append("-" * 30)
    verdict = {OK: "READY — all checks passed.",
               WARN: "RUNNABLE — but review the warnings above before going live.",
               ERROR: "NOT READY — fix the errors above first."}[w]
    lines.append(verdict)
    return "\n".join(lines)


async def run_cli(cfg_path: str, token: str | None,
                  wordlist_dir: Path = WORDLIST_DIR) -> int:
    """Load config, print the report, return an exit code."""
    from candorbot.config import load_config

    try:
        cfg = load_config(cfg_path)
    except FileNotFoundError:
        print(format_report([
            Check(ERROR, "config", f"{cfg_path} not found — copy config.example.toml "
                                   f"to {cfg_path} and fill it in."),
            Check(OK if token else ERROR, "token",
                  "DISCORD_TOKEN is set." if token else "DISCORD_TOKEN not set."),
        ]))
        return 1
    except ValueError as exc:
        print(format_report([Check(ERROR, "config", str(exc))]))
        return 1

    checks = gather(cfg, token, wordlist_dir)
    print(format_report(checks))
    return 1 if worst(checks) == ERROR else 0
