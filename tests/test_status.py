"""The /status embed renders the sanitized snapshot: rules + counts, no PII."""
import bot as botmod
from candorbot.public_status import build_snapshot
from candorbot.rules import load_rulebook


def test_status_embed_shows_rules_counts_and_sanitization_promise():
    rb = load_rulebook()
    now = 1000.0
    snap = build_snapshot(rb, [(1, now - 5), (1, now - 5), (2, now - 5)],
                          now=now, started_at=now - 7200)
    e = botmod._status_embed(snap)
    blob = (e.title or "") + (e.description or "") + \
        "".join(f.name + f.value for f in e.fields)
    assert "R1" in blob and "R2" in blob          # rulebook + per-rule counts present
    assert "2 total" in blob                       # R1 had 2 actions
    assert "no message content" in blob.lower()    # the sanitization promise is stated
    assert "2h" in blob                            # uptime rendered


def test_help_embed_is_moderation_only():
    from types import SimpleNamespace
    rb = load_rulebook()
    cfg = SimpleNamespace(features=SimpleNamespace(moderation_enabled=True))
    e = botmod._help_embed(cfg, rb)
    blob = "".join(f.value for f in e.fields) + (e.footer.text or "")
    assert "/help" in blob and "/status" in blob
    assert "/score" not in blob and "/profile" not in blob   # no candor commands
    assert "moderation" in blob.lower()


def test_mask_never_reprints_the_word():
    assert botmod._mask("frobnik") == "f••••••"     # first letter + length only
    assert botmod._mask("ab") == "a•"
    assert botmod._mask("x") == "•"
