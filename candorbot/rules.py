"""The rulebook — every moderation action cites exactly one rule.

Grounding actions in named, published rules is the point: a mute stops being
"the bot muted me" and becomes "removed under R1 (hate speech), here is the exact
text." One rulebook feeds three audiences — the actioned user (cited the exact
rule), the public transparency page (the rulebook + how often each rule is
enforced, in aggregate), and moderators (full detail).

The rulebook is PUBLIC by design (it's your server rules) — unlike the wordlists,
it's safe to commit. Edit ``rules.toml`` to your server's actual rules.
"""
from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

RULES_PATH = Path(__file__).resolve().parent.parent / "rules.toml"

# Detection categories an action can originate from.
CATEGORIES = ("mod_tier1", "mod_tier2", "stream")

# Baked default so the bot always has a rulebook even if rules.toml is missing.
_DEFAULT: list["Rule"] = []


@dataclass(frozen=True)
class Rule:
    id: str
    title: str
    text: str
    severity: str = "moderate"
    applies_to: tuple[str, ...] = ()


_DEFAULT = [
    Rule("R1", "Hate speech — severe",
         "Slurs and dehumanizing terms targeting a protected group are removed "
         "immediately and the author is timed out.", "severe",
         ("mod_tier1", "stream")),
    Rule("R2", "Hate speech — borderline / coded",
         "Borderline or coded uses of flagged terms are removed and reviewed by a "
         "moderator; context can change the call.", "moderate",
         ("mod_tier2",)),
]


@dataclass
class Rulebook:
    rules: list[Rule]

    @property
    def by_category(self) -> dict[str, Rule]:
        out: dict[str, Rule] = {}
        for r in self.rules:
            for cat in r.applies_to:
                out.setdefault(cat, r)
        return out

    def rule_for(self, category: str) -> Rule | None:
        return self.by_category.get(category)

    def get(self, rule_id: str) -> Rule | None:
        return next((r for r in self.rules if r.id == rule_id), None)

    def public_dict(self) -> list[dict]:
        """The rulebook as safe-to-publish records (id/title/text/severity only)."""
        return [{"id": r.id, "title": r.title, "text": r.text, "severity": r.severity}
                for r in self.rules]

    def unmapped_categories(self) -> list[str]:
        """Detection categories with no rule — surfaced by the preflight check."""
        return [c for c in CATEGORIES if c not in self.by_category]


def category_for(tier: int | None, *, stream: bool = False) -> str:
    """Map a moderation hit to its detection category."""
    if stream:
        return "stream"
    return "mod_tier1" if (tier or 1) == 1 else "mod_tier2"


def load_rulebook(path: Path | str = RULES_PATH) -> Rulebook:
    """Load rules.toml; fall back to the baked default if it's absent."""
    p = Path(path)
    if not p.exists():
        return Rulebook(list(_DEFAULT))
    with p.open("rb") as fh:
        raw = tomllib.load(fh)
    rules: list[Rule] = []
    for r in raw.get("rule", []):
        rules.append(Rule(
            id=str(r["id"]),
            title=str(r.get("title", r["id"])),
            text=str(r.get("text", "")),
            severity=str(r.get("severity", "moderate")),
            applies_to=tuple(str(c) for c in r.get("applies_to", [])),
        ))
    return Rulebook(rules or list(_DEFAULT))
