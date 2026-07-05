"""The rulebook: loading, the detection-category mapping, and that the public
projection only ever exposes safe fields."""
from candorbot.rules import category_for, load_rulebook


def test_default_rulebook_maps_every_category():
    rb = load_rulebook("does-not-exist.toml")     # falls back to the baked default
    assert rb.unmapped_categories() == []
    assert rb.rule_for("mod_tier1").id == "R1"
    assert rb.rule_for("mod_tier2").id == "R2"
    assert rb.rule_for("stream").id == "R1"


def test_category_for():
    assert category_for(1) == "mod_tier1"
    assert category_for(2) == "mod_tier2"
    assert category_for(None) == "mod_tier1"
    assert category_for(2, stream=True) == "stream"


def test_shipped_rules_toml_loads_and_is_complete():
    rb = load_rulebook()                            # the project's rules.toml
    assert {r.id for r in rb.rules} >= {"R1", "R2"}
    assert rb.unmapped_categories() == []           # every category has a rule


def test_public_dict_exposes_only_safe_fields():
    rb = load_rulebook()
    for rec in rb.public_dict():
        assert set(rec) == {"id", "title", "text", "severity"}
