"""Deterministic context signals (the mild nudges in the live mod panel).

These are pure, dependency-free functions used by the moderation panel."""
from candorbot.signals import (
    caps_ratio,
    compute_signals,
    explicit_hits,
    signal_line,
    source_flags,
)


def test_caps_ratio_ignores_short_strings():
    assert caps_ratio("HI!") == 0.0          # < 8 letters → not enough to judge
    assert caps_ratio("HELLO THERE WORLD") > 0.9


def test_explicit_hits_are_whole_words():
    assert "shit" in explicit_hits("this is shit")
    # substring of an innocent word must not trigger (Scunthorpe-style)
    assert explicit_hits("the assistant ran a class") == []


def test_source_flags_detects_low_cred():
    assert "breitbart" in source_flags("source: breitbart.com/article")
    assert source_flags("per nytimes.com and reuters") == []


def test_signal_line_combines_axes():
    line = signal_line("FUCK THIS BULLSHIT ENTIRELY")
    assert "SHOUTING" in line and "profanity" in line


def test_signal_line_quiet_when_nothing_fires():
    assert signal_line("A calm, reasonable point about visa policy.") == "—"


def test_compute_signals_shape():
    s = compute_signals("Shit happens here")
    assert s["profanity"] == ["shit"]
    assert "caps_ratio" in s and "low_cred_sources" in s
