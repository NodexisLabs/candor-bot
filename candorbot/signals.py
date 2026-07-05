"""Cheap deterministic signals a mod named as useful (batch-1 commentary).

These are NOT slur detection (that's moderation.Matcher). They're lower-weight
"intensity / context" axes: shouting (capitalization), general profanity (curse
words, distinct from slurs), and low-credibility source links. Each is a pure,
dependency-free function used in the live mod panel + decision traces. Weights
are deliberately MILD — they nudge, they don't decide.
"""
from __future__ import annotations

import re

# --- capitalization (shouting) -------------------------------------------

def caps_ratio(text: str) -> float:
    letters = [c for c in text if c.isalpha()]
    if len(letters) < 8:
        return 0.0
    return round(sum(1 for c in letters if c.isupper()) / len(letters), 3)


# --- general profanity (curse words) — NOT slurs -------------------------
_EXPLICIT = {
    "fuck", "fucking", "shit", "bullshit", "cunt", "bastard", "asshole", "ass",
    "bitch", "dick", "piss", "prick", "douche", "wanker", "bollocks", "twat",
}

def explicit_hits(text: str) -> list[str]:
    words = re.findall(r"[a-z]+", text.lower())
    return [w for w in words if w in _EXPLICIT]


# --- low-credibility / fringe source links -------------------------------
# Illustrative; operator-editable. Presence nudges toward review, not ban.
_LOW_CRED = {
    "breitbart", "infowars", "zerohedge", "rt.com", "dailystormer",
    "thegatewaypundit", "naturalnews", "bitchute",
}

def source_flags(text: str) -> list[str]:
    t = text.lower()
    return [d for d in _LOW_CRED if d in t]


# --- combined helpers for the live mod panel + traces --------------------
# caps surfaces only when it reads as shouting, to keep the panel signal-dense
# rather than noisy.
SHOUT_RATIO = 0.6


def compute_signals(text: str) -> dict:
    """All three deterministic axes for one message — stored in decision traces."""
    return {
        "caps_ratio": caps_ratio(text),
        "profanity": explicit_hits(text),
        "low_cred_sources": source_flags(text),
    }


def signal_line(text: str) -> str:
    """One compact human line for a mod-log / escalation panel. '—' if nothing fires."""
    parts: list[str] = []
    caps = caps_ratio(text)
    if caps >= SHOUT_RATIO:
        parts.append(f"SHOUTING {int(caps * 100)}% caps")
    prof = explicit_hits(text)
    if prof:
        parts.append("profanity: " + ", ".join(sorted(set(prof))[:4]))
    src = source_flags(text)
    if src:
        parts.append("low-cred src: " + ", ".join(sorted(src)))
    return " · ".join(parts) if parts else "—"
