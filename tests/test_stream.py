"""Cross-message evasion: letter-per-message and chunked spelling."""
from candorbot.moderation import Matcher
from candorbot.stream import StreamGuard


def guard():
    return StreamGuard(Matcher(tiers={1: {"frog"}}, allowlist={"frogger"}),
                       window_seconds=45.0, max_fragment_len=4, min_run=2)


def feed_seq(g, msgs, author=1, channel=10, start=1000.0, step=1.0):
    """Feed a sequence of (id, content); return the last StreamVerdict."""
    v = None
    for i, content in enumerate(msgs):
        v = g.feed(author, channel, message_id=i, content=content, now=start + i * step)
    return v


def test_letter_per_message_caught():
    g = guard()
    v = feed_seq(g, ["f", "r", "o", "g"])
    assert v.flagged
    assert v.implicated_ids == [0, 1, 2, 3]
    assert "frog" in v.reconstructed


def test_chunked_two_messages_caught():
    g = guard()
    v = feed_seq(g, ["fr", "og"])
    assert v.flagged
    assert v.implicated_ids == [0, 1]


def test_interleaved_long_message_breaks_run():
    g = guard()
    # a normal sentence resets the trailing short-run
    v = feed_seq(g, ["f", "r", "this is a normal sentence", "o", "g"])
    assert not v.flagged  # only "o","g" trail -> "og", no match


def test_outside_time_window_not_joined():
    g = StreamGuard(Matcher(tiers={1: {"frog"}}), window_seconds=5.0,
                    max_fragment_len=4, min_run=2)
    v = None
    for i, c in enumerate("frog"):
        v = g.feed(1, 10, i, c, now=1000.0 + i * 10.0)  # 10s apart > 5s window
    assert not v.flagged


def test_normal_short_chatter_not_flagged():
    g = guard()
    v = feed_seq(g, ["lol", "omg", "yeah"])
    assert not v.flagged


def test_reset_prevents_reflag():
    g = guard()
    v = feed_seq(g, ["f", "r", "o", "g"])
    assert v.flagged
    g.reset(1, 10)
    # after reset, a new single letter shouldn't immediately re-flag
    v2 = g.feed(1, 10, 99, "g", now=1100.0)
    assert not v2.flagged


def test_separate_authors_not_merged():
    g = guard()
    g.feed(1, 10, 0, "f", now=1000.0)
    g.feed(2, 10, 1, "r", now=1001.0)
    g.feed(1, 10, 2, "o", now=1002.0)
    v = g.feed(2, 10, 3, "g", now=1003.0)
    # author 2 only ever said "r","g" -> "rg"; author 1 said "f","o" -> "fo"
    assert not v.flagged
