"""The report-builder page, executed: what the Create button does, and the dead-end exits.

`test_app_pages_parse.py` proves the page parses; `test_series_picker_app.py` proves the
tool and the resource are wired together and says outright that "the page's own
JavaScript is not covered". This covers it, through `app_page_harness`, which is a stub
DOM rather than a browser: no layout, no CSS, no real propagation. So these assert logic
only -- which element a handler reads, what it writes, whether it throws.

The payloads are the shapes `open_create_report_view` really returns, taken from the
live server on 2026-11-28: an `ok` envelope with rows, and an `ambiguous_filter` one
carrying `series: []`, a `detail` and the four category paths under `available`.
"""

import json

import pytest

import mcp_server.server as S

from app_page_harness import engine, run

needs_engine = pytest.mark.skipif(
    engine() is None,
    reason="no JavaScript engine (node or macOS osascript) on this machine")


@pytest.fixture(scope="module")
def page():
    return S._stamp(dict((u, h) for u, h, *_ in S._APP_PAGES)[S.SERIES_PICKER_URI])


#: Two series in the hydrated shape, deliberately ONE PER SOURCE. A fixture of two FRED
#: rows would pass every test below while the page was still FRED-only.
ROWS = [
    {"source": "fred", "native_id": "GDP", "title": "Gross Domestic Product",
     "units": "Bil. of $", "frequency": "quarterly",
     "observation_start": "1947-01-01", "observation_end": "2026-06-01",
     "fetch_tool": "fetch_fred_series", "fetch_arg": "series_id",
     "extra": {"popularity": 95}},
    # No observation range, as every ETF row has none until its prices are fetched.
    {"source": "etf", "native_id": "SPY", "title": "SPDR S&P 500 ETF Trust",
     "units": "USD", "frequency": "daily",
     "observation_start": None, "observation_end": None,
     "fetch_tool": "fetch_etf_series", "fetch_arg": "ticker",
     "extra": {"family": "State Street Global Advisors", "exchange": "PCX"}},
]

OK_RESULT = {"status": "ok", "total": 2, "missing": [], "series": ROWS}

MISSING_RESULT = {
    "status": "ok", "total": 1, "series": ROWS[:1],
    "missing": ["etf:NOT_A_TICKER", "fred:NOPE"],
    "detail": "2 id(s) matched nothing and are not in the table: etf:NOT_A_TICKER, "
              "fred:NOPE. Check the spelling against search_fred or search_etf.",
}

def _deliver(result: dict) -> str:
    """The host's tool-result notification, in the shape the page's listener reads."""
    return ("__fireWindow('message', {method:'ui/notifications/tool-result', "
            f"params:{{structuredContent:{json.dumps(result)}}}}});")


# A row's checkbox: tbody > tr > td > input.
PICK_FIRST = """
var __cb = __get('rows').children[0].children[0].children[0];
__cb.checked = true; __cb.__fire('change');
"""


def _assert_clean(res):
    assert res.get("pageError") is None, f"the page threw: {res['pageError']}"
    assert res.get("stepError") is None, f"the steps threw: {res['stepError']}"
    assert res.get("harnessError") is None, res.get("harnessError")
    assert res.get("errors") == [], f"a handler threw: {res['errors']}"


@needs_engine
def test_the_page_runs_and_touches_no_element_its_markup_does_not_declare(page):
    """The floor above parsing: the IIFE reaches the end of its top-level code.

    `unseeded` is the typo detector -- an id the script reads that the markup never
    declares. A browser invents nothing, so such an element is always null there and
    the page dies on first use.
    """
    res = run(page, "__result.ok = true;")
    _assert_clean(res)
    assert res["unseeded"] == [], (
        f"the script touched ids the markup does not declare: {res['unseeded']}")
    # The handshake, and the height report without which the card is clipped at 200px.
    assert "ui/initialize" in res["posted"]
    assert "ui/notifications/size-changed" in res["posted"]


@needs_engine
def test_create_is_disabled_before_anything_is_chosen(page):
    res = run(page, "__result.disabled = __get('create').disabled;")
    _assert_clean(res)
    assert res["disabled"] is True


@needs_engine
def test_a_selection_alone_does_not_enable_create(page):
    """The change: it used to enable here, and the user found out the title was
    required only by clicking -- the one control that looked ready was the one that
    could not work."""
    res = run(page, _deliver(OK_RESULT) + PICK_FIRST + """
__result.rows = __get('rows').children.length;
__result.disabled = __get('create').disabled;
__result.label = __get('create').textContent;
__result.need = __get('need').textContent;
""")
    _assert_clean(res)
    assert res["rows"] == 2, "the envelope's rows did not reach the table"
    assert res["disabled"] is True
    assert res["label"] == "Create (1)", "the count still tracks the selection"
    assert res["need"] == "Give the report a title", (
        "a disabled button explains nothing by itself, so the reason must be on screen")


@needs_engine
def test_a_title_alone_does_not_enable_create(page):
    res = run(page, _deliver(OK_RESULT) + """
__get('title').value = 'Macro overview'; __get('title').__fire('input');
__result.disabled = __get('create').disabled;
__result.need = __get('need').textContent;
""")
    _assert_clean(res)
    assert res["disabled"] is True
    assert res["need"] == "Select at least one series"


@needs_engine
def test_both_together_enable_create_and_clear_the_hint(page):
    res = run(page, _deliver(OK_RESULT) + PICK_FIRST + """
__get('title').value = 'Macro overview'; __get('title').__fire('input');
__result.disabled = __get('create').disabled;
__result.need = __get('need').textContent;
""")
    _assert_clean(res)
    assert res["disabled"] is False
    assert res["need"] == ""


@needs_engine
def test_emptying_the_title_disables_create_again(page):
    """Whitespace is not a title. create_report would store it and the report would be
    unfindable by name."""
    res = run(page, _deliver(OK_RESULT) + PICK_FIRST + """
__get('title').value = 'Macro overview'; __get('title').__fire('input');
__result.enabled = !__get('create').disabled;
__get('title').value = '   '; __get('title').__fire('input');
__result.disabledAgain = __get('create').disabled;
""")
    _assert_clean(res)
    assert res["enabled"] is True
    assert res["disabledAgain"] is True


@needs_engine
def test_the_initial_state_shows_no_hint(page):
    """Both requirements unmet is the opening state, where a prompt is nagging rather
    than news."""
    res = run(page, "__result.need = __get('need').textContent;")
    _assert_clean(res)
    assert res["need"] == ""


# ---------- the dead end that `available` exists to end ----------

@needs_engine
def test_ids_that_matched_nothing_are_named_rather_than_dropped(page):
    """Replaces three tests of the old in-page search. The page no longer searches, so
    there are no candidate buttons to click: a bad id is something only the model can
    look up again. What the page owes the user is to SAY which ids are absent, because
    a table one row short with no explanation is the failure this design exists to
    avoid."""
    res = run(page, _deliver(MISSING_RESULT) + """
var box = __get('choices');
__result.shown = !box.classList.contains('hide');
__result.text = box.textContent;
__result.rows = __get('rows').children.length;
""")
    _assert_clean(res)
    assert res["shown"] is True
    assert "etf:NOT_A_TICKER" in res["text"] and "fred:NOPE" in res["text"]
    assert res["rows"] == 1, "the one id that resolved is still pickable"


@needs_engine
def test_the_page_posts_no_search_at_all(page):
    """The page used to proxy `search_fred` by name, which is what made it FRED-only.
    Nothing it does now should reach a search tool -- the model searched before the
    view opened."""
    res = run(page, _deliver(OK_RESULT) + """
__get('filter').value = 'gdp'; __get('filter').__fire('input');
var calls = __posted.filter(function(m){ return m && m.method === 'tools/call'; });
__result.names = calls.map(function(c){ return c.params.name; });
""")
    _assert_clean(res)
    assert res["names"] == [], "filtering is client-side and must post nothing"


#: Tick row `i` and give the report a title, which is what Create needs.
def _pick_and_create(i):
    return ("""
var __cb = __get('rows').children[%d].children[0].children[0];
__cb.checked = true; __cb.__fire('change');
__get('title').value = 'Probe'; __get('title').__fire('input');
__get('create').__fire('click');
var calls = __posted.filter(function(m){ return m && m.method === 'tools/call'; });
__result.name = calls.length ? calls[0].params.name : null;
__result.args = calls.length ? calls[0].params.arguments : null;
""" % i)


# One row at a time rather than both, because the fetch loop chains on each response
# and the harness has no way to answer an rpc -- so only the FIRST call is observable.
# Taken one source at a time that is enough, and sharper: each case pins a tool AND an
# argument name that a hardcoded page would get wrong.

@needs_engine
def test_create_fetches_a_fred_row_with_the_tool_and_argument_it_names(page):
    res = run(page, _deliver(OK_RESULT) + _pick_and_create(0))
    _assert_clean(res)
    assert res["name"] == "fetch_fred_series"
    assert res["args"] == {"series_id": "GDP"}


@needs_engine
def test_create_fetches_an_etf_row_with_the_tool_and_argument_it_names(page):
    """The discriminating case: a page still hardcoding `fetch_fred_series` and
    `series_id` -- which is what it did before -- fails exactly here."""
    res = run(page, _deliver(OK_RESULT) + _pick_and_create(1))
    _assert_clean(res)
    assert res["name"] == "fetch_etf_series"
    assert res["args"] == {"ticker": "SPY"}


@needs_engine
def test_an_etf_row_renders_with_blank_dates_and_its_source(page):
    """Blank is the correct rendering, not a gap: a fund's range is unknown until its
    prices are fetched. The Src column is what tells the user why."""
    res = run(page, _deliver(OK_RESULT) + """
var tds = __get('rows').children[1].children;
__result.cells = tds.map(function(c){ return c.textContent; });
""")
    _assert_clean(res)
    cells = res["cells"]
    assert "SPY" in cells[1] and "etf" in cells[2]
    assert cells[-1] == "" and cells[-2] == "", "an ETF row has no observation range"
