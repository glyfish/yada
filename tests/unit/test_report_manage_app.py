"""The report-manage App: registered, bound, and fed a payload it can read.

Companion to `test_series_picker_app.py`, pinning the same silent failures one surface
over, plus two that are specific to this page.

The first is drift. `list_reports` and `open_manage_report_view` return the same rows and
differ only in the App binding, because the client reads that binding off its cached
`tools/list` entry and cannot decide it per result -- so a flag on `list_reports` could
not open a view and a second tool is the only shape available. Two tools returning one
projection is exactly the arrangement that drifted five plot tools apart before they
were consolidated, so the equality is asserted rather than trusted.

The second is the payload contract. The page draws a column per field name; a field
renamed in `_row` would blank that column with no error anywhere, so the page is checked
to mention every field it reads.

What the page DOES with the payload is covered next door, in
`test_report_manage_behaviour.py`, which runs its script against the stub DOM. What
stays uncovered anywhere is the `ui/message` hand-off itself: only a real client can
say whether the host turns that message into a turn.
"""
import re

import pytest

import mcp_server.server as S
import mcp_server.report_tools as report_tools

from mcp.server.mcpserver import MCPServer

#: Every field the page's `applyFilter`/`members` read out of a row.
ROW_FIELDS = ("report_id", "report_title", "report_description", "series",
              "series_count", "time_range_from", "time_range_to")


@pytest.fixture(scope="module")
def tools():
    import asyncio
    return {t.name: t for t in asyncio.run(S.server.list_tools())}


@pytest.fixture(scope="module")
def resource_uris():
    import asyncio
    return [str(r.uri) for r in asyncio.run(S.server.list_resources())]


# ---------- the page exists and is served ----------

def test_the_manage_page_is_registered(resource_uris):
    assert S.REPORT_MANAGE_URI in resource_uris


def test_all_three_app_pages_are_served(resource_uris):
    assert {S.PLOT_URI, S.SERIES_PICKER_URI,
            S.REPORT_MANAGE_URI} <= set(resource_uris)


def test_every_registered_page_is_stamped_with_its_own_build():
    """A restart that picked up only some of three pages must be visible."""
    builds = set()
    for uri, html, *_ in S._APP_PAGES:
        stamped = S._stamp(html)
        assert "__BUILD__" not in stamped, f"{uri} still carries the placeholder"
        builds.add(stamped)
    assert len(builds) == len(S._APP_PAGES), "two pages stamped identically"


# ---------- the binding Goose actually reads ----------

def test_the_opener_is_bound_to_the_report_manage_page(tools):
    """`get_tool_resource_uri` reads _meta['ui']['resourceUri'] and nothing else."""
    meta = tools["open_manage_report_view"].meta or {}
    assert meta.get("ui") == {
        "resourceUri": S.REPORT_MANAGE_URI, "visibility": ["model", "app"],
    }


def test_the_three_pages_are_not_crossed(tools):
    """Three (uri, meta) pairs threaded through three register() calls."""
    expected = {
        "open_manage_report_view": S.REPORT_MANAGE_URI,
        "open_create_report_view": S.SERIES_PICKER_URI,
        "plot": S.PLOT_URI,
        "plot_report": S.PLOT_URI,
        "plot_series": S.PLOT_URI,
    }
    for name, uri in expected.items():
        meta = tools[name].meta or {}
        assert (meta.get("ui") or {}).get("resourceUri") == uri, name


def test_the_plain_report_tools_advertise_no_page(tools):
    """Only the opener may mount the page. `list_reports` returning the same rows
    with a binding would mount it on every ordinary listing."""
    for name in ("list_reports", "search_reports", "create_report", "delete_report"):
        assert not ((tools[name].meta or {}).get("ui") or {}).get("resourceUri"), name


def test_binding_an_unregistered_page_is_refused():
    with pytest.raises(ValueError, match="not a registered App page"):
        S._bind("ui://yada/report-pickr")


# ---------- the opener exists only when a page is bound ----------

def test_without_a_bound_page_the_opener_is_not_registered():
    """Registered unconditionally it would advertise a page the client cannot resolve,
    which fails silently at render time rather than erroring."""
    import asyncio
    bare = MCPServer("test", version="0")
    report_tools.register(bare)
    names = {t.name for t in asyncio.run(bare.list_tools())}
    assert "open_manage_report_view" not in names
    assert "list_reports" in names


def test_with_a_bound_page_the_opener_is_registered():
    import asyncio
    bound = MCPServer("test", version="0")
    report_tools.register(bound, S.REPORT_MANAGE_URI, S._bind(S.REPORT_MANAGE_URI))
    names = {t.name for t in asyncio.run(bound.list_tools())}
    assert "open_manage_report_view" in names


# ---------- the payload the page reads ----------

def test_the_opener_publishes_an_output_schema(tools):
    """Without one the reply is text-only and the App's structuredContent is None."""
    assert tools["open_manage_report_view"].output_schema is not None


def test_the_opener_steers_the_model_off_plotting_it_itself(tools):
    """The view asks for the plot once the user picks. A model that also calls
    plot_report charts a report nobody chose, and says nothing about having done so."""
    d = tools["open_manage_report_view"].description or ""
    assert "plot_report" in d
    assert "STOP" in d


def test_the_opener_and_list_reports_cannot_drift():
    """Same rows, one body. The only difference is the binding on the definition."""
    import asyncio
    from apps.core import identity
    with identity.scoped(identity.Caller(user_id="00000000-0000-0000-0000-000000000000",
                                         name="nobody")):
        a = asyncio.run(S.server.call_tool("list_reports", {}))
        b = asyncio.run(S.server.call_tool("open_manage_report_view", {}))
    assert a.structured_content == b.structured_content


def test_the_rows_carry_every_column_the_table_draws():
    import asyncio
    from apps.core import identity
    with identity.scoped(identity.Caller(user_id="ee4981fd-0692-4d3b-8da2-3839f5db372e",
                                         name="troy")):
        r = asyncio.run(S.server.call_tool("open_manage_report_view", {}))
    sc = r.structured_content or {}
    assert sc.get("status") == "ok"
    rows = sc.get("reports") or []
    if not rows:
        pytest.skip("no saved reports in this environment")
    for field in ROW_FIELDS:
        assert field in rows[0], field


def test_the_envelope_key_is_the_one_the_page_reads():
    """`rowsFrom` accepts a result only if it carries `reports`; anything else leaves
    the table empty with no error."""
    import asyncio
    from apps.core import identity
    with identity.scoped(identity.Caller(user_id="00000000-0000-0000-0000-000000000000",
                                         name="nobody")):
        r = asyncio.run(S.server.call_tool("open_manage_report_view", {}))
    assert "reports" in (r.structured_content or {})
    assert "reports" in S.REPORT_MANAGE_HTML


@pytest.mark.parametrize("field", ROW_FIELDS)
def test_the_page_mentions_every_field_it_reads(field):
    """A field renamed in `_row` would blank a column silently."""
    assert field in S.REPORT_MANAGE_HTML


# ---------- the hand-off, as far as it can be checked without a client ----------

def test_the_page_hands_off_through_ui_message_not_a_proxied_call():
    """A page cannot mount another page: mounting is decided from _meta.goose.mcpApp,
    which goosed synthesizes, and a proxied tools/call runs no mount logic at all. So
    the chart has to come from the ordinary path, driven by ui/message.

    This asserted `"tools/call" not in HTML` until the edit form landed, and the form
    makes that false: Save is a proxied write. What the absence was guarding is still
    guarded here -- that the page does not grow a second write path, and that the plot
    is not one of them. A proxied `plot_report` would come back as base64 PNG bytes for
    this page to draw itself, which is the second renderer this repo has already paid
    for once.
    """
    html = S.REPORT_MANAGE_HTML
    assert "ui/message" in S.REPORT_MANAGE_HTML
    # Every tool the page sends through the proxy. One, and it is the write.
    assert re.findall(r"callTool\('([^']+)'", html) == ["update_report"]
    # One `rpc('tools/call')` site, inside callTool. A write added anywhere else would
    # also skip callTool's refusal reading -- yada's tools refuse in the body with
    # status:"error", so a bare rpc call reads a refusal as a success.
    assert len(re.findall(r"rpc\('tools/call'", html)) == 1
    # The plot never travels that way, under any name.
    assert not re.findall(r"callTool\('plot", html)


def test_the_pages_save_arguments_are_the_tools_arguments(tools):
    """The page assembles the write itself, so a renamed argument is invisible on both
    sides: `update_report` would ignore the key and answer `changed: []`, and the page
    would report whatever came back. Nothing else compares the two."""
    args = set(re.findall(r"arg:'(\w+)'", S.REPORT_MANAGE_HTML))
    assert len(args) == 6, f"the form's six fields are {sorted(args)}"
    properties = set(tools["update_report"].input_schema["properties"])
    assert args <= properties, f"the page sends what the tool has no name for: " \
                               f"{sorted(args - properties)}"
    assert "report_id_or_title" in properties


def test_the_page_leaves_fullscreen_before_handing_off():
    """The chart mounts as a new transcript row UNDER this page, so staying in the
    overlay would hide the thing the user asked for. The frame itself cannot be torn
    down -- Goose never sends a teardown and never calls teardownResource."""
    assert "'inline'" in S.REPORT_MANAGE_HTML
