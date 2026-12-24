"""The report-builder App: registered, bound, and fed a payload it can read.

Every failure this pins is silent server-side. A page that is not registered still
lets its tool register and advertise an App, and fails only at render time in the
client. A tool whose `_meta` lacks the nested `ui` entry still answers normally, and
Goose just prints rows into a collapsed accordion instead of mounting the picker. A
tool with no output schema still returns rows, and `structuredContent` arrives as None
in the App -- the same defect that broke the plotting notebook, one surface over.

So these assert the wiring, not the behaviour of the search, which `search_fred`
already owns. The page's own JavaScript is not covered: there is no harness for an App
page, and verifying it means opening it in a client.
"""
import pytest

import mcp_server.server as S
from mcp_server.picker_tools import MAX_SERIES


@pytest.fixture(scope="module")
def tools():
    import asyncio
    return {t.name: t for t in asyncio.run(S.server.list_tools())}


@pytest.fixture(scope="module")
def resource_uris():
    import asyncio
    return [str(r.uri) for r in asyncio.run(S.server.list_resources())]


# ---------- the page exists and is served ----------

def test_the_picker_page_is_registered(resource_uris):
    assert S.SERIES_PICKER_URI in resource_uris


def test_both_app_pages_are_served(resource_uris):
    """The registry replaced four single-App constants; this is what it bought."""
    assert {S.PLOT_URI, S.SERIES_PICKER_URI} <= set(resource_uris)


def test_every_registered_page_is_stamped_with_its_own_build():
    """Two pages means a restart that picked up only one is now possible, and a stale
    build must be visible rather than read as a code bug."""
    builds = set()
    for uri, html, *_ in S._APP_PAGES:
        stamped = S._stamp(html)
        assert "__BUILD__" not in stamped, f"{uri} still carries the placeholder"
        builds.add(stamped)
    assert len(builds) == len(S._APP_PAGES), "two pages stamped identically"


# ---------- the binding Goose actually reads ----------

def test_the_opener_is_bound_to_the_picker_page(tools):
    """`get_tool_resource_uri` reads _meta['ui']['resourceUri'] and nothing else."""
    meta = tools["open_create_report_view"].meta or {}
    assert meta.get("ui") == {
        "resourceUri": S.SERIES_PICKER_URI, "visibility": ["model", "app"],
    }


def test_the_chart_tools_are_still_bound_to_the_chart_page(tools):
    """Threading a second (uri, meta) pair through register() must not cross them."""
    for name in ("plot", "plot_report", "plot_series"):
        meta = tools[name].meta or {}
        assert (meta.get("ui") or {}).get("resourceUri") == S.PLOT_URI, name


def test_binding_an_unregistered_page_is_refused():
    """`@apps.tool` raises for a missing resource; `add_tool(meta=...)` does not, so a
    typo would advertise an App that renders nothing. _bind is that missing check."""
    with pytest.raises(ValueError, match="not a registered App page"):
        S._bind("ui://yada/does-not-exist")


@pytest.mark.parametrize("uri", [S.PLOT_URI, S.SERIES_PICKER_URI])
def test_binding_a_registered_page_is_allowed(uri):
    assert S._bind(uri)["ui"]["resourceUri"] == uri


# ---------- the payload the page reads ----------

def test_the_opener_publishes_an_output_schema(tools):
    """Without one the reply is text-only and the App's structuredContent is None."""
    assert tools["open_create_report_view"].output_schema is not None


def test_the_opener_description_steers_the_model_off_the_write_tools(tools):
    """The view saves the report itself. A model that also calls create_report makes a
    duplicate, and the proxied save is invisible to it, so the description is the only
    place that can say so."""
    d = tools["open_create_report_view"].description or ""
    assert "create_report" in d and "fetch_fred_series" in d
    # It must also send the model to search FIRST, since the view no longer searches:
    # opened with no ids it has nothing to show, and the model is the only thing that
    # can translate "inflation" into the series that measures it.
    assert "search_fred" in d and "search_etf" in d
    # And say what a bad id looks like, because the view reports rather than drops them.
    assert "missing" in d


# ---------- the opener hydrates ids, from either catalogue ----------
# These replace three tests of the old contract -- a clamped `limit`, FredSeries-shaped
# rows, and a `total` bigger than the page. The opener no longer searches, so none of
# those exist: it takes ids the model already chose and reads the authoritative row for
# each. What is worth pinning is that both catalogues answer through one call, that the
# order the model chose survives, and that an id matching nothing is REPORTED.

def _open(series):
    import asyncio
    r = asyncio.run(S.server.call_tool("open_create_report_view", {"series": series}))
    return r.structured_content or {}


def test_one_call_hydrates_both_catalogues():
    """The capability the old view structurally could not have: one picker holding a
    FRED series and an ETF, which is what 'a report on housing prices' needs."""
    sc = _open(["fred:CSUSHPINSA", "etf:VNQ"])
    assert sc["status"] == "ok"
    assert [r["source"] for r in sc["series"]] == ["fred", "etf"]
    assert [r["native_id"] for r in sc["series"]] == ["CSUSHPINSA", "VNQ"]


def test_the_order_the_model_chose_is_kept():
    """A candidate list is ranked by whatever the model was asked for. Re-sorting it
    here would discard that for no reason the user could see."""
    asked = ["etf:SPY", "fred:GDP", "etf:QQQ", "fred:UNRATE"]
    assert [f"{r['source']}:{r['native_id']}" for r in _open(asked)["series"]] == asked


def test_an_id_that_matches_nothing_is_reported_not_dropped():
    """The failure this design has to avoid: a model invents an id, the table is one
    row short, and nothing says why."""
    sc = _open(["fred:GDP", "etf:NOT_A_TICKER", "fred:NOT_A_SERIES", "nonsense"])
    assert [r["native_id"] for r in sc["series"]] == ["GDP"]
    assert sorted(sc["missing"]) == sorted(
        ["etf:NOT_A_TICKER", "fred:NOT_A_SERIES", "nonsense"])
    assert "matched nothing" in (sc["detail"] or "")


def test_the_rows_carry_every_column_the_table_draws():
    """The page renders id, source, title, units, frequency and the two observation
    dates, and submits with fetch_tool/fetch_arg. A field renamed here blanks a column
    or breaks Create silently."""
    sc = _open(["fred:GDP", "etf:SPY"])
    for row in sc["series"]:
        for field in ("source", "native_id", "title", "units", "frequency",
                      "observation_start", "observation_end", "fetch_tool",
                      "fetch_arg", "extra"):
            assert field in row, f"{row.get('native_id')}: {field}"


def test_each_row_names_the_tool_and_the_argument_that_fetches_it():
    """The page holds no source-specific tool name, so these two fields are the whole
    mechanism. They come from SERIES_SOURCE_SPECS, not from anyone retyping them."""
    rows = {r["native_id"]: r for r in _open(["fred:GDP", "etf:SPY"])["series"]}
    assert (rows["GDP"]["fetch_tool"], rows["GDP"]["fetch_arg"]) == \
        ("fetch_fred_series", "series_id")
    assert (rows["SPY"]["fetch_tool"], rows["SPY"]["fetch_arg"]) == \
        ("fetch_etf_series", "ticker")


def test_an_etf_range_comes_from_outside_the_catalogue_and_says_so():
    """The two sources know different things about themselves, and the row records
    which. FRED publishes coverage in its catalogue. `security` has no date column at
    all, so an ETF range is either recovered from a previous fetch -- flagged
    `range_from_cache` -- or looked up from the provider when the view opens.

    Blank remains a legitimate answer for a fund nobody has fetched and the provider
    cannot date, which is why the table renders the cell empty rather than hiding the
    column. What must never happen is an ETF range presented as catalogue-authoritative:
    `range_from_cache` is how a reader tells a slightly stale end from an exact one."""
    rows = {r["native_id"]: r for r in _open(["fred:GDP", "etf:SPY"])["series"]}

    assert rows["GDP"]["observation_start"] and rows["GDP"]["observation_end"]
    assert rows["GDP"]["range_from_cache"] is False, (
        "FRED's own catalogue is authoritative and must never be marked second-hand")

    # SPY has been fetched, so its range is recoverable without asking the provider.
    assert rows["SPY"]["observation_start"], "a fetched ETF should carry its range"
    assert rows["SPY"]["range_from_cache"] is True


def test_asking_for_nothing_is_an_error_that_says_what_to_do():
    sc = _open([])
    assert sc["status"] == "error"
    assert "search_fred" in sc["detail"] and "search_etf" in sc["detail"]


def test_more_ids_than_the_view_holds_is_refused_rather_than_truncated():
    """Silently keeping the first 200 would show the user a subset the model believes
    it sent whole."""
    sc = _open([f"fred:X{i}" for i in range(MAX_SERIES + 1)])
    assert sc["status"] == "error"
    assert str(MAX_SERIES) in (sc["detail"] or "")


# ---------- the header names the cell beneath it ----------

def test_each_header_sits_over_the_field_it_names():
    """Shipped broken once: a header edit was lost when its script aborted before
    writing the file, while the cell edit landed. The counts still matched -- a Src
    column was added and Pop. removed -- so every label sat one column off its data
    ("Title" over `fred`, "Units" over the title, "Pop." over the frequency) and the
    table looked entirely plausible.

    Counting columns cannot catch that, and the harness has no `parentNode` to walk, so
    this reads the markup and the append expression and checks they agree field by
    field."""
    import re
    page = dict((u, h) for u, h, *_ in S._APP_PAGES)[S.SERIES_PICKER_URI]

    headers = [h.strip() for h in re.findall(r"<th[^>]*>([^<]*)</th>", page)]
    headers = [h for h in headers if h]          # the select-all cell carries an input

    appended = re.search(r"tr\.append\(cc, idc,(.*?)\);", page, re.S).group(1)
    fields = ["native_id"] + re.findall(r"td\(r\.(\w+)", appended)

    expected = {
        "ID": "native_id", "Src": "source", "Title": "title", "Units": "units",
        "Freq": "frequency", "Start": "observation_start", "End": "observation_end",
    }
    assert len(headers) == len(fields), (
        f"{len(headers)} headers {headers} over {len(fields)} cells {fields}")
    for header, field in zip(headers, fields):
        assert expected.get(header) == field, (
            f"header {header!r} sits over r.{field}, not r.{expected.get(header)}")
