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


#: Two real series, trimmed to the columns the table draws.
ROWS = [
    {"series_id": "GDP", "title": "Gross Domestic Product", "units": "Bil. of $",
     "frequency_class": "quarterly", "popularity": 95,
     "observation_start": "1947-01-01", "observation_end": "2026-06-01"},
    {"series_id": "UNRATE", "title": "Unemployment Rate", "units": "Percent",
     "frequency_class": "monthly", "popularity": 92,
     "observation_start": "1948-01-01", "observation_end": "2026-10-01"},
]

OK_RESULT = {"status": "ok", "total": 2, "limit": 100, "series": ROWS}

AMBIGUOUS_RESULT = {
    "status": "ambiguous_filter", "total": 4, "limit": 100, "series": [],
    "detail": "'housing' matches 4 categories (exact name, 4 matches); no search was "
              "run. Call again with one of the paths in `available`, or describe_fred "
              "to compare them.",
    "available": {"category": [
        "Production & Business Activity > Housing",
        "Prices > Consumer Price Indexes (CPI and PCE) > Housing",
        "International Data > Indicators > Prices > Consumer Price Indexes > Housing",
        "International Data > Indicators > Production & Business Activity > Housing"]},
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
def test_an_ambiguous_category_offers_its_candidates_as_buttons(page):
    """The defect this closes: the tool's detail says to use "one of the paths in
    `available`" and the page rendered the detail and not the paths."""
    res = run(page, _deliver(AMBIGUOUS_RESULT) + """
var box = __get('choices');
__result.shown = !box.classList.contains('hide');
__result.groups = box.children.length;
__result.buttons = box.children[1].children.map(function(b){ return b.textContent; });
__result.pickerHidden = __get('picker').classList.contains('hide');
__result.sub = __get('sub').textContent;
""")
    _assert_clean(res)
    assert res["shown"] is True
    assert res["groups"] == 2, "one label plus one row of options"
    assert res["buttons"] == AMBIGUOUS_RESULT["available"]["category"], (
        "every candidate the tool offered must be clickable")
    assert res["pickerHidden"] is True, (
        "with no rows the filter, the table and the whole form below are noise")
    assert "4 categories" in res["sub"], "the tool's own explanation is still shown"


@needs_engine
def test_clicking_a_candidate_re_runs_the_search_through_the_proxy(page):
    """The candidate buttons must reach `search_fred` with the full path and the
    table's limit, not search_fred's default of 10."""
    res = run(page, _deliver(AMBIGUOUS_RESULT) + """
var b = __get('choices').children[1].children[0];
b.__fire('click');
var calls = __posted.filter(function(m){ return m && m.method === 'tools/call'; });
__result.calls = calls.length;
__result.name = calls.length ? calls[0].params.name : null;
__result.args = calls.length ? calls[0].params.arguments : null;
__result.sub = __get('sub').textContent;
""")
    _assert_clean(res)
    assert res["calls"] == 1
    assert res["name"] == "search_fred"
    assert res["args"] == {"category": "Production & Business Activity > Housing",
                           "limit": 100}
    assert "Searching" in res["sub"]


@needs_engine
def test_a_failed_query_offers_the_suggested_series_by_id(page):
    """`no_match` carries "ICSA — Initial Claims" strings; only the id is a search."""
    res = run(page, _deliver({
        "status": "no_match", "total": 0, "limit": 100, "series": [],
        "detail": "Nothing matched all of 'jobless claims'.",
        "available": {"series matching SOME of your terms": [
            "ICSA — Initial Claims",
            "CCSA — Continued Claims (Insured Unemployment)"]},
    }) + """
__get('choices').children[1].children[0].__fire('click');
var calls = __posted.filter(function(m){ return m && m.method === 'tools/call'; });
__result.args = calls.length ? calls[0].params.arguments : null;
""")
    _assert_clean(res)
    assert res["args"] == {"query": "ICSA", "limit": 100}, (
        "the em dash and the title must be stripped; search_fred matches an exact id")
