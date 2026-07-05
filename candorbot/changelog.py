"""Push a changelog entry to your Announcement channel from the terminal — and
publish (cross-post) it so every following server gets it, without opening Discord.

Posts as the bot (uses ``DISCORD_TOKEN``) via the REST API, then cross-posts the
message. A webhook can post but CANNOT publish, which is why this uses the bot
token. Cross-posting only works in an Announcement channel; in a normal channel
the message still posts but won't fan out to followers.

Usage:
    python -m candorbot.changelog "v0.1 — added /status, /help, /bug"
    python -m candorbot.changelog --file notes.md
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

from candorbot.config import load_config

API = "https://discord.com/api/v10"
MAX_LEN = 2000
HISTORY_PATH = "changelog_history.jsonl"   # local record of what was published


def _resolve_content(message: str | None, file: str | None) -> str:
    """Changelog text from a positional arg or a --file (file wins)."""
    if file:
        return Path(file).read_text(encoding="utf-8").strip()
    return (message or "").strip()


def record_post(message: str, message_id, published: bool, *, ts: float,
                path: str = HISTORY_PATH) -> None:
    """Append a published changelog to the local history (for dashboard visibility)."""
    entry = {"ts": ts, "message": message, "message_id": str(message_id),
             "published": bool(published)}
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def load_history(limit: int = 10, path: str = HISTORY_PATH) -> list[dict]:
    """The most recent changelog posts, newest first."""
    p = Path(path)
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return list(reversed(out))[:limit]


async def post_and_publish(token: str, channel_id: int, content: str) -> tuple[str, bool]:
    """POST the message as the bot, then cross-post it. Returns (message_id, published)."""
    import httpx
    headers = {"Authorization": f"Bot {token}", "Content-Type": "application/json"}
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.post(f"{API}/channels/{channel_id}/messages",
                         headers=headers, json={"content": content})
        if r.status_code >= 400:
            raise RuntimeError(f"post failed: HTTP {r.status_code} {r.text[:300]}")
        msg_id = r.json()["id"]
        cp = await c.post(f"{API}/channels/{channel_id}/messages/{msg_id}/crosspost",
                          headers=headers)
        return msg_id, cp.status_code < 400


def main() -> None:
    ap = argparse.ArgumentParser(prog="candorbot.changelog")
    ap.add_argument("message", nargs="?", help="the changelog text")
    ap.add_argument("--file", help="read the changelog text from a file instead")
    ap.add_argument("--config", default=os.environ.get("CANDORBOT_CONFIG", "config.toml"))
    args = ap.parse_args()

    content = _resolve_content(args.message, args.file)
    if not content:
        sys.exit("Nothing to post — give a message or --file.")
    if len(content) > MAX_LEN:
        sys.exit(f"Message is {len(content)} chars; Discord's limit is {MAX_LEN}.")

    token = os.environ.get("DISCORD_TOKEN")
    if not token:
        sys.exit("DISCORD_TOKEN not set in the environment.")
    cfg = load_config(args.config)
    chan = cfg.support.announce_channel_id
    if not chan:
        sys.exit("Set [support] announce_channel_id in config.toml first.")

    msg_id, published = asyncio.run(post_and_publish(token, chan, content))
    record_post(content, msg_id, published, ts=time.time())
    if published:
        print(f"✓ Posted and published to followers (message {msg_id}).")
    else:
        print(f"✓ Posted (message {msg_id}), but NOT published — is the channel an "
              f"Announcement channel? Followers won't get it until it's published.")


if __name__ == "__main__":
    main()
