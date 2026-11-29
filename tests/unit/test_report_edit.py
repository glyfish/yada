"""`edit_report` against the real store: what clears, what survives, what is refused.

The partner to `test_report_user_metadata.py`, which pins the merge that keeps a title
edit from untagging a report. This pins the writer that is allowed to clear -- and
clearing is the one thing the merge makes impossible, so the two rules sit one function
apart and nothing but a test keeps them from being collapsed into each other.

Against Postgres, with a throwaway report deleted however each test ends, because every
failure this covers was invisible to any read that did not go through a write first:

* The silent wipe. `metadata` is rebuilt from the member series on every write, so a
  caller that assembled it would keep the tags and drop the derived catalogue -- and a
  report with no `fred` key stops answering `source='fred'` while still looking
  perfectly correct in every listing that does not filter. That is asserted through the
  filtered listing, not just by reading the column.
* The clear that silently did not happen. `user_metadata_block` omits an empty key and
  the store merges per key, so an emptied tag field arrives falsy and the STORED value
  wins. Before `replace_user_metadata`, removing a tag was unreachable from any door.
* The refusals. `time_range_from` is NOT NULL, and a blank one reaches the store as
  NULL and comes back as `IntegrityError: NotNullViolation` -- not a ValueError, so the
  tools' `except ValueError` does not catch it and it escapes as a protocol error the
  model cannot read. The guard is what makes it a ValueError, which is why the refusals
  are checked for their TYPE and not only for their message.

The last section goes through `update_report` on a real MCPServer, because the tool and
the writer were each verified with the other stubbed: their argument names and reply
keys agreed by contract and had never once been run together.
"""
import asyncio
from dataclasses import dataclass
from datetime import date, timedelta

import pytest

import mcp_server.server as S
from apps.agentic.agents.data.reports import edit_report, set_report_metadata
from apps.agentic.core.agents.series_metadata import (
    USER_METADATA_KEY, user_metadata_of,
)
from apps.agentic.db.report_cache import ReportCache
from apps.core import identity

OWNER = "ee4981fd-0692-4d3b-8da2-3839f5db372e"
#: A caller that is not the owner, so the owner scope is tested rather than assumed.
STRANGER = "00000000-0000-0000-0000-000000000000"

TITLE = "ZZ edit probe"
NOTE = "Watch the spread."
TAGS = ["energy", "macro"]


@dataclass(frozen=True)
class Probe:
    """The throwaway report, and the two dates computed from the series inside it."""
    report_id: str
    date_from: str          # the derived start: the earliest observation of the two
    early: str              # the series whose observations start first
    late: str               # the one that starts later, so a `date_to` can exclude it
    clips_the_late_one: str  # a `date_to` before the late series begins


@pytest.fixture
def probe():
    """A report over two series with DIFFERENT first observations, plus tags and a note.

    Different starts is what makes a selective `clipped` assertion possible: a `date_to`
    between the two leaves one series with observations in range and the other with
    none. Picked out of the series already cached in this environment rather than
    fetched, so the test writes one row and deletes it.
    """
    caller = identity.Caller(user_id=OWNER, name="test")
    with identity.scoped(caller):
        pool: dict[str, dict] = {}
        for report in ReportCache._list_reports_sync(owner=OWNER):
            for entry in report["time_series_info"]:
                if entry.get("observation_start") and entry.get("native_id"):
                    pool[entry["cache_id"]] = entry
        spread = sorted(pool.values(), key=lambda e: e["observation_start"])
        if len(spread) < 2 or (
                spread[0]["observation_start"] >= spread[-1]["observation_start"]):
            pytest.skip("needs two cached series with different first observations")
        early, late = spread[0], spread[-1]
        created = asyncio.run(S.server.call_tool("create_report", {
            "report_title": TITLE, "report_description": "throwaway",
            "cache_ids": [early["cache_id"], late["cache_id"]],
            "tags": list(TAGS), "note": NOTE}))
        report_id = (created.structured_content or {})["report_id"]
        try:
            yield Probe(
                report_id=report_id,
                date_from=early["observation_start"],
                early=early["native_id"],
                late=late["native_id"],
                clips_the_late_one=(
                    date.fromisoformat(late["observation_start"])
                    - timedelta(days=1)).isoformat())
        finally:
            ReportCache._delete_report_sync(report_id, owner=OWNER)


def stored(report_id: str) -> dict:
    """The row as the store holds it, read outside the writer's own return."""
    with identity.scoped(identity.Caller(user_id=OWNER, name="test")):
        return ReportCache._get_by_report_id_sync(report_id, owner=OWNER)


def authored(row: dict) -> dict:
    return user_metadata_of(row.get("metadata"))


def listed_under(source: str) -> list[str]:
    with identity.scoped(identity.Caller(user_id=OWNER, name="test")):
        return [r["report_title"]
                for r in ReportCache._list_reports_sync(source=source, owner=OWNER)]


# ---------- the row's own columns ----------

def test_a_title_only_edit_leaves_everything_else_alone(probe):
    """The whole reason the unedited columns are read off the resolved record:
    `_update_report_sync` is a whole-row replace with no partial update, so a field
    the caller did not mention is a field some writer has to hand back."""
    out = edit_report(probe.report_id, report_title=TITLE + " renamed", owner=OWNER)
    assert out["changed"] == ["report_title"]
    assert out["clipped"] == []
    assert out["report_title"] == TITLE + " renamed"
    assert out["report_description"] == "throwaway"
    assert len(out["time_series_info"]) == 2
    assert str(out["time_range_from"]) == probe.date_from
    assert out["time_range_to"] is None
    assert authored(out) == {"tags": TAGS, "note": [NOTE]}


def test_a_title_only_edit_keeps_the_report_answering_its_source(probe):
    """The silent wipe. `report_metadata_from_series` takes only the series list, so
    the catalogue has to be rebuilt from the STORED entries -- a caller passing
    `metadata={}` would keep the tags, drop the `fred` key and take the report out of
    every source-filtered listing, with every unfiltered listing still perfect."""
    assert TITLE in listed_under("fred"), "the fixture's own report is not findable"
    edit_report(probe.report_id, report_title=TITLE + " renamed", owner=OWNER)
    row = stored(probe.report_id)
    assert "fred" in row["metadata"]
    assert row["metadata"]["fred"].get("category_name"), (
        "the derived catalogue is the key's contents, not just the key")
    assert USER_METADATA_KEY in row["metadata"]
    assert TITLE + " renamed" in listed_under("fred")


def test_the_description_is_cleared_to_the_empty_string(probe):
    """`report_description` is NOT NULL with a '' default, so there is no third state
    for a page to render."""
    out = edit_report(probe.report_id, report_description="", owner=OWNER)
    assert out["changed"] == ["report_description"]
    assert out["report_description"] == ""
    assert stored(probe.report_id)["report_description"] == ""


def test_date_to_is_set_and_then_cleared_back_to_tracking_the_latest(probe):
    """Clearing this one is meaningful rather than refused: NULL means "the latest
    data", which is what the table renders as `latest`."""
    out = edit_report(probe.report_id, date_to="2020-12-31", owner=OWNER)
    assert out["changed"] == ["date_to"]
    assert str(out["time_range_to"]) == "2020-12-31"

    back = edit_report(probe.report_id, date_to="", owner=OWNER)
    assert back["changed"] == ["date_to"]
    assert back["time_range_to"] is None
    assert stored(probe.report_id)["time_range_to"] is None


def test_resending_the_stored_values_moves_nothing(probe):
    """`changed` is measured against the record that was resolved, not against what
    the caller sent -- a form Save posts what it holds, and a field retyped to the
    value it already had has not changed."""
    out = edit_report(probe.report_id, report_title=TITLE,
                      report_description="throwaway", date_from=probe.date_from,
                      tags=list(TAGS), note=NOTE, owner=OWNER)
    assert out["changed"] == []


def test_the_normalized_value_is_what_counts_as_changed(probe):
    """Tags are casefolded and deduped on write, so "Energy" over a stored "energy" is
    not an edit. Compared after the write for exactly that reason."""
    out = edit_report(probe.report_id, tags=["Energy", " MACRO "], owner=OWNER)
    assert out["changed"] == []
    assert authored(out)["tags"] == TAGS


def test_a_reorder_is_a_change(probe):
    """The store keeps the list in the order it was given, so the order is data."""
    out = edit_report(probe.report_id, tags=list(reversed(TAGS)), owner=OWNER)
    assert out["changed"] == ["tags"]
    assert authored(out)["tags"] == list(reversed(TAGS))


# ---------- clearing the authored block ----------

def test_an_empty_list_clears_the_tags_and_keeps_the_note(probe):
    """The write that was unreachable before `replace_user_metadata`: the merge is per
    key and an emptied block is falsy, so the stored tags won every time."""
    out = edit_report(probe.report_id, tags=[], owner=OWNER)
    assert out["changed"] == ["tags"]
    assert authored(out) == {"note": [NOTE]}
    assert authored(stored(probe.report_id)) == {"note": [NOTE]}


def test_tags_left_out_entirely_are_not_touched(probe):
    """`None` means leave it alone, and it has to differ from `[]` -- the whole
    distinction a Save button needs."""
    out = edit_report(probe.report_id, tags=None, note="Revised.", owner=OWNER)
    assert out["changed"] == ["note"]
    assert authored(out) == {"tags": TAGS, "note": ["Revised."]}


def test_an_empty_note_clears_it_and_keeps_the_tags(probe):
    out = edit_report(probe.report_id, note="", owner=OWNER)
    assert out["changed"] == ["note"]
    assert authored(out) == {"tags": TAGS}
    assert authored(stored(probe.report_id)) == {"tags": TAGS}


def test_clearing_both_leaves_no_authored_key_but_keeps_the_catalogue(probe):
    """An empty block must not be written as `{"user": {}}`: `source_present` tests
    top-level keys, so a shell would make this report answer a has-metadata test."""
    out = edit_report(probe.report_id, tags=[], note="", owner=OWNER)
    assert sorted(out["changed"]) == ["note", "tags"]
    row = stored(probe.report_id)
    assert USER_METADATA_KEY not in row["metadata"]
    assert "fred" in row["metadata"]
    assert TITLE in listed_under("fred")


def test_set_report_metadata_still_cannot_clear(probe):
    """The divergence, pinned from the other side. `set_report_metadata` is shipped and
    merge-only, and a model acting on one sentence must not be able to discard a note
    the user dictated last week -- so the two writers have to keep disagreeing."""
    out = set_report_metadata(probe.report_id, tags=[], owner=OWNER)
    assert user_metadata_of(out.get("metadata"))["tags"] == TAGS
    assert authored(stored(probe.report_id))["tags"] == TAGS


# ---------- the refusals ----------

def _unchanged(probe):
    row = stored(probe.report_id)
    assert row["report_title"] == TITLE
    assert str(row["time_range_from"]) == probe.date_from
    assert authored(row) == {"tags": TAGS, "note": [NOTE]}


def test_a_blank_start_date_is_refused_as_a_value_error(probe):
    """Measured: left to the store it reaches `_as_date` as None and raises
    IntegrityError on time_range_from, which the tool layer's `except ValueError` does
    not catch, so it escapes as a protocol error."""
    with pytest.raises(ValueError, match="start date"):
        edit_report(probe.report_id, date_from="   ", owner=OWNER)
    _unchanged(probe)


def test_an_empty_title_is_refused_as_a_value_error(probe):
    with pytest.raises(ValueError, match="title"):
        edit_report(probe.report_id, report_title="  ", owner=OWNER)
    _unchanged(probe)


@pytest.mark.parametrize("field", ["date_from", "date_to"])
def test_a_malformed_date_is_refused_naming_the_field(probe, field):
    """The store parses with the same `date.fromisoformat`, but from inside the UPDATE
    and with a message that does not say which of the two dates was wrong."""
    with pytest.raises(ValueError, match=field):
        edit_report(probe.report_id, owner=OWNER, **{field: "01/02/2015"})
    _unchanged(probe)


def test_a_date_that_looks_iso_and_is_not_a_day_is_refused(probe):
    """2026-02-31 passes a regex and is not a date."""
    with pytest.raises(ValueError, match="date_to"):
        edit_report(probe.report_id, date_to="2026-02-31", owner=OWNER)
    _unchanged(probe)


def test_a_title_fragment_resolves_like_it_does_at_every_other_door(probe):
    """The page always sends the id, and a model reading a report back has seen the
    title. Both doors reach this writer."""
    out = edit_report(TITLE, report_description="found by title", owner=OWNER)
    assert out["changed"] == ["report_description"]
    assert str(out["report_id"]) == probe.report_id


def test_two_reports_of_one_name_refuse_and_say_what_was_being_attempted(probe):
    """`action="edit"` only names the verb in the ambiguity message, which is how each
    door says what the caller was trying to do with the report it could not pick. The
    candidates come back so the next call can name an id."""
    with identity.scoped(identity.Caller(user_id=OWNER, name="test")):
        ids = [e["cache_id"] for e in stored(probe.report_id)["time_series_info"]]
        twin = asyncio.run(S.server.call_tool("create_report", {
            "report_title": TITLE, "cache_ids": ids[:1]}))
        twin_id = (twin.structured_content or {})["report_id"]
    try:
        with pytest.raises(ValueError, match="edit one by its id"):
            edit_report(TITLE, report_title="renamed by a fragment", owner=OWNER)
        _unchanged(probe)
    finally:
        with identity.scoped(identity.Caller(user_id=OWNER, name="test")):
            ReportCache._delete_report_sync(twin_id, owner=OWNER)


def test_a_row_that_vanished_mid_write_is_reported_not_returned_empty(probe,
                                                                      monkeypatch):
    """The one branch nothing outside can reach: the row has to be deleted between the
    resolve and the UPDATE. Stubbed, because returning a success carrying no row is
    the failure this guards and it cannot be staged against Postgres."""
    monkeypatch.setattr(ReportCache, "_update_report_sync",
                        staticmethod(lambda **kwargs: None))
    with pytest.raises(ValueError, match="may have just been deleted"):
        edit_report(probe.report_id, report_title="x", owner=OWNER)


def test_an_unknown_report_and_another_owners_report_refuse_alike(probe):
    """Owner-scoped resolution, so a stranger gets the answer for a report that does
    not exist -- the existence of someone else's report is not theirs to learn."""
    with pytest.raises(ValueError, match="No report found matching"):
        edit_report("no such report at all", report_title="x", owner=OWNER)
    with pytest.raises(ValueError, match="No report found matching"):
        edit_report(probe.report_id, report_title="x", owner=STRANGER)
    _unchanged(probe)


# ---------- clipping ----------

def test_narrowing_the_range_names_the_series_that_fell_outside(probe):
    """The range is a hard clipping bound at plot time, so narrowing drops data from a
    chart that still looks entirely correct. Reported rather than refused: clipping a
    series is a legitimate edit, and only the caller knows whether it was meant."""
    out = edit_report(probe.report_id, date_to=probe.clips_the_late_one, owner=OWNER)
    assert out["clipped"] == [probe.late], (
        f"{probe.late} begins after the new end date; {probe.early} does not")
    assert str(out["time_range_to"]) == probe.clips_the_late_one
    assert "date_to" in out["changed"], "the write landed, clipping and all"


def test_a_range_outside_every_series_names_them_all(probe):
    """The case that fails a turn LATER: with nothing in range `plot_report` raises,
    one turn after the page said saved."""
    out = edit_report(probe.report_id, date_from="2035-01-01", owner=OWNER)
    assert sorted(out["clipped"]) == sorted([probe.early, probe.late])


def test_an_untouched_range_clips_nothing(probe):
    out = edit_report(probe.report_id, report_title=TITLE + " renamed", owner=OWNER)
    assert out["clipped"] == []


def test_clipped_describes_the_range_that_landed_not_how_it_moved(probe):
    """So a report already narrower than one of its series reports that series on
    every later edit, including one that touched no date. That is the right reading of
    the field -- the question a plot asks is which series have no data in range, not
    which edit removed them -- but it means the page's wording ("now wholly outside")
    overstates a title-only save."""
    edit_report(probe.report_id, date_to=probe.clips_the_late_one, owner=OWNER)
    out = edit_report(probe.report_id, report_title=TITLE + " renamed", owner=OWNER)
    assert out["changed"] == ["report_title"]
    assert out["clipped"] == [probe.late]


# ---------- through the tool, on a real server ----------

def _call(name: str, args: dict) -> dict:
    with identity.scoped(identity.Caller(user_id=OWNER, name="test")):
        result = asyncio.run(S.server.call_tool(name, args))
    assert result.is_error is False, "a refusal belongs in the body, not on the wire"
    return result.structured_content or {}


#: Every key the page reads off the reply. It replaces its row in the table with this
#: object and baselines the next edit against it, so a missing one is a form that goes
#: dirty on its own.
PAGE_KEYS = ("status", "changed", "clipped", "report_id", "report_title",
             "report_description", "series", "series_count", "time_range_from",
             "time_range_to", "tags", "note")


def test_the_tool_and_the_writer_agree_on_a_real_write(probe):
    """Each layer was verified with the other stubbed: the tool over a real MCPServer
    with `edit_report` replaced, the writer against Postgres with no tool in sight. So
    the argument names and the reply keys agreed by contract and had never been run
    together."""
    out = _call("update_report", {
        "report_id_or_title": probe.report_id,
        "report_title": TITLE + " via the tool",
        "date_to": probe.clips_the_late_one,
        "tags": [],
    })
    assert out["status"] == "ok"
    assert sorted(out["changed"]) == ["date_to", "report_title", "tags"]
    assert out["clipped"] == [probe.late]
    for key in PAGE_KEYS:
        assert key in out, f"the page reads {key} off this reply"
    assert out["report_title"] == TITLE + " via the tool"
    assert out["time_range_to"] == probe.clips_the_late_one
    assert out["tags"] == []
    assert out["note"] == NOTE, "the half that was not sent is carried forward"
    assert out["series_count"] == 2


def test_the_tool_clears_date_to_with_an_empty_string_which_is_what_the_page_sends(probe):
    """The page never sends null there -- null means leave it alone. If the writer only
    cleared on null, clearing would silently do nothing and Save would re-disable over
    an unchanged report."""
    _call("update_report", {"report_id_or_title": probe.report_id,
                            "date_to": "2020-12-31"})
    out = _call("update_report", {"report_id_or_title": probe.report_id,
                                  "date_to": ""})
    assert out["time_range_to"] is None
    assert out["changed"] == ["date_to"]


def test_a_refusal_comes_back_in_the_body_for_the_model_to_read(probe):
    """Not as a protocol error: all of these are things the model can fix from the
    text."""
    out = _call("update_report", {"report_id_or_title": probe.report_id,
                                  "date_from": ""})
    assert out["status"] == "error"
    assert "start date" in out["detail"]
    _unchanged(probe)


def test_an_unknown_report_refuses_in_the_body_too(probe):
    out = _call("update_report", {"report_id_or_title": "no such report at all",
                                  "report_title": "x"})
    assert out["status"] == "error" and out.get("detail")


# ---------- what the model is told ----------

@pytest.fixture(scope="module")
def tools():
    return {t.name: t for t in asyncio.run(S.server.list_tools())}


def test_the_tool_takes_only_the_report_as_required(tools):
    """The page posts only the fields that moved, so anything else turning required
    would break Save on a server restart the page did not get."""
    schema = tools["update_report"].input_schema
    assert schema.get("required") == ["report_id_or_title"]
    assert set(schema["properties"]) == {
        "report_id_or_title", "report_title", "report_description", "date_from",
        "date_to", "tags", "note"}


def test_the_schema_is_what_stops_a_bare_tag_string(tools):
    """`user_metadata_block` iterates whatever it is given, so a bare "energy, macro"
    would be stored as eleven one-character tags -- a hazard this tool shares with
    create_report and set_report_metadata. The `list[str]` annotation is the whole
    guard, and it refuses before the body runs, so nothing is written."""
    schema = tools["update_report"].input_schema["properties"]["tags"]
    options = schema.get("anyOf") or [schema]
    arrays = [o for o in options if o.get("type") == "array"]
    assert arrays and arrays[0]["items"]["type"] == "string"
    with pytest.raises(Exception, match="valid list"):
        with identity.scoped(identity.Caller(user_id=OWNER, name="test")):
            asyncio.run(S.server.call_tool("update_report", {
                "report_id_or_title": TITLE, "tags": "energy, macro"}))


@pytest.mark.parametrize("claim", ["[]", "clipped", "set_report_metadata"])
def test_the_description_states_the_clearing_rule_and_the_divergence(tools, claim):
    """These tools are chosen by an LLM from the description alone, and the asymmetry
    between this and `set_report_metadata` is otherwise discovered: reaching for the
    merge-only one to remove a tag leaves the tag there and reports success."""
    assert claim in (tools["update_report"].description or ""), claim


def test_the_merge_only_tool_names_the_one_that_can_clear(tools):
    """Said on both sides, so the divergence lives in the prose rather than in a
    surprise."""
    assert "update_report" in (tools["set_report_metadata"].description or "")
