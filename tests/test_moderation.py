"""Moderation: obfuscation defeat + Scunthorpe false-positive suppression.

Uses invented placeholder terms (no real slurs in the test suite). The point is
the *mechanism*: leet/spacing/zero-width/repeat variants of a banned term must
flag, and innocent words containing a banned substring must not.
"""
from candorbot.moderation import Matcher, normalize


def make_matcher():
    # "badword" is the banned term; "classist" is an innocent word that contains
    # the (different) banned term "ass" — exercises the allowlist.
    return Matcher(
        tiers={1: {"badword"}, 2: {"ass"}},
        allowlist={"classist", "class", "assess", "bass"},
    )


def test_plain_match():
    m = make_matcher()
    v, t = m.check("you are a badword")
    assert v.flagged and v.tier == 1


def test_leetspeak():
    m = make_matcher()
    v, t = m.check("you are a b4dw0rd")
    assert v.flagged
    assert "leet-fold" in t.norm_steps


def test_repeated_chars():
    m = make_matcher()
    v, _ = m.check("baaaadwooord")
    assert v.flagged


def test_zero_width_insertion():
    m = make_matcher()
    v, t = m.check("bad​word")
    assert v.flagged
    assert "strip-invisible" in t.norm_steps


def test_spaced_out_letters():
    m = make_matcher()
    v, _ = m.check("b a d w o r d incoming")
    assert v.flagged
    # tier-1 is matched by the obfuscation regex, which absorbs the separators
    assert any(mt.strategy in ("spaced", "regex") for mt in v.matches)


def test_partial_gap_split():
    # The hard case plain substring/single-char strategies miss: "nig ger".
    m = make_matcher()
    v, _ = m.check("you are a bad word, really")
    assert v.flagged
    assert any(mt.strategy == "regex" for mt in v.matches)


def test_unmapped_substitution_via_class():
    # 'q' substituted for 'g' is not in the leet map but is in the g-class.
    m = Matcher(tiers={1: {"frog"}}, allowlist=set())
    v, _ = m.check("you absolute froq")
    assert v.flagged


def test_regex_separator_hit_not_allowlisted():
    # "a s s" is deliberate; must NOT be saved by the 'assess' allowlist entry.
    m = Matcher(tiers={1: {"ass"}}, allowlist={"assess", "class"})
    v, _ = m.check("you a.s.s")
    assert v.flagged


def test_regex_allowlist_word_still_safe():
    m = Matcher(tiers={1: {"ass"}}, allowlist={"assess", "class"})
    v, _ = m.check("let us assess the data in class")
    assert not v.flagged


def test_homoglyph():
    m = make_matcher()
    # Cyrillic 'а' (U+0430) and 'о' (U+043E) standing in for latin a/o.
    v, t = m.check("bаdwоrd")
    assert v.flagged


def test_scunthorpe_allowlist_suppresses():
    m = make_matcher()
    v, t = m.check("that is a classist remark")
    assert not v.flagged
    # the innocent word should be recorded as suppressed, not flagged
    # (it contains 'ass' which is a tier-2 term)


def test_clean_message_not_flagged():
    m = make_matcher()
    v, _ = m.check("I respectfully disagree with your premise.")
    assert not v.flagged


def test_regional_indicator_letters():
    # "frobnik" typed as regional-indicator emoji (🇫🇷🇴🇧🇳🇮🇰) must fold to letters.
    m = Matcher(tiers={1: {"frobnik"}}, allowlist=set())
    emoji = "".join(chr(0x1F1E6 + (ord(c) - ord("a"))) for c in "frobnik")
    v, t = m.check(f"you absolute {emoji}")
    assert v.flagged
    assert "regional-letters" in t.norm_steps


def test_double_letter_not_shrunk_to_false_positive():
    # Regression: 'ass' was collapsing to 'as' and matching 'invasion'/'evasion'.
    m = Matcher(tiers={1: set(), 2: {"ass"}}, allowlist=set())
    assert m.check("the bay of pigs invasion")[0].flagged is False
    assert m.check("an evasion of the question")[0].flagged is False
    assert m.check("you asshole")[0].flagged is True        # real hit still caught


def test_fuzz_catches_symbol_substitution_when_enabled():
    off = Matcher(tiers={1: {"frobnik"}}, allowlist=set(), fuzz=0)
    on = Matcher(tiers={1: {"frobnik"}}, allowlist=set(), fuzz=1)
    assert off.check("fr#bnik")[0].flagged is False           # strict misses the # swap
    assert on.check("fr#bnik")[0].flagged is True             # fuzz=1 catches it
    assert on.check("i went on a frolic")[0].flagged is False  # no false positive
    assert on.check("frobnik")[0].flagged is True             # exact still caught


def test_normalize_idempotent_on_clean():
    n = normalize("hello world")
    assert n.folded == "hello world"
    assert n.steps == ()
