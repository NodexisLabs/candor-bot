"""Dashboard data layer: cross-server stats from the mod log, terms masked."""
import json
import sqlite3
import time

from candorbot.dashboard import _stats
from candorbot.db import SCHEMA
from candorbot.rules import load_rulebook


def _seed(path: str) -> None:
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    now = time.time()
    rows = [
        (1, 100, 10, 1, "deleted, timeout", json.dumps({"matches": [{"term": "zzslur"}]}), now - 10),
        (1, 100, 11, 1, "deleted", json.dumps({"matches": [{"term": "zzslur"}]}), now - 20),
        (2, 200, 20, 2, "flagged", json.dumps({"matches": [{"term": "coded"}]}), now - 30),
    ]
    con.executemany(
        "INSERT INTO mod_log(guild_id,member_id,message_id,tier,action,trace_json,ts) "
        "VALUES(?,?,?,?,?,?,?)", rows)
    con.commit()
    con.close()


def test_stats_aggregates_across_servers_and_masks(tmp_path):
    p = tmp_path / "d.db"
    _seed(str(p))
    s = _stats(str(p), load_rulebook())
    assert s["total"] == 3
    assert s["servers"] == 2
    assert s["by_rule"]["R1"] == 2 and s["by_rule"]["R2"] == 1
    assert "zzslur" not in json.dumps(s)                    # raw term never leaks
    assert "z•••••" in [r["terms"] for r in s["recent"]]    # the masked form is what shows
    assert s["recent"][0]["rule"] == "R1"                   # newest first


def test_stats_missing_db_is_empty(tmp_path):
    s = _stats(str(tmp_path / "nope.db"), load_rulebook())
    assert s["total"] == 0 and s["recent"] == []
