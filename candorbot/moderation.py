"""Slur / banned-word detection that defeats common obfuscation.

The matcher works on a *normalized* view of the text so that the usual evasion
tricks — leetspeak, zero-width characters, homoglyphs, character repetition, and
spacing/punctuation between letters — collapse back onto the canonical term
before matching.

False positives (the "Scunthorpe problem", where an innocent word contains a
banned substring) are suppressed by an allowlist of safe words.

Every check returns ``(verdict, trace)``. The trace explains *why* a message was
flagged — which term, which tier, which obfuscation the normalizer had to undo,
and the offending span — so a moderator can audit the decision. Enforcement
(delete / timeout / mod-log) lives in ``bot.py``; this module only decides.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

# Zero-width and invisible characters used to break up words.
_INVISIBLE = dict.fromkeys(map(ord, "​‌‍⁠﻿­"), None)

# Common leetspeak / symbol substitutions mapped back to letters.
_LEET = str.maketrans({
    "0": "o", "1": "i", "!": "i", "3": "e", "4": "a", "@": "a",
    "5": "s", "$": "s", "7": "t", "8": "b", "9": "g", "+": "t",
})

# Homoglyph fold: a few high-frequency Cyrillic/Greek lookalikes -> Latin.
# NFKD handles most accented forms; this covers same-glyph-different-codepoint.
_HOMOGLYPHS = str.maketrans({
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "х": "x", "у": "y",
    "ѕ": "s", "і": "i", "ј": "j", "к": "k", "м": "m", "н": "h", "т": "t",
    "ο": "o", "α": "a", "ρ": "p", "ϲ": "c", "ν": "v", "ι": "i",
})

# Regional-indicator letters (🇦–🇿, the "letter block" emoji) folded back to a–z.
_REGIONAL = {0x1F1E6 + i: chr(ord("a") + i) for i in range(26)}

_repeat_re = re.compile(r"(.)\1{2,}")  # 3+ of the same char (keep real doubles like "ss")

# For each base letter, the glyphs/symbols people swap in for it. Used to build
# an obfuscation-tolerant regex per slur root: every letter becomes a class of
# its spoofs, with separators and repetition allowed between letters. This is the
# robust path for the small, high-value set (n-word, f-slur, etc.) where evasion
# is most creative. NFKD + lowercase + invisible-strip run first, so styled and
# fullwidth Unicode are already folded before these classes apply.
_SUBSTITUTES: dict[str, str] = {
    "a": "a@4^",
    "b": "b8",
    "c": "c(<{[",
    "e": "e3€",
    "g": "g9q6",
    "h": "h#",
    "i": "i1!|ï",
    "k": "k",
    "l": "l1|",
    "o": "o0°ø",
    "q": "q9g",
    "s": "s5$z",
    "t": "t7+",
    "u": "uvµ",
    "x": "x",
    "z": "z2s",
}

_SEP = r"[\W_]*"  # optional separators (spaces/punct/underscores) between letters


def _letter_atom(ch: str) -> str:
    """One letter of a term -> a regex atom that tolerates spoofs + repetition."""
    subs = _SUBSTITUTES.get(ch)
    if subs is None:
        return re.escape(ch) + "+"
    cls = "".join(re.escape(c) for c in subs)
    return f"[{cls}]+"


def build_obfuscation_regex(term: str) -> "re.Pattern[str]":
    """Compile a term into a pattern matching its obfuscated forms.

    Each letter -> a character class of substitutes (``+`` absorbs repetition);
    ``[\\W_]*`` between letters absorbs spaces/punctuation/underscores — so a
    single root catches "n i g g e r", "n.i.g.g.e.r", "nig ger", "n1gg3r",
    "niqqer", "niiigger", etc. A leading non-letter boundary curbs mid-word
    false positives; the end is open so suffixes/inflections still match.
    """
    folded = normalize(term).folded
    atoms = [_letter_atom(c) for c in folded if not c.isspace()]
    body = _SEP.join(atoms)
    return re.compile(r"(?<![a-z0-9])" + body, re.IGNORECASE)


@dataclass(frozen=True)
class NormalizedText:
    """Result of normalizing a message for matching."""
    folded: str          # lowercased, de-obfuscated, spacing preserved
    steps: tuple[str, ...]  # which normalization transforms actually changed text


def normalize(text: str) -> NormalizedText:
    """De-obfuscate text so banned terms become matchable.

    Order matters: strip invisibles, NFKD-decompose, drop combining marks, fold
    homoglyphs, lowercase, apply leetspeak. Character-repetition collapsing is
    *not* done here — it would mangle legitimate double letters ("hello") and
    break matching against terms that contain real doubles. Repetition is
    instead collapsed symmetrically on both word and term at match time.
    """
    steps: list[str] = []

    s = text.translate(_INVISIBLE)
    if s != text:
        steps.append("strip-invisible")

    regional = s.translate(_REGIONAL)
    if regional != s:
        steps.append("regional-letters")
    s = regional

    decomposed = unicodedata.normalize("NFKD", s)
    no_marks = "".join(c for c in decomposed if not unicodedata.combining(c))
    if no_marks != s:
        steps.append("nfkd-strip-marks")
    s = no_marks

    folded = s.translate(_HOMOGLYPHS)
    if folded != s:
        steps.append("homoglyph-fold")
    s = folded

    lowered = s.lower()
    if lowered != s:
        steps.append("lowercase")
    s = lowered

    leeted = s.translate(_LEET)
    if leeted != s:
        steps.append("leet-fold")
    s = leeted

    return NormalizedText(folded=s, steps=tuple(steps))


def _collapse_repeats(s: str) -> str:
    """Collapse runs of 3+ identical chars to one. Applied to BOTH word and term so
    "baaaad" and "bad" meet in the middle. We keep *real* doubles (so "ass" stays
    "ass" instead of shrinking to the promiscuous "as" that matched "invasion");
    tier-1's obfuscation regex still absorbs any repetition, so this only narrows
    the lighter tier-2 substring path."""
    return _repeat_re.sub(r"\1", s)


def _strip_nonalnum(word: str) -> str:
    return "".join(ch for ch in word if ch.isalnum())


def _canon(word: str) -> str:
    """Match-time canonical form of a token: strip non-alnum, collapse repeats."""
    return _collapse_repeats(_strip_nonalnum(word))


@dataclass
class Match:
    term: str
    tier: int
    span: str          # the offending fragment from the (folded) text
    strategy: str      # "word" | "spaced"


@dataclass
class Verdict:
    flagged: bool
    tier: int | None = None          # most severe tier matched
    matches: list[Match] = field(default_factory=list)


@dataclass
class Trace:
    """Audit record for a moderation decision."""
    normalized: str
    norm_steps: tuple[str, ...]
    matches: list[Match]
    suppressed_by_allowlist: list[str] = field(default_factory=list)


def _lev(a: str, b: str) -> int:
    """Levenshtein distance, capped — returns 99 once the length gap exceeds the
    fuzzy ceiling (2), so the fuzzy pass can bail cheaply."""
    if abs(len(a) - len(b)) > 2:
        return 99
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


class Matcher:
    """Tiered banned-term matcher.

    ``tiers`` maps tier number (1 = most severe) -> set of canonical terms.
    ``allowlist`` is a set of safe words whose collapsed form should never flag.
    ``strict_tiers`` lists tiers matched with the obfuscation-tolerant regex
    (robust, per-term) rather than the lighter substring strategies. Default:
    tier 1, where evasion is most aggressive. Broad tiers stay on substring
    matching, which is cheaper and less prone to over-broad patterns.
    """

    def __init__(self, tiers: dict[int, set[str]], allowlist: set[str] | None = None,
                 strict_tiers: tuple[int, ...] = (1,), fuzz: int = 0):
        # Run terms through the SAME normalization as messages, then canonicalize,
        # so matching is fully symmetric (a leet/homoglyph term meets leet input).
        self.tiers = {t: {self._canon_term(w) for w in words if w.strip()}
                      for t, words in tiers.items()}
        self.allowlist = {self._canon_term(w) for w in (allowlist or set()) if w.strip()}
        self.strict_tiers = set(strict_tiers)
        self.fuzz = max(0, min(2, int(fuzz)))   # 0 = off; 1-2 = fuzzy edit-distance on strict tiers
        # Compile obfuscation regexes for strict tiers, off the ORIGINAL terms
        # (not the canonicalized ones, so repetition/separators stay matchable).
        self._regex: dict[int, list[tuple[str, "re.Pattern[str]"]]] = {}
        for t in self.strict_tiers:
            self._regex[t] = [
                (self._canon_term(w), build_obfuscation_regex(w))
                for w in tiers.get(t, set()) if w.strip()
            ]

    @staticmethod
    def _canon_term(term: str) -> str:
        return _canon(normalize(term).folded)

    # --- construction helpers -------------------------------------------------

    @classmethod
    def from_files(cls, tier_files: dict[int, str | Path],
                   allowlist_file: str | Path | None = None) -> "Matcher":
        tiers: dict[int, set[str]] = {}
        for tier, path in tier_files.items():
            tiers[tier] = cls._read_terms(path)
        allow = cls._read_terms(allowlist_file) if allowlist_file else set()
        return cls(tiers, allow)

    @staticmethod
    def _read_terms(path: str | Path) -> set[str]:
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(f"Wordlist not found: {p}")
        out: set[str] = set()
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.split("#", 1)[0].strip()
            if line:
                out.add(line.lower())
        return out

    # --- matching -------------------------------------------------------------

    def check(self, text: str) -> tuple[Verdict, Trace]:
        norm = normalize(text)
        matches: list[Match] = []
        suppressed: list[str] = []

        # Tokens for per-word matching; runs of single chars for spaced matching.
        raw_words = re.split(r"[^a-z0-9]+", norm.folded)
        words = [w for w in raw_words if w]
        substring_tiers = [t for t in self.tiers if t not in self.strict_tiers]

        # --- Strict tiers: obfuscation-tolerant regex over the whole message ---
        for tier in sorted(self.strict_tiers):
            for term, pattern in self._regex.get(tier, []):
                for m in pattern.finditer(norm.folded):
                    span = m.group()
                    if self._allowlisted(norm.folded, m):
                        suppressed.append(span)
                        continue
                    matches.append(Match(term=term, tier=tier, span=span, strategy="regex"))

        # --- Non-strict tiers: lighter substring strategies --------------------
        # Strategy 1: per-word substring of the alnum-collapsed word.
        for word in words:
            cw = _canon(word)
            if not cw or cw in self.allowlist:
                continue
            for tier in substring_tiers:
                for term in self.tiers[tier]:
                    if term and term in cw:
                        if any(term in a for a in self.allowlist if cw in a or a in cw):
                            suppressed.append(word)
                            continue
                        matches.append(Match(term=term, tier=tier, span=word, strategy="word"))

        # Strategy 2: spaced-out single-char runs ("b a d w o r d").
        for run_text in self._single_char_runs(words):
            cj = _canon(run_text)
            if cj in self.allowlist:
                continue
            for tier in substring_tiers:
                for term in self.tiers[tier]:
                    if term and term in cj:
                        matches.append(Match(term=term, tier=tier, span=run_text, strategy="spaced"))

        # Strategy 3 (tunable): fuzzy edit-distance fallback on strict tiers — catches
        # symbol-for-letter evasions like "fr#bnik" that strip to a near-miss. Only
        # runs when nothing stricter hit; off at fuzz=0, looser (more FPs) at 1-2.
        if self.fuzz and not any(m.tier in self.strict_tiers for m in matches):
            for raw_token in norm.folded.split():
                ct = _canon(raw_token)
                if len(ct) < 4 or ct in self.allowlist:
                    continue
                for tier in sorted(self.strict_tiers):
                    for term in self.tiers[tier]:
                        if (len(term) >= 5 and abs(len(ct) - len(term)) <= self.fuzz
                                and _lev(ct, term) <= self.fuzz):
                            matches.append(Match(term=term, tier=tier, span=raw_token,
                                                 strategy="fuzzy"))

        # Deduplicate (same term+strategy+span).
        seen = set()
        deduped: list[Match] = []
        for m in matches:
            key = (m.term, m.tier, m.span, m.strategy)
            if key not in seen:
                seen.add(key)
                deduped.append(m)

        flagged = len(deduped) > 0
        tier = min((m.tier for m in deduped), default=None)
        verdict = Verdict(flagged=flagged, tier=tier, matches=deduped)
        trace = Trace(
            normalized=norm.folded,
            norm_steps=norm.steps,
            matches=deduped,
            suppressed_by_allowlist=suppressed,
        )
        return verdict, trace

    def _allowlisted(self, folded: str, m: "re.Match[str]") -> bool:
        """Whether a regex hit is actually an innocent word, not obfuscation.

        A hit containing any separator (e.g. "a s s") is deliberate evasion and
        is never allowlisted. A clean contiguous hit is allowlisted only if the
        full surrounding word (e.g. "assess") is on the allowlist.
        """
        span = m.group()
        if any(not c.isalnum() for c in span):
            return False
        start, end = m.start(), m.end()
        left = start
        while left > 0 and folded[left - 1].isalnum():
            left -= 1
        right = end
        while right < len(folded) and folded[right].isalnum():
            right += 1
        return _canon(folded[left:right]) in self.allowlist

    @staticmethod
    def _single_char_runs(words: list[str]) -> list[str]:
        runs: list[str] = []
        cur: list[str] = []
        for w in words:
            if len(w) == 1:
                cur.append(w)
            else:
                if len(cur) >= 3:
                    runs.append("".join(cur))
                cur = []
        if len(cur) >= 3:
            runs.append("".join(cur))
        return runs


def _pick_wordlist(wordlist_dir: Path, stem: str, fallback: str) -> Path:
    """Operator ``<stem>.local.txt`` if present, else the shipped ``<fallback>``."""
    local = wordlist_dir / f"{stem}.local.txt"
    return local if local.exists() else wordlist_dir / fallback


def load_default_wordlists(wordlist_dir: Path) -> tuple[dict[int, set[str]], set[str]]:
    """Raw default term sets + allowlist — so per-guild matchers can merge over them.

    tier-1 falls back to the harmless ``tier1.example.txt`` placeholder (operators
    add real hard slurs); tier-2 falls back to ``default_tier2.txt`` (the public
    LDNOOBW bad-words baseline, so a fresh server is useful immediately).
    """
    tiers = {1: Matcher._read_terms(_pick_wordlist(wordlist_dir, "tier1", "tier1.example.txt")),
             2: Matcher._read_terms(_pick_wordlist(wordlist_dir, "tier2", "default_tier2.txt"))}
    allow = Matcher._read_terms(wordlist_dir / "allowlist.txt")
    return tiers, allow


def build_default_matcher(wordlist_dir: Path) -> "Matcher":
    """The instance-default Matcher, shared by the bot, preflight, and tools."""
    tiers, allow = load_default_wordlists(wordlist_dir)
    return Matcher(tiers, allow)


def mask_term(term: str) -> str:
    """Redact a matched term so a caught slur is never re-printed in full — keeps
    the first letter + length so a reviewer can still recognise a false positive."""
    term = str(term)
    if len(term) <= 1:
        return "•"
    return term[0] + "•" * (len(term) - 1)
