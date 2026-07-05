"""Enforces the rule: every registered command must appear in /help. If you add a
command without surfacing it to users, this fails — new info can't drift out of the
help. (The wiki, docs/WIKI.md, is the longer companion reference.)"""
import bot as botmod
from candorbot.config import load_config


def test_help_lists_every_registered_command():
    b = botmod.build_bot(load_config("config.example.toml"))
    botmod.register_commands(b)
    names = {c.name for c in b.tree.get_commands()}
    e = botmod._help_embed(b.cfg, b.rulebook)
    text = (e.description or "") + " " + " ".join(f.value for f in e.fields)
    missing = sorted(n for n in names if f"/{n}" not in text)
    assert not missing, f"these commands are missing from /help: {missing}"
