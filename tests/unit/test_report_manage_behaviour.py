"""The report-manage page, executed: the edit form, the dirty gate, and the save.

`test_report_manage_app.py` proves the page is registered, bound and fed rows it can
read, and says outright that what the page DOES with them is covered here. This runs
its script through `app_page_harness`, the same stub DOM
`test_series_picker_behaviour.py` uses: no layout, no CSS, no real propagation, so
these assert logic only -- which element a handler reads, what it writes, what it
posts, and whether it throws.

The reply leg is observable because the harness's Promise settles synchronously: the
page posts a `tools/call` with an id, and `_answer` fires the host's reply for that
exact id, so everything the `.then` does -- the baseline moving, Save re-disabling, the
table re-rendering -- is readable afterwards. In a browser the callback would run in a
microtask after this program ended, which is why that was untestable before.

The rows are what `open_manage_report_view` really returned on 2026-11-28, trimmed to
two. The second one's `time_range_to`, `tags` and `note` are filled in by hand: every
saved report in that environment tracks the latest data, and the clearing cases need a
value to clear.

What this cannot see: the frame surviving the write, the height the card reports, and
whether the host answers `tools/call` at all. The last of those is why the page has a
host-refusal message, and that message's own branch IS exercised below.
"""

import json

import pytest

from apps.agentic.core.agents.series_metadata import user_metadata_block

import mcp_server.server as S

from app_page_harness import engine, run

needs_engine = pytest.mark.skipif(
    engine() is None,
    reason="no JavaScript engine (node or macOS osascript) on this machine")


@pytest.fixture(scope="module")
def page():
    return S._stamp(dict((u, h) for u, h, *_ in S._APP_PAGES)[S.REPORT_MANAGE_URI])


HOUSING = {
    "report_id": "c5ab3606-77c9-49c5-8c7d-3436dc29b88a",
    "report_title": "US housing prices",
    "report_description": "",
    "series_count": 2,
    "series": ["CSUSHPISA", "USSTHPI"],
    "time_range_from": "1975-01-01",
    "time_range_to": None,
    # The round-trip case: a list in the store, "us, housing" in the field.
    "tags": ["us", "housing"],
    "note": "",
}

MACRO = {
    "report_id": "4ba7b4eb-a0dc-4c77-ae63-8a89df2509a8",
    "report_title": "GDP and Unemployment",
    "report_description": "US GDP against the unemployment rate.",
    "series_count": 2,
    "series": ["GDP", "UNRATE"],
    "time_range_from": "1947-01-01",
    "time_range_to": "2020-12-31",
    "tags": ["macro"],
    "note": "Watch the spread.",
}

OK_RESULT = {"status": "ok", "count": 2, "reports": [HOUSING, MACRO]}


def _deliver(result: dict = OK_RESULT) -> str:
    """The host's tool-result notification, in the shape the page's listener reads."""
    return ("__fireWindow('message', {method:'ui/notifications/tool-result', "
            f"params:{{structuredContent:{json.dumps(result)}}}}});")


def _select(i: int) -> str:
    """Click the i-th table row, which is what `choose` is wired to."""
    return f"__get('rows').children[{i}].__fire('click');"


def _type(field: str, value: str) -> str:
    return (f"__get({json.dumps(field)}).value = {json.dumps(value)};"
            f"__get({json.dumps(field)}).__fire('input');")


SAVE = "__get('save').__fire('click');"


def _last_call(method: str = "tools/call") -> str:
    """The page's most recent request of that method, as the host saw it."""
    return ("__posted.filter(function(m){ return m && m.method === "
            + json.dumps(method) + "; }).pop()")


def _answer(body: dict, method: str = "tools/call") -> str:
    """Reply to the id the page posted, so its `.then` runs."""
    return ("(function(){ var c = " + _last_call(method) + ";"
            "if (!c) throw 'the page posted no " + method + "';"
            "__fireWindow('message', {jsonrpc:'2.0', id:c.id, result:"
            + json.dumps(body) + "});}());")


def _answer_error(message: str, method: str = "tools/call") -> str:
    """A JSON-RPC error from the host -- the leg a client with no handler takes."""
    return ("(function(){ var c = " + _last_call(method) + ";"
            "if (!c) throw 'the page posted no " + method + "';"
            "__fireWindow('message', {jsonrpc:'2.0', id:c.id, error:{message:"
            + json.dumps(message) + "}});}());")


def _echo(row: dict, changed: list[str], clipped: list[str] | None = None) -> dict:
    """What `update_report` answers, as a CallToolResult: the row AS STORED, plus what
    moved. `structuredContent` keeps its standard name on the proxy leg -- it is only
    the notification leg that renames it to `rawOutput`."""
    return {"structuredContent": {"status": "ok", "changed": changed,
                                  "clipped": clipped or [], **row}}


FORM = """
__result.form = {
  title: __get('title').value, desc: __get('desc').value,
  from: __get('from').value, to: __get('to').value,
  tags: __get('tags').value, note: __get('note').value
};
__result.save = __get('save').disabled;
__result.need = __get('need').textContent;
__result.status = __get('status').textContent;
__result.hidden = __get('form').classList.contains('hide');
"""


def _assert_clean(res):
    assert res.get("pageError") is None, f"the page threw: {res['pageError']}"
    assert res.get("stepError") is None, f"the steps threw: {res['stepError']}"
    assert res.get("harnessError") is None, res.get("harnessError")
    assert res.get("errors") == [], f"a handler threw: {res['errors']}"


# ---------- the floor ----------

@needs_engine
def test_the_page_runs_and_touches_no_element_its_markup_does_not_declare(page):
    """`unseeded` is the typo detector: an id the script reads that the markup never
    declares. A browser invents nothing, so such an element is null there and the page
    dies on first use. Six new ids landed with the form, which is six new chances."""
    res = run(page, _deliver() + _select(0) + _type("title", "x") + FORM)
    _assert_clean(res)
    assert res["unseeded"] == [], (
        f"the script touched ids the markup does not declare: {res['unseeded']}")
    assert "ui/initialize" in res["posted"]
    assert "ui/notifications/size-changed" in res["posted"]


@needs_engine
def test_the_form_is_hidden_until_a_row_is_selected(page):
    """Six empty fields under a table nobody has chosen from would read as a create
    form, and this page cannot create."""
    res = run(page, _deliver() + """
__result.beforeSelection = __get('form').classList.contains('hide');
__result.rows = __get('rows').children.length;
""" + _select(0) + "__result.after = __get('form').classList.contains('hide');")
    _assert_clean(res)
    assert res["rows"] == 2, "the envelope's rows did not reach the table"
    assert res["beforeSelection"] is True
    assert res["after"] is False


# ---------- populating ----------

@needs_engine
def test_selecting_a_row_fills_the_form_from_the_row_already_in_hand(page):
    """No second tool call feeds this. The row the view's own tool returned carries
    every field the form edits, so a round trip here would be a read that can fail
    against a report the page already has."""
    res = run(page, _deliver() + _select(1) + FORM + """
__result.editing = __get('editing').textContent;
__result.calls = __posted.filter(function(m){ return m && m.method === 'tools/call'; })
                         .length;
""")
    _assert_clean(res)
    assert res["form"] == {
        "title": "GDP and Unemployment",
        "desc": "US GDP against the unemployment rate.",
        "from": "1947-01-01", "to": "2020-12-31",
        "tags": "macro", "note": "Watch the spread."}
    assert res["calls"] == 0, "populating the form must cost no tool call"
    assert "GDP and Unemployment" in res["editing"], (
        "the form carries no report id, so the report it edits has to be named above it")


@needs_engine
def test_a_null_to_loads_as_an_empty_field(page):
    """`time_range_to` is null in the store and the table renders the word `latest`.
    An empty field is the form's version of that, and the label says so."""
    res = run(page, _deliver() + _select(0) + FORM)
    _assert_clean(res)
    assert res["form"]["to"] == ""
    assert res["form"]["tags"] == "us, housing"
    assert "blank = track the latest data" in page


# ---------- the dirty gate ----------

@needs_engine
def test_save_is_disabled_on_a_freshly_loaded_report(page):
    """The tags round trip is the case to get right: stored ["us","housing"] loaded
    into a field reading "us, housing" is CLEAN. Getting it wrong lights Save up on
    every selection, which trains the user to ignore it."""
    res = run(page, _deliver() + _select(0) + FORM)
    _assert_clean(res)
    assert res["form"]["tags"] == "us, housing"
    assert res["save"] is True, "a report nobody has edited has nothing to save"
    assert res["need"] == "", "nothing is wrong and nothing has been asked for"


@needs_engine
def test_save_is_disabled_on_a_report_carrying_every_field(page):
    """The same, for a row with a note, a tag and both dates -- so the clean compare is
    not an artifact of the empty fields in the first row."""
    res = run(page, _deliver() + _select(1) + FORM)
    _assert_clean(res)
    assert res["save"] is True
    assert res["need"] == ""


@needs_engine
def test_retyping_the_tags_with_other_spacing_and_case_is_still_clean(page):
    """`normal()` mirrors `user_metadata_block`: stripped, casefolded, deduped
    first-seen. The store normalizes on write, so a form that did not would offer to
    save "US , Housing" over the identical stored row, for ever."""
    res = run(page, _deliver() + _select(0)
              + _type("tags", "  US ,  Housing , us ") + FORM)
    _assert_clean(res)
    assert res["save"] is True
    assert res["need"] == "Nothing changed", (
        "once the user has typed, a Save that stays grey is news")


@needs_engine
def test_reordering_the_tags_is_a_change(page):
    """Compared as an ORDERED list, because the store keeps the order it was given --
    a set compare would call a visible reorder clean and leave it unsaved."""
    res = run(page, _deliver() + _select(0) + _type("tags", "housing, us") + FORM)
    _assert_clean(res)
    assert res["save"] is False
    assert res["need"] == ""


@needs_engine
def test_a_tag_the_store_can_hold_always_survives_the_comma_separated_field(page):
    """The form renders tags as ONE comma-separated field, so it can only round-trip a
    list whose members hold no commas. That is not a property the page can give itself:
    it is an invariant of what the store accepts, pinned beside this test in
    `test_series_metadata.py`. Here it is the consumer's half -- a normalised tag list
    loads clean, so merely SELECTING a tagged report never lights Save.

    Before `user_metadata_block` split on commas, a stored ["oil, gas"] came back from
    the field as ["oil", "gas"], so selecting that report marked the form dirty with
    nothing typed and saving it silently split the tag.
    """
    rows = [dict(HOUSING, tags=user_metadata_block(["oil, gas"])["tags"]), MACRO]
    res = run(page, _deliver({"status": "ok", "count": 2, "reports": rows})
              + _select(0) + FORM)
    _assert_clean(res)
    assert res["save"] is True, "a stored tag list must load clean"


@needs_engine
def test_one_keystroke_enables_save_and_reverting_it_disables_save_again(page):
    res = run(page, _deliver() + _select(0) + _type("title", "US housing prices!") + """
__result.afterTyping = __get('save').disabled;
""" + _type("title", "US housing prices") + FORM)
    _assert_clean(res)
    assert res["afterTyping"] is False
    assert res["save"] is True
    assert res["need"] == "Nothing changed"


@pytest.mark.parametrize("field,value,hint", [
    ("title", "   ", "A report must keep a title"),
    ("from", "", "A report must keep a start date"),
    ("from", "2015-1-1", "From must be a date like 2015-01-01"),
    ("to", "2026-02-31", "To must be a date like 2015-01-01, or blank for the "
                         "latest data"),
    ("to", "1900-01-01", "To is before From"),
])
@needs_engine
def test_an_unsaveable_edit_is_refused_in_page_with_its_reason(page, field, value, hint):
    """The store's own rules, checked before the write: report_title and
    time_range_from are NOT NULL, and a blank start reaches the store as NULL and comes
    back as an IntegrityError, which no door catches."""
    res = run(page, _deliver() + _select(1) + _type(field, value) + FORM + """
__result.calls = __posted.filter(function(m){ return m && m.method === 'tools/call'; })
                         .length;
""")
    _assert_clean(res)
    assert res["need"] == hint
    assert res["save"] is True, "a refused edit must not be saveable"
    assert res["calls"] == 0


# ---------- the write ----------

@needs_engine
def test_the_save_posts_one_update_report_carrying_exactly_what_moved(page):
    """Only the fields that moved, each as its normalised value: '' and [] are how
    update_report is told to CLEAR, and an absent field is how it is told to leave one
    alone. So an emptied `to` sends '' -- null there would mean the opposite."""
    res = run(page, _deliver() + _select(1)
              + _type("title", "GDP vs UNRATE")
              + _type("to", "")
              + _type("tags", "")
              + SAVE + """
var calls = __posted.filter(function(m){ return m && m.method === 'tools/call'; });
__result.calls = calls.length;
__result.name = calls[0].params.name;
__result.args = calls[0].params.arguments;
__result.saveWhileInFlight = __get('save').disabled;
__result.status = __get('status').textContent;
""")
    _assert_clean(res)
    assert res["calls"] == 1, "one write per Save, whatever moved"
    assert res["name"] == "update_report"
    assert res["args"] == {
        "report_id_or_title": MACRO["report_id"],
        "report_title": "GDP vs UNRATE",
        "date_to": "",
        "tags": [],
    }, "an untouched field must be absent, not sent empty"
    assert res["saveWhileInFlight"] is True, "a second click would write twice"
    assert "Saving" in res["status"]


@needs_engine
def test_the_reference_is_always_the_report_id(page):
    """A title fragment matching two reports changes neither, and the page has the id."""
    res = run(page, _deliver() + _select(0) + _type("note", "Case-Shiller.") + SAVE
              + "__result.ref = " + _last_call() + ".params.arguments.report_id_or_title;")
    _assert_clean(res)
    assert res["ref"] == HOUSING["report_id"]


@needs_engine
def test_a_successful_reply_resets_the_baseline_and_re_disables_save(page):
    """The ECHOED row becomes the baseline, not what was typed."""
    stored = dict(MACRO, report_title="GDP vs UNRATE", time_range_to=None, tags=[])
    res = run(page, _deliver() + _select(1)
              + _type("title", "GDP vs UNRATE") + _type("to", "") + _type("tags", "")
              + SAVE
              + _answer(_echo(stored, ["report_title", "date_to", "tags"]))
              + FORM + """
__result.row = __get('rows').children[1].innerHTML;
__result.drafted = __get('rows').children[1].className;
""")
    _assert_clean(res)
    assert res["save"] is True, "the saved row is the new baseline, so nothing is dirty"
    assert res["need"] == "", "touched resets with the baseline"
    assert res["form"]["title"] == "GDP vs UNRATE"
    assert res["form"]["to"] == "", "the echoed null reads as the empty field again"
    assert res["form"]["tags"] == ""
    assert "GDP vs UNRATE" in res["row"], "the table still showed the pre-save row"
    assert "latest" in res["row"], "a cleared range renders as `latest` again"
    assert "drafted" not in res["drafted"]
    assert "Saved" in res["status"] and "report_title" in res["status"]
    assert "The chat does not know about this yet" in res["status"], (
        "a page-side write is invisible to the chat, and the user cannot guess that")


@needs_engine
def test_the_stored_tags_not_the_typed_ones_become_the_baseline(page):
    """Typed "Energy, energy" is stored as the one tag "energy". Baselining the typed
    value would leave Save lit over a report that is already saved."""
    stored = dict(MACRO, tags=["energy"])
    res = run(page, _deliver() + _select(1) + _type("tags", "Energy, energy")
              + SAVE + _answer(_echo(stored, ["tags"])) + FORM)
    _assert_clean(res)
    assert res["form"]["tags"] == "energy"
    assert res["save"] is True


@needs_engine
def test_a_write_that_moved_nothing_says_so_rather_than_claiming_a_save(page):
    """The store compares against the stored row too and is the authority on what
    moved; "saved" over a no-op write is a claim this page cannot support."""
    res = run(page, _deliver() + _select(1) + _type("desc", "Something else.")
              + SAVE + _answer(_echo(MACRO, [])) + FORM)
    _assert_clean(res)
    assert "Nothing needed changing" in res["status"]


@needs_engine
def test_clipped_series_are_named_because_the_chart_will_not_mention_them(page):
    """A report's range clips every series on plot, so narrowing drops data from a
    chart that still looks entirely correct."""
    stored = dict(HOUSING, time_range_from="2025-01-01")
    res = run(page, _deliver() + _select(0) + _type("from", "2025-01-01")
              + SAVE + _answer(_echo(stored, ["date_from"], ["USSTHPI"])) + FORM + """
__result.kind = __get('status').className;
""")
    _assert_clean(res)
    assert "USSTHPI" in res["status"]
    assert "missing from the chart" in res["status"]
    assert "Widen the range" in res["status"]
    assert "bad" in res["kind"], "losing data silently is not a success line"


@needs_engine
def test_a_refusal_in_the_body_is_shown_and_leaves_the_edit_in_the_form(page):
    """yada's tools refuse in the body with status:"error", not as isError. Read as a
    success, the baseline would move to a row that was never stored and Save would go
    grey over unsaved edits."""
    detail = ("A report must keep a start date: time_range_from is NOT NULL.")
    res = run(page, _deliver() + _select(1) + _type("title", "GDP vs UNRATE")
              + SAVE
              + _answer({"structuredContent": {"status": "error", "detail": detail}})
              + FORM + """
__result.row = __get('rows').children[1].innerHTML;
__result.kind = __get('status').className;
""")
    _assert_clean(res)
    assert res["status"] == detail, "the tool's own words, verbatim"
    assert "bad" in res["kind"]
    assert res["save"] is False, "the edit is still in the form, so it can be retried"
    assert res["form"]["title"] == "GDP vs UNRATE"
    assert "GDP and Unemployment" in res["row"], (
        "a refused write must not replace the row in the table")


@needs_engine
def test_a_host_that_refuses_the_proxied_call_says_so_instead_of_dying(page):
    """`tools/call` from an App is inference, not observation (see
    series_picker_app.py's docstring). A host with no handler must produce a message,
    not a dead button."""
    res = run(page, _deliver() + _select(1) + _type("title", "GDP vs UNRATE")
              + SAVE + _answer_error("Method not found: tools/call") + FORM)
    _assert_clean(res)
    assert "The host refused tools/call" in res["status"]
    assert "nothing was written" in res["status"]
    assert res["save"] is False, "the retry path stays open"


# ---------- drafts ----------

@needs_engine
def test_a_draft_survives_switching_rows_and_coming_back(page):
    """Switching rows is a non-event on purpose: the alternative was a confirm dialog
    on every row click, inside a page that cannot open one."""
    res = run(page, _deliver() + _select(0) + _type("title", "Half a new title")
              + _select(1) + """
__result.away = {title: __get('title').value, save: __get('save').disabled,
                 marked: __get('rows').children[0].className,
                 other: __get('rows').children[1].className};
""" + _select(0) + FORM + """
__result.markedBack = __get('rows').children[0].className;
""")
    _assert_clean(res)
    assert res["away"]["title"] == "GDP and Unemployment", "the other row loaded clean"
    assert res["away"]["save"] is True
    assert "drafted" in res["away"]["marked"], (
        "edits that are nowhere on screen have to be marked in the table")
    assert "drafted" not in res["away"]["other"]
    assert res["form"]["title"] == "Half a new title", "the draft came back"
    assert res["save"] is False
    assert "drafted" not in res["markedBack"], (
        "the selected row's edits are on screen in the form, which is marker enough")


@needs_engine
def test_a_reply_arriving_after_the_user_moved_on_lands_on_the_right_row(page):
    """The write is in flight while the user clicks another row, so the form and the
    baseline on screen are not the ones this reply is about. Writing the echoed row
    into them would silently replace what they are typing."""
    stored = dict(HOUSING, report_title="US house prices")
    res = run(page, _deliver() + _select(0) + _type("title", "US house prices")
              + SAVE + _select(1)
              + _answer(_echo(stored, ["report_title"])) + """
__result.elsewhere = {title: __get('title').value,
                      editing: __get('editing').textContent,
                      save: __get('save').disabled,
                      marked: __get('rows').children[0].className};
""" + _select(0) + FORM)
    _assert_clean(res)
    assert res["elsewhere"]["title"] == "GDP and Unemployment", (
        "the reply overwrote the form of a different report")
    assert "GDP and Unemployment" in res["elsewhere"]["editing"]
    assert res["elsewhere"]["save"] is True
    assert "drafted" not in res["elsewhere"]["marked"], (
        "the draft was saved, so the row no longer holds edits nobody can see")
    assert res["form"]["title"] == "US house prices", "the saved row is what comes back"
    assert res["save"] is True


@needs_engine
def test_a_reverted_draft_is_not_kept(page):
    """`drafts` holds exactly the reports whose edits are nowhere visible. A row typed
    into and typed back would otherwise be marked for ever."""
    res = run(page, _deliver() + _select(0) + _type("title", "x")
              + _type("title", "US housing prices") + _select(1) + """
__result.marked = __get('rows').children[0].className;
""")
    _assert_clean(res)
    assert "drafted" not in res["marked"]


# ---------- the other leg ----------

@needs_engine
def test_plot_still_hands_off_through_ui_message_and_writes_nothing(page):
    """The chart has to come from the model's own plot_report: a proxied call runs no
    mount logic and would come back as PNG bytes for this page to draw."""
    res = run(page, _deliver() + _select(0) + "__get('plot').__fire('click');" + """
var msg = __posted.filter(function(m){ return m && m.method === 'ui/message'; });
__result.messages = msg.length;
__result.text = msg.length ? msg[0].params.content[0].text : null;
__result.calls = __posted.filter(function(m){ return m && m.method === 'tools/call'; })
                         .length;
""")
    _assert_clean(res)
    assert res["messages"] == 1
    assert res["text"] == "Plot the report with report_id " + HOUSING["report_id"], (
        "the parameter is named so the model passes the id, not the sentence")
    assert res["calls"] == 0


@needs_engine
def test_plotting_with_unsaved_edits_says_the_chart_will_not_show_them(page):
    """The chart is drawn from what is STORED by a tool that never sees this form, and
    with the form directly above the button the edits read as part of the request."""
    res = run(page, _deliver() + _select(0) + _type("title", "Half a new title")
              + "__get('plot').__fire('click');" + _answer({}, "ui/message") + """
__result.status = __get('status').textContent;
__result.plotted = __get('rows').children[0].className;
""")
    _assert_clean(res)
    assert "Your unsaved edits are not in it" in res["status"]
    assert "plotted" in res["plotted"]


# ---------- the filter reaches the fields this view can edit ----------

def _filter(page, text: str) -> list[str]:
    """The titles still shown after typing `text` into the filter box."""
    rows = [dict(HOUSING, tags=["us", "housing"], note="quarterly refresh"),
            dict(MACRO, tags=["energy", "commodities"], note="for the Q4 deck")]
    res = run(page, _deliver({"status": "ok", "count": 2, "reports": rows}) + f"""
__get('filter').value = {json.dumps(text)}; __get('filter').__fire('input');
__result.shown = __get('rows').children.map(function(tr){{ return tr.textContent; }});
""")
    _assert_clean(res)
    return res["shown"]


@needs_engine
@pytest.mark.parametrize("term,expected", [
    ("energy", "MACRO"),          # a tag, in neither title nor description
    ("commodities", "MACRO"),     # the second tag, so it is the list and not just [0]
    ("Q4 deck", "MACRO"),         # the note
    ("quarterly refresh", "HOUSING"),
])
def test_the_filter_finds_a_report_by_its_tag_or_note(page, term, expected, request):
    """Tags and the note are the only text about a report that its title need not
    contain -- and they are exactly what this view can now EDIT. Leaving them out of the
    filter meant the one surface that writes them could not find what it wrote.
    """
    shown = _filter(page, term)
    assert len(shown) == 1, f"{term!r} matched {len(shown)} rows: {shown}"
    want = (HOUSING if expected == "HOUSING" else MACRO)["report_title"]
    assert want in shown[0]


@needs_engine
def test_the_filter_still_matches_title_description_and_series_id(page):
    """The three it always had; widening must not have replaced them."""
    assert len(_filter(page, HOUSING["report_title"].lower())) == 1
    assert len(_filter(page, "CSUSHPISA".lower())) == 1
    assert len(_filter(page, "zzz no such text")) == 0
