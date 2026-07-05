"""The changelog publisher's pure content resolution (the REST post is I/O)."""
from candorbot.changelog import _resolve_content


def test_resolve_content_from_message():
    assert _resolve_content("  v0.1 notes  ", None) == "v0.1 notes"


def test_resolve_content_from_file_wins(tmp_path):
    p = tmp_path / "notes.md"
    p.write_text("from the file\n", encoding="utf-8")
    assert _resolve_content("ignored", str(p)) == "from the file"


def test_resolve_content_empty():
    assert _resolve_content(None, None) == ""


def test_history_round_trip_newest_first(tmp_path):
    from candorbot.changelog import load_history, record_post
    p = str(tmp_path / "h.jsonl")
    record_post("first", 111, True, ts=1.0, path=p)
    record_post("second", 222, False, ts=2.0, path=p)
    h = load_history(10, path=p)
    assert [e["message"] for e in h] == ["second", "first"]
    assert h[0]["published"] is False and h[1]["published"] is True


def test_history_missing_is_empty(tmp_path):
    from candorbot.changelog import load_history
    assert load_history(path=str(tmp_path / "none.jsonl")) == []
