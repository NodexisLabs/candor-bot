"""Cross-message evasion defense.

A single-message matcher can't see a slur typed one letter per message:

    n   [send]
    i   [send]
    g   ...

Each message is innocent in isolation. ``StreamGuard`` keeps a short, per-author,
per-channel sliding buffer and, whenever the *trailing run of short messages*
(the signature of letter-by-letter spelling) concatenates into something the
matcher flags, it reports the offending run — including the message ids that
need removing.

The "short trailing run" gate is deliberate: normal conversation isn't a stream
of 1-3 character messages, so this targets the evasion pattern without rescanning
every pair of ordinary sentences (which would invite false positives). It is
pure and clock-injectable for testing.
"""
from __future__ import annotations

import time
from collections import defaultdict, deque
from dataclasses import dataclass, field

from candorbot.moderation import Matcher, Trace, Verdict


@dataclass
class Fragment:
    message_id: int
    content: str
    ts: float


@dataclass
class StreamVerdict:
    flagged: bool
    reconstructed: str = ""               # normalized join that matched
    implicated_ids: list[int] = field(default_factory=list)
    verdict: Verdict | None = None
    trace: Trace | None = None


class StreamGuard:
    def __init__(self, matcher: Matcher, *, window_seconds: float = 45.0,
                 max_fragment_len: int = 4, min_run: int = 2, max_buffer: int = 24):
        self.matcher = matcher
        self.window = window_seconds
        self.max_fragment_len = max_fragment_len  # a "fragment" is this short
        self.min_run = min_run                    # need this many in a row
        self.max_buffer = max_buffer
        self._buf: dict[tuple[int, int], deque[Fragment]] = defaultdict(deque)

    def feed(self, author_id: int, channel_id: int, message_id: int,
             content: str, now: float | None = None, matcher=None) -> StreamVerdict:
        """Record a message and test the trailing short-message run (against
        ``matcher`` if given — the per-guild one — else the guard's default)."""
        now = time.time() if now is None else now
        key = (author_id, channel_id)
        buf = self._buf[key]
        buf.append(Fragment(message_id, content, now))

        # Evict by time window, then by size.
        while buf and now - buf[0].ts > self.window:
            buf.popleft()
        while len(buf) > self.max_buffer:
            buf.popleft()

        # Walk back over consecutive short fragments; stop at the first long one.
        run: list[Fragment] = []
        for frag in reversed(buf):
            alnum = "".join(ch for ch in frag.content if ch.isalnum())
            if 0 < len(alnum) <= self.max_fragment_len:
                run.append(frag)
            else:
                break
        run.reverse()

        if len(run) < self.min_run:
            return StreamVerdict(flagged=False)

        joined = "".join(f.content for f in run)
        verdict, trace = (matcher or self.matcher).check(joined)
        if verdict.flagged:
            return StreamVerdict(
                flagged=True,
                reconstructed=trace.normalized,
                implicated_ids=[f.message_id for f in run],
                verdict=verdict,
                trace=trace,
            )
        return StreamVerdict(flagged=False)

    def reset(self, author_id: int, channel_id: int) -> None:
        """Clear a buffer after an action so the same run isn't re-flagged."""
        self._buf.pop((author_id, channel_id), None)
