"""Unit tests for source-keyed catalog metadata merging.

merge_source_metadata unions field value-lists per source; report_metadata_from_series
lifts each series' source-keyed catalog subset and merges them so a report is filterable
by the same containment as a single cached series. Both are pure (no Chroma).
"""

from apps.agentic.core.agents.series_metadata import (
    merge_source_metadata,
    report_metadata_from_series,
    user_metadata_block,
)


# ---------- merge_source_metadata ----------

def test_merge_single_dict_passthrough():
    d = {"etf": {"family": ["VanEck Asset Management"]}}
    assert merge_source_metadata([d]) == {"etf": {"family": ["VanEck Asset Management"]}}


def test_merge_unions_and_dedupes_within_source():
    merged = merge_source_metadata([
        {"etf": {"category": ["Corporate Bonds"]}},
        {"etf": {"category": ["High Yield Bonds", "Corporate Bonds"]}},
    ])
    assert merged == {"etf": {"category": ["Corporate Bonds", "High Yield Bonds"]}}


def test_merge_preserves_first_seen_order():
    merged = merge_source_metadata([
        {"etf": {"category": ["B", "A"]}},
        {"etf": {"category": ["A", "C"]}},
    ])
    assert merged["etf"]["category"] == ["B", "A", "C"]


def test_merge_keeps_sources_separate():
    merged = merge_source_metadata([
        {"etf": {"family": ["VanEck Asset Management"]}},
        {"fred": {"frequency": ["Monthly"]}},
    ])
    assert merged == {
        "etf": {"family": ["VanEck Asset Management"]},
        "fred": {"frequency": ["Monthly"]},
    }


def test_merge_handles_empty_and_none_entries():
    assert merge_source_metadata([]) == {}
    assert merge_source_metadata([None, {}, {"fred": {}}]) == {"fred": {}}


# ---------- report_metadata_from_series ----------

def _entry(source, source_meta):
    return {"source": source, "metadata": {source: source_meta, "units": "USD"}}


def test_report_metadata_merges_two_same_source_series():
    tsi = [
        _entry("etf", {"family": ["VanEck Asset Management"], "category": ["Corporate Bonds"]}),
        _entry("etf", {"family": ["VanEck Asset Management"], "category": ["Government Bonds"]}),
    ]
    md = report_metadata_from_series(tsi)
    assert md == {"etf": {
        "family": ["VanEck Asset Management"],
        "category": ["Corporate Bonds", "Government Bonds"],
    }}


def test_report_metadata_mixed_sources():
    tsi = [
        _entry("etf", {"family": ["VanEck Asset Management"]}),
        _entry("fred", {"frequency": ["Monthly"]}),
    ]
    md = report_metadata_from_series(tsi)
    assert set(md) == {"etf", "fred"}
    assert md["fred"]["frequency"] == ["Monthly"]


def test_report_metadata_skips_entries_without_source_metadata():
    tsi = [
        {"source": "etf", "metadata": {"units": "USD"}},   # no etf key
        {"source": "fred"},                                    # no metadata at all
        _entry("etf", {"family": ["VanEck Asset Management"]}),
    ]
    md = report_metadata_from_series(tsi)
    assert md == {"etf": {"family": ["VanEck Asset Management"]}}


def test_report_metadata_empty_input():
    assert report_metadata_from_series([]) == {}
    assert report_metadata_from_series(None) == {}


def test_a_tag_can_never_contain_a_comma():
    """The report manager's form renders tags as one comma-separated field, which can
    only round-trip a list whose members hold no commas. Enforced in the normalizer
    every writer shares, rather than in that one form, because a model reaches for
    ["oil, gas"] as readily as ["oil", "gas"] -- and stored as a single label it is
    findable under neither word.
    """
    assert user_metadata_block(["oil, gas"])["tags"] == ["oil", "gas"]
    # Dedupe and casefold survive the split, so one field cannot smuggle a duplicate in.
    assert user_metadata_block(["Energy, energy"])["tags"] == ["energy"]
    assert user_metadata_block(["  a , , b  "])["tags"] == ["a", "b"]
    for stored in (user_metadata_block(["oil, gas"]), user_metadata_block(["a,b,c"])):
        assert all("," not in t for t in stored["tags"])
