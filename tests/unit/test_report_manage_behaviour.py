"""The report-manage page, executed: the edit form, the dirty gate, the save, the delete.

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

Delete is driven here as the two clicks it is: the host has no dialog to borrow -- both
frames are sandboxed without `allow-modals`, so `window.confirm` returns FALSE without
drawing anything -- so the confirmation is markup, and markup is what a stub DOM can
click. Its failure branches are the reason the section is long: a refusal that means the
report was already gone and one that means nothing was written have opposite effects on
the row, and a reply that never arrives must claim neither.

What this cannot see: the frame surviving the write, and whether the host answers
`tools/call` at all. The last of those is why the page has a host-refusal message, and
that message's own branch IS exercised below. The card's height is stubbed rather than
laid out, so the one test that reads it supplies its own measurement and says so.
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


# ---------- deleting ----------
# The confirmation cannot borrow the host's dialog: both frames are sandboxed without
# allow-modals, so `window.confirm` returns FALSE without drawing anything. So it is
# this page's own markup, and two clicks drive it -- which is the one thing the stub DOM
# is good at. What it still cannot see is the frame SHRINKING after the row goes:
# `document.body.__height` is a fixed 300 here, so `size-changed` never varies. What is
# observable is that the redraw ran, and that it ran last.

#: A report holding ONE series, for the singular half of the confirmation copy.
SOLO = dict(HOUSING, series=["CSUSHPISA"], series_count=1)

#: `delete_report`'s own words for an id it cannot find. The page matches this sentence
#: to decide the row describes a report the store does not have -- so if the tool's
#: wording changes, this test is where it shows up rather than in a user's table.
NO_SUCH = ("No report " + HOUSING["report_id"] + " to delete. Find it with "
           "search_reports and pass its report_id.")

DEL = "__get('del').__fire('click');"
CONFIRM = "__get('confirmdel').__fire('click');"
CANCEL = "__get('cancel').__fire('click');"
# `document.addEventListener` is forwarded to `document.body` by the shim, and the page
# binds Escape on `document` because the host binds it only while fullscreen.
ESCAPE = "document.body.__fire('keydown', {key:'Escape'});"


def _deleted(report_id: str) -> dict:
    """What `delete_report` answers on the proxy leg: status ok and the id."""
    return {"structuredContent": {"status": "ok", "report_id": report_id}}


def _refused(detail: str) -> dict:
    """A refusal in the BODY, which is how yada's tools refuse -- not as isError."""
    return {"structuredContent": {"status": "error", "detail": detail}}


STATE = """
__result.buttons = {save: __get('save').disabled, del: __get('del').disabled,
                    plot: __get('plot').disabled};
__result.armed = !__get('confirm').classList.contains('hide');
__result.ask = __get('confirmtext').textContent;
__result.status = __get('status').textContent;
__result.kind = __get('status').className;
__result.rows = __get('rows').children.map(function(tr){ return tr.textContent; });
__result.sub = __get('sub').textContent;
__result.log = __get('log').textContent;
__result.logWhy = __get('logwhy').textContent;
__result.logHidden = __get('log').classList.contains('hide');
__result.formHidden = __get('form').classList.contains('hide');
__result.editing = __get('editing').textContent;
__result.title = __get('title').value;
__result.calls = __posted.filter(function(m){ return m && m.method === 'tools/call'; })
                         .map(function(m){ return m.params; });
__result.messages = __posted.filter(function(m){ return m && m.method === 'ui/message'; })
                            .length;
"""


@needs_engine
def test_delete_is_disabled_until_a_row_is_selected(page):
    """It acts on the selected row and there is no other way to name one. Enabled with
    nothing selected it is a button whose only outcome is an error."""
    res = run(page, _deliver() + """
__result.before = __get('del').disabled;
""" + _select(0) + "__result.after = __get('del').disabled;")
    _assert_clean(res)
    assert res["before"] is True
    assert res["after"] is False


@needs_engine
def test_the_first_delete_click_posts_nothing_and_only_asks(page):
    """The whole point of the strip. A Delete that deleted on the first click would be
    an irreversible write behind one accidental click, and the host has no dialog to
    put in front of it."""
    res = run(page, _deliver() + _select(0) + DEL + STATE + """
__result.focused = __log.filter(function(l){ return l.indexOf('focus:') === 0; });
""")
    _assert_clean(res)
    assert res["calls"] == [], "the first click must write nothing"
    assert res["armed"] is True, "the question has to be on screen"
    assert len(res["rows"]) == 2, "the table is untouched by a question"
    assert res["focused"][-1] == "focus:cancel", (
        "a Return on whatever focus the click left behind must not be the second half "
        "of a delete")
    assert res["buttons"]["del"] is False, (
        "arming is not a write, so nothing is gated on it")


@needs_engine
def test_the_question_names_the_report_and_says_what_delete_does_not_cost(page):
    """Checked against `_delete_report_sync`: it deletes one row of
    `time_series_reports` and nothing else, so the observations stay in the cache and
    every other report holding them is untouched. The fear a user brings to this button
    is the opposite one, so the copy has to answer it."""
    res = run(page, _deliver() + _select(0) + DEL + STATE)
    _assert_clean(res)
    assert res["ask"] == (
        "Delete “US housing prices”? Its 2 series stay in the cache and on any other "
        "report that holds them; the report’s title, dates, tags and note are lost. "
        "This cannot be undone.")


@needs_engine
def test_the_question_agrees_with_itself_on_a_report_holding_one_series(page):
    """"Its 1 series stay" reads as a typo in a sentence whose whole job is to be
    believed."""
    res = run(page, _deliver({"status": "ok", "count": 2, "reports": [SOLO, MACRO]})
              + _select(0) + DEL + STATE)
    _assert_clean(res)
    assert res["ask"] == (
        "Delete “US housing prices”? Its 1 series stays in the cache and on any other "
        "report that holds it; the report’s title, dates, tags and note are lost. "
        "This cannot be undone.")


@needs_engine
@pytest.mark.parametrize("answer,name", [
    (CANCEL, "Cancel"),
    (ESCAPE, "Escape"),
    ("__get('filter').value = 'GDP'; __get('filter').__fire('input');", "the filter"),
])
def test_an_armed_delete_is_disarmed_rather_than_left_waiting(page, answer, name):
    """No timeout reverts the strip, so every way out of it has to be deliberate.
    Escape is bound by the page because the host binds it only while FULLSCREEN, and
    the filter counts because it is how the user goes looking for a different report --
    leaving the strip up under a table that no longer shows the row it names."""
    res = run(page, _deliver() + _select(0) + DEL + answer + STATE)
    _assert_clean(res)
    assert res["armed"] is False, f"{name} left the question on screen"
    assert res["ask"] == "", (
        "the DOM must not keep a question about a report that is no longer armed")
    assert res["calls"] == []


@needs_engine
def test_a_confirming_click_after_a_disarm_deletes_nothing(page):
    """The strip is hidden, but a stub DOM clicks a hidden button and so can a stray
    Return in a real one. `armed` is the gate, not visibility."""
    res = run(page, _deliver() + _select(0) + DEL + CANCEL + CONFIRM + STATE)
    _assert_clean(res)
    assert res["calls"] == []
    assert res["rows"] != []
    assert res["status"] == ""


@needs_engine
def test_clicking_a_row_while_armed_answers_the_question_instead_of_moving_it(page):
    """The one route by which a second click could land on a report the first one did
    not name. `choose` disarms BEFORE its same-row early return, so every click in the
    table ends the question -- which means a confirming click can never be about a row
    the user has since changed."""
    res = run(page, _deliver() + _select(0) + DEL + _select(1) + CONFIRM + STATE + """
__result.editing2 = __get('editing').textContent;
""")
    _assert_clean(res)
    assert res["armed"] is False
    assert res["calls"] == [], "the arm was for the other row, so this click is nothing"
    assert len(res["rows"]) == 2, "no report was deleted"
    assert "GDP and Unemployment" in res["editing2"], "the click selected, as clicks do"


@needs_engine
def test_the_second_click_posts_one_delete_report_for_the_id_captured_when_armed(page):
    """The id and the title are read off `armed`, not off `sel`. A proxied
    `tools/call`, not `ui/message`: a destructive action has to be able to report its
    own outcome, and `ui/message` answers `{}` the moment it submits the turn without
    awaiting it."""
    res = run(page, _deliver() + _select(0) + DEL + CONFIRM + STATE)
    _assert_clean(res)
    assert res["calls"] == [{"name": "delete_report",
                             "arguments": {"report_id": HOUSING["report_id"]}}]
    assert res["messages"] == 0, "a delete must not go out as a model turn"
    assert res["armed"] is False, (
        "the strip left up would offer a second delete of the report already going")
    assert "Deleting" in res["status"]


@needs_engine
def test_a_delete_in_flight_disables_save_delete_and_plot_together(page):
    """One flag for all three, because they act on the same row: a Save that lands
    after a delete writes a report that no longer exists, and the plot hand-off names a
    report_id a model resolves a turn later."""
    res = run(page, _deliver() + _select(0) + _type("note", "Case-Shiller.")
              + DEL + CONFIRM + SAVE + DEL + "__get('plot').__fire('click');" + STATE)
    _assert_clean(res)
    assert res["buttons"] == {"save": True, "del": True, "plot": True}
    assert res["calls"] == [{"name": "delete_report",
                             "arguments": {"report_id": HOUSING["report_id"]}}], (
        "a write in flight must be the only one")
    assert res["messages"] == 0, "the plot hand-off is gated on the same flag"
    assert res["armed"] is False


@needs_engine
def test_a_successful_delete_takes_the_row_the_form_and_the_gating_with_it(page):
    """Everything keyed on that report_id goes at once: a row left in the table is a
    row the user can select and plot, and a form left filled is six fields describing a
    report that no longer exists."""
    res = run(page, _deliver() + _select(0) + DEL + CONFIRM
              + _answer(_deleted(HOUSING["report_id"])) + STATE)
    _assert_clean(res)
    assert len(res["rows"]) == 1 and "GDP and Unemployment" in res["rows"][0]
    assert res["sub"] == "1 saved report", (
        "a stale count over a shorter table reads as a row that failed to draw")
    assert res["buttons"] == {"save": True, "del": True, "plot": True}
    assert res["formHidden"] is True
    assert res["title"] == "", "the fields still held a report that is gone"
    assert res["editing"] == ""
    assert res["status"] == ("Deleted “US housing prices”. The chat does not know it is "
                            "gone — say so if the conversation needs it.")
    assert "good" in res["kind"]
    assert res["logHidden"] is False
    assert "Deleted “US housing prices”" in res["log"]
    assert "The chat does not know about these yet" in res["logWhy"], (
        "the changelog has to say why it exists, in terms a user has a model of")


@needs_engine
def test_the_height_the_host_is_finally_told_describes_the_shorter_table(page):
    """The frame keeps whatever height this page last reported, so the table has to be
    redrawn from the shorter list BEFORE the size goes out -- otherwise the card holds
    the height of a row that is gone and the user is left with blank space where it was.
    The stub has no layout, so the body is given a height that counts the rendered rows:
    then the number the host receives says which side of the redraw it was measured on.
    """
    res = run(page, _deliver() + _select(0) + DEL + CONFIRM + """
document.body.getBoundingClientRect = function(){
  return {height: 200 + 40 * __get('rows').children.length, width: 600, top: 0, left: 0};
};
var __id = """ + _last_call() + """.id;
__posted.length = 0;
__fireWindow('message', {jsonrpc:'2.0', id:__id, result:""" + json.dumps(
        _deleted(HOUSING["report_id"])) + """});
__result.heights = __posted
  .filter(function(m){ return m && m.method === 'ui/notifications/size-changed'; })
  .map(function(m){ return m.params.height; });
__result.rows = __get('rows').children.length;
""")
    _assert_clean(res)
    assert res["rows"] == 1
    assert res["heights"], "nothing told the host the card got shorter"
    assert res["heights"][-1] == 240, (
        "the last height the host got was measured over two rows, one of which is gone")


@needs_engine
def test_deleting_the_last_report_leaves_the_table_saying_so(page):
    res = run(page, _deliver({"status": "ok", "count": 1, "reports": [HOUSING]})
              + _select(0) + DEL + CONFIRM + _answer(_deleted(HOUSING["report_id"]))
              + STATE + """
__result.empty = __get('empty').textContent;
__result.emptyHidden = __get('empty').classList.contains('hide');
""")
    _assert_clean(res)
    assert res["rows"] == []
    assert res["sub"] == "0 saved reports"
    assert res["emptyHidden"] is False
    assert res["empty"] == "No saved reports. Create one first."


@needs_engine
def test_a_delete_under_a_filter_removes_the_report_it_named_and_no_other(page):
    """`all` is unfiltered and the table is not, so an index taken from the rendered
    rows points at a different report whenever a filter is on. Spliced BY ID."""
    res = run(page, _deliver()
              + "__get('filter').value = 'GDP'; __get('filter').__fire('input');"
              + _select(0) + DEL + CONFIRM + _answer(_deleted(MACRO["report_id"]))
              + "__get('filter').value = ''; __get('filter').__fire('input');" + STATE)
    _assert_clean(res)
    assert res["calls"] == [{"name": "delete_report",
                             "arguments": {"report_id": MACRO["report_id"]}}]
    assert len(res["rows"]) == 1 and "US housing prices" in res["rows"][0], (
        "the wrong report left the list")
    assert res["sub"] == "1 saved report"


@needs_engine
def test_deleting_a_report_plotted_this_session_says_what_the_chart_above_now_shows(page):
    """The chart is somebody else's transcript row and frames stack, so it cannot be
    taken back. Saying what it now shows is the only thing left."""
    res = run(page, _deliver() + _select(0) + "__get('plot').__fire('click');"
              + _answer({}, "ui/message") + DEL + CONFIRM
              + _answer(_deleted(HOUSING["report_id"])) + STATE)
    _assert_clean(res)
    assert "The chart above is now of a report that no longer exists." in res["status"]
    assert "Deleted “US housing prices”" in res["status"]


@needs_engine
def test_a_delete_of_a_report_never_plotted_does_not_mention_a_chart(page):
    """`plotted` is also what decides this, so the answer has to be about the report
    being deleted and not about any report having been plotted."""
    res = run(page, _deliver() + _select(1) + "__get('plot').__fire('click');"
              + _answer({}, "ui/message") + _select(0) + DEL + CONFIRM
              + _answer(_deleted(HOUSING["report_id"])) + STATE)
    _assert_clean(res)
    assert "chart above" not in res["status"]


@needs_engine
def test_a_report_the_store_no_longer_has_comes_off_the_list_anyway(page):
    """Deleted from another surface, or in a session whose list is older than it looks.
    Left in place it is a row the user can select and confirm for ever, and every
    attempt ends in the same refusal."""
    res = run(page, _deliver() + _select(0) + DEL + CONFIRM
              + _answer(_refused(NO_SUCH)) + STATE)
    _assert_clean(res)
    assert len(res["rows"]) == 1 and "GDP and Unemployment" in res["rows"][0]
    assert res["sub"] == "1 saved report"
    assert res["buttons"] == {"save": True, "del": True, "plot": True}
    assert res["formHidden"] is True
    # Deliberately NOT phrased as the user's delete succeeding: something else removed
    # that report, and the row coming off the list is the consequence, not the outcome
    # they asked for. The kind is not `good` either.
    assert res["status"].startswith("Nothing to delete — “US housing prices” was not in "
                                    "the store")
    assert "good" not in res["kind"], "a store refusal is not a success"
    assert "the store had no such report" in res["log"]


@needs_engine
def test_a_host_that_refuses_the_proxied_delete_keeps_the_row_and_reopens_delete(page):
    """`tools/call` from an App is inference, not observation. A refusal there means
    the call never reached the server, so nothing was written and the row is still
    real -- and the one state that must not look like a successful delete."""
    res = run(page, _deliver() + _select(0) + DEL + CONFIRM
              + _answer_error("Method not found: tools/call") + STATE)
    _assert_clean(res)
    assert len(res["rows"]) == 2, "nothing was written, so nothing may leave the list"
    assert res["sub"] == "2 saved reports"
    assert res["formHidden"] is False, "the selection is intact"
    assert res["buttons"]["del"] is False, "Delete has to be retryable"
    assert res["buttons"]["plot"] is False
    assert res["status"] == ("The host refused tools/call, so nothing was written. "
                            "This App cannot delete on this client.")
    assert "bad" in res["kind"]
    assert res["logHidden"] is True, "nothing changed, so there is nothing to log"


@needs_engine
def test_any_other_refusal_in_the_body_is_shown_verbatim_with_the_row_kept(page):
    """A refusal this page has no branch for is the tool's own sentence. It must not be
    read as the already-gone case: that one removes a row."""
    res = run(page, _deliver() + _select(0) + DEL + CONFIRM
              + _answer(_refused("Reports are read-only for this caller.")) + STATE)
    _assert_clean(res)
    assert res["status"] == "Reports are read-only for this caller."
    assert "bad" in res["kind"]
    assert len(res["rows"]) == 2
    assert res["buttons"]["del"] is False
    assert res["logHidden"] is True


@needs_engine
def test_no_reply_to_a_delete_claims_neither_outcome(page):
    """The request left the page and no answer came back, so whether the report still
    exists is not something the page knows. Re-enabling Delete invites a second delete
    of a report that may be gone; removing the row says it is gone. So every button
    that acts on this list stays refused and the page says why -- the one state it does
    not leave on its own, and re-running the view costs one turn and answers it."""
    res = run(page, _deliver() + _select(0) + DEL + CONFIRM + "__runTimers();" + STATE)
    _assert_clean(res)
    assert "Deleted" not in res["status"], "the page cannot claim the delete landed"
    assert "already gone" not in res["status"]
    assert "cannot say whether it landed" in res["status"]
    assert "Ask for the report manager again" in res["status"]
    assert "bad" in res["kind"]
    assert len(res["rows"]) == 2, "a row removed here is a claim the page cannot support"
    assert res["buttons"] == {"save": True, "del": True, "plot": True}, (
        "the list may no longer describe the store, so nothing may act on it")


@needs_engine
def test_the_unknown_outcome_of_a_delete_survives_the_next_click(page):
    """`#status` is wiped by `say('')` at the top of `choose()`, so before this the one
    explanation the page had was erased by selecting any row -- leaving every button
    refused, nothing on screen saying why, and no way back. Measured. The changelog is
    where the page puts what must outlive a click."""
    res = run(page, _deliver() + _select(0) + DEL + CONFIRM + "__runTimers();" + """
__result.statusBefore = __get('status').textContent;
__result.logBefore = __get('log').textContent;
""" + _select(1) + """
__result.statusAfter = __get('status').textContent;
__result.logAfter = __get('log').textContent;
__result.logHidden = __get('log').classList.contains('hide');
""")
    _assert_clean(res)
    assert "cannot say whether it landed" in res["statusBefore"]
    assert "cannot say whether it landed" in res["logBefore"], (
        "the reason must be written somewhere a click cannot reach")
    assert res["statusAfter"] == "", "choose() clears #status -- that is what made this bite"
    assert "cannot say whether it landed" in res["logAfter"], (
        "selecting a row must not erase the only account of an unknown outcome")
    assert res["logHidden"] is False


@needs_engine
def test_a_save_disarms_the_delete_because_the_two_race_on_one_row(page):
    """Both write to the row the form is showing. The strip left up through a save
    would offer a delete of a report whose title had just moved under it."""
    res = run(page, _deliver() + _select(0) + DEL + _type("note", "Case-Shiller.")
              + SAVE + STATE)
    _assert_clean(res)
    assert res["armed"] is False
    assert res["calls"] == [{"name": "update_report",
                             "arguments": {"report_id_or_title": HOUSING["report_id"],
                                           "note": "Case-Shiller."}}]


@needs_engine
def test_a_save_and_a_delete_land_in_the_same_changelog(page):
    """One block, one line per write, kept for the session: #status holds only the LAST
    outcome and is overwritten by the next selection, so a page that said it only there
    left the user with no record of what the chat has not heard about."""
    res = run(page, _deliver() + _select(1) + _type("note", "Watch the spread!")
              + SAVE + _answer(_echo(dict(MACRO, note="Watch the spread!"), ["note"]))
              + _select(0) + DEL + CONFIRM + _answer(_deleted(HOUSING["report_id"]))
              + STATE + """
__result.lines = __get('log').children.map(function(d){ return d.textContent; });
""")
    _assert_clean(res)
    assert res["lines"] == ["Saved “GDP and Unemployment” · note",
                            "Deleted “US housing prices”"]


@needs_engine
def test_the_delete_path_touches_no_element_the_markup_does_not_declare(page):
    """`unseeded` is the typo detector: an id the script reads that the markup never
    declares. A browser invents nothing, so such an element is null there and the
    handler dies on the first click -- and the seven ids the confirmation and the
    changelog added are seven new chances."""
    res = run(page, _deliver() + _select(0) + DEL + CONFIRM
              + _answer(_deleted(HOUSING["report_id"])) + ESCAPE + STATE)
    _assert_clean(res)
    assert res["unseeded"] == [], (
        f"the script touched ids the markup does not declare: {res['unseeded']}")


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


# ---------- a destructive action may not be claimed on an unreadable reply ----------

@needs_engine
def test_a_reply_the_page_cannot_read_is_not_a_successful_delete(page):
    """`callTool` used to end `return sc || {}`, so a reply carrying no structured
    content and no parseable text resolved with {} -- and the delete leg spliced the
    row out and said "Deleted" over a reply that said nothing. Measured in the harness
    with a single content block of '<html>502</html>': the row went, and the page
    reported success for a write that may never have happened.

    Every tool on this server is annotated `-> dict[str, Any]` and so answers with
    structured content; a reply without one did not come from the tool completing.
    """
    res = run(page, _deliver() + _select(0) + DEL + CONFIRM + """
var call = __posted.filter(function(m){ return m && m.method === 'tools/call'; })[0];
__fireWindow('message', {jsonrpc:'2.0', id: call.id,
  result: {content:[{type:'text', text:'<html>502</html>'}]}});
__result.rows = __get('rows').children.length;
__result.status = __get('status').textContent;
__result.kind = __get('status').className;
""")
    _assert_clean(res)
    assert res["rows"] == 2, "the row must survive a reply that proves nothing"
    assert "Deleted" not in res["status"]
    assert "could not read" in res["status"]
    assert "bad" in res["kind"]


@needs_engine
def test_a_fresh_list_disarms_the_strip_and_drops_a_selection_it_no_longer_has(page):
    """`render` replaces `all` wholesale. Without reconciling, an armed strip kept
    naming a report the new list did not contain, and the form stayed open over a row
    that was gone -- so the next confirm would have acted on a stale id."""
    res = run(page, _deliver() + _select(0) + DEL + """
__result.armedBefore = !__get('confirm').classList.contains('hide');
""" + _deliver({"status": "ok", "count": 1, "reports": [MACRO]}) + """
__result.armedAfter = !__get('confirm').classList.contains('hide');
__result.rows = __get('rows').children.length;
__result.formHidden = __get('form').classList.contains('hide');
""")
    _assert_clean(res)
    assert res["armedBefore"] is True
    assert res["armedAfter"] is False, "a redraw must not leave a strip armed"
    assert res["rows"] == 1
    assert res["formHidden"] is True, "the form was editing a row the list no longer has"


# ---------- the frame must be able to SHRINK ----------

@needs_engine
def test_the_reported_height_grows_with_the_form_and_falls_when_a_row_is_deleted(page):
    """The one bug this family of pages has shipped twice: a frame that grows and never
    shrinks, leaving a screenful of blank space under a card that got shorter. Both
    earlier instances came from measuring `documentElement.scrollHeight`, which is
    floored by the viewport -- which is the height the page itself last asked for -- so
    the measurement could only ever rise.

    The harness's body height is a PROXY (a nominal height per visible element, honouring
    `hide` and the markup's nesting), not layout. It cannot say the card is the right
    size. It can say the number moved in the right direction, which is what was wrong.
    """
    res = run(page, _deliver() + """
function h(){
  var a = __posted.filter(function(m){ return m.method === 'ui/notifications/size-changed'; });
  return a.length ? a[a.length - 1].params.height : null;
}
__result.listed = h();
""" + _select(0) + """
__result.formOpen = h();
""" + DEL + """
__result.armed = h();
""" + CONFIRM + """
var call = __posted.filter(function(m){ return m && m.method === 'tools/call'; })[0];
__fireWindow('message', {jsonrpc:'2.0', id: call.id,
  result: {structuredContent: {status:'ok'}}});
__result.afterDelete = h();
__result.rows = __get('rows').children.length;
""")
    _assert_clean(res)
    assert res["formOpen"] > res["listed"], "opening the form makes the card taller"
    assert res["armed"] > res["formOpen"], "the confirm strip is in flow, so it adds height"
    assert res["afterDelete"] < res["armed"], (
        "the card must report a SMALLER height once the strip, the form and a row are "
        "gone -- a frame that only grows is the blank-space bug")
    assert res["rows"] == 1
