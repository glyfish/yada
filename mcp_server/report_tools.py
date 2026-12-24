"""
Report tools: create, list, search, delete, and add/remove series.

`plot_report` already existed and lives in server.py beside the other App-bound
tools. What was missing was everything that gets a report to exist in the first
place. Until now `plot_report` could only draw rows written by yada's own chat
app, because `create_time_series_report` lived inside `TimeSeriesReportAgent` and
nothing on this surface could reach it -- the plotting notebook had to call that
agent's function directly to have anything to plot at all.

Every tool here is deterministic. The writing and the id-resolution are the same
functions the REST routes and the chat agent call
(`apps.agentic.agents.data.reports`), so a report created through Goose and a
report created through the browser are the same row, resolved the same way.

Owner scoping follows `plot_report`: the caller comes from the bearer token on
this message, never from an argument. A model that could name an owner could
write into somebody else's account.
"""
from __future__ import annotations

from time import perf_counter
from typing import Any

from mcp.types import TextContent

from apps.agentic.agents.data.reports import (
    add_report_series, create_report, edit_report, remove_report_series,
    resolve_report, set_report_metadata,
)
from apps.agentic.core.agents.series_metadata import user_metadata_of
from apps.agentic.db.report_cache import ReportCache
from apps.core.identity import current_user_id

from lib.logger import get_logger

logger = get_logger("YADA")


def _log(tool: str, arguments: dict, started: float, outcome: str) -> None:
    shown = " ".join(f"{k}={v!r}" for k, v in arguments.items() if v is not None)
    logger.info(f"{tool} <- {shown} | {outcome} in {perf_counter() - started:.2f}s")


def _row(record: dict) -> dict[str, Any]:
    """The listing projection: enough to choose a report, never its observations."""
    series = record.get("time_series_info") or []
    # The authored block, echoed so a caller can confirm what was STORED. Without it a
    # model that passed tags has no way to check they landed, and the values are
    # normalized on write, so what it sent is not necessarily what is there.
    user = user_metadata_of(record.get("metadata"))
    return {
        "report_id": str(record["report_id"]),
        "report_title": record.get("report_title") or "",
        "report_description": record.get("report_description") or "",
        "series_count": len(series),
        "series": [s.get("native_id") or s.get("cache_id", "") for s in series],
        # Each member's OWN range, beside the report's. The report stores these already
        # -- `time_series_info` has carried them since 0001 -- and `_row` threw them
        # away, which left the edit form able to clip a chart with nothing on screen
        # saying so: narrow From to 2010 and HOUST loses 51 years, NAIL loses nothing,
        # and the page could not tell you which. `series` stays a list of ids so the
        # table and the filter are unchanged; this is additive.
        "series_detail": [{
            "native_id": s.get("native_id") or s.get("cache_id", ""),
            "source": s.get("source") or "",
            "observation_start": str(s.get("observation_start") or ""),
            "observation_end": str(s.get("observation_end") or ""),
        } for s in series],
        "time_range_from": str(record.get("time_range_from") or ""),
        "time_range_to": (str(record["time_range_to"])
                          if record.get("time_range_to") else None),
        "tags": list(user.get("tags") or []),
        "note": " ".join(user.get("note") or []),
    }


def register(server, picker_uri: str | None = None,
             picker_meta: dict | None = None) -> None:
    """Register the report tools, plus the picker opener when a page is bound.

    Every one returns `dict[str, Any]`, and the parameter matters: a bare `dict`
    annotation generates NO output schema, and without one the server sends the reply
    as text only and `structured_content` arrives as None. These tools return data a
    caller indexes into -- report_id, reports[] -- so that is the difference between
    `result.structured_content["reports"]` and a TypeError on None. `fetch_fred_series`
    was already written this way, which is why only the report tools were affected.
    """

    def create_report_tool(report_title: str, cache_ids: list[str],
                           report_description: str = "", date_from: str = "",
                           date_to: str | None = None,
                           tags: list[str] | None = None,
                           note: str = "") -> dict[str, Any]:
        started = perf_counter()
        args = {"report_title": report_title, "cache_ids": cache_ids, "tags": tags}
        try:
            created = create_report(
                report_title=report_title,
                report_description=report_description,
                cache_ids=cache_ids,
                time_range_from=date_from,
                time_range_to=date_to,
                tags=tags,
                note=note,
            )
        except ValueError as exc:
            # A bad cache_id is the common case and the model can fix it, so say which
            # one failed rather than returning a protocol error it cannot read.
            _log("create_report", args, started, "refused")
            return {"status": "error", "detail": str(exc)}
        _log("create_report", args, started, created["report_id"])
        return {"status": "ok", **_row(created)}

    def _list(tool: str) -> dict[str, Any]:
        """The listing both the chat tool and the picker's opener return.

        One body on purpose. The two tools differ ONLY in the App binding on the tool
        definition, which the client reads off its cached `tools/list` entry and cannot
        decide per result -- so a view cannot be opened by a flag on `list_reports`,
        and a second tool is the only shape that works. Two bodies would be two
        projections of the same rows to keep in step, and the picker page indexes into
        this one.
        """
        started = perf_counter()
        records = ReportCache._list_reports_sync(owner=current_user_id())
        _log(tool, {}, started, f"{len(records)} reports")
        return {"status": "ok", "count": len(records),
                "reports": [_row(r) for r in records]}

    def list_reports() -> dict[str, Any]:
        return _list("list_reports")

    def open_manage_report_view() -> dict[str, Any]:
        return _list("open_manage_report_view")

    def search_reports(query: str) -> dict[str, Any]:
        started = perf_counter()
        owner = current_user_id()
        resolution = resolve_report(query, owner=owner)
        if resolution.resolved:
            assert resolution.record is not None
            _log("search_reports", {"query": query}, started, "1 report")
            return {"status": "ok", "count": 1,
                    "reports": [_row(resolution.record)]}
        # Zero and many are the same answer shape on purpose. A caller that got one
        # row back can act; a caller that got three has to choose, and a caller that
        # got none has to widen -- all three read the same field to find out which.
        rows = []
        for match in resolution.candidates:
            record = ReportCache._get_by_report_id_sync(match["report_id"], owner=owner)
            if record is not None:
                rows.append(_row(record))
        _log("search_reports", {"query": query}, started, f"{len(rows)} reports")
        return {"status": "ok", "count": len(rows), "reports": rows}

    def add_series_to_report(report_id_or_title: str, cache_ids: list[str],
                             extend_date_range: bool = True) -> dict[str, Any]:
        started = perf_counter()
        args = {"report": report_id_or_title, "cache_ids": cache_ids}
        try:
            change = add_report_series(report_id_or_title, cache_ids,
                                       extend_range=extend_date_range)
        except ValueError as exc:
            # Ambiguous title, unknown report, or a bad cache_id. All three are things
            # the model can act on, so they come back as text, not a protocol error.
            _log("add_series_to_report", args, started, "refused")
            return {"status": "error", "detail": str(exc)}
        _log("add_series_to_report", args, started,
             f"added {len(change.changed)}, already present {len(change.skipped)}")
        return {"status": "ok", "added": change.changed,
                "already_present": change.skipped,
                "date_range_extended": change.range_extended,
                **_row(change.record)}

    def remove_series_from_report(report_id_or_title: str,
                                  series: list[str]) -> dict[str, Any]:
        started = perf_counter()
        args = {"report": report_id_or_title, "series": series}
        try:
            change = remove_report_series(report_id_or_title, series)
        except ValueError as exc:
            _log("remove_series_from_report", args, started, "refused")
            return {"status": "error", "detail": str(exc)}
        _log("remove_series_from_report", args, started,
             f"removed {len(change.changed)}, not present {len(change.skipped)}")
        return {"status": "ok", "removed": change.changed,
                "not_in_report": change.skipped,
                **_row(change.record)}

    def set_report_metadata_tool(report_id_or_title: str,
                                 tags: list[str] | None = None,
                                 note: str = "") -> dict[str, Any]:
        started = perf_counter()
        args = {"report": report_id_or_title, "tags": tags}
        try:
            updated = set_report_metadata(report_id_or_title, tags=tags, note=note,
                                          owner=current_user_id())
        except ValueError as exc:
            # Ambiguous title or unknown report; both are things the model can act on.
            _log("set_report_metadata", args, started, "refused")
            return {"status": "error", "detail": str(exc)}
        _log("set_report_metadata", args, started, "updated")
        return {"status": "ok", **_row(updated)}

    def update_report(report_id_or_title: str, report_title: str | None = None,
                      report_description: str | None = None,
                      date_from: str | None = None, date_to: str | None = None,
                      tags: list[str] | None = None,
                      note: str | None = None) -> dict[str, Any]:
        started = perf_counter()
        # Every editable field, where create_report logs a shorter line: `_log` drops
        # the None ones, so what prints is exactly what the caller asked to change --
        # and for this tool that set IS the call. None means "leave it alone"; an
        # empty value means "clear it", and the two have to be told apart in the log
        # as well as in the store.
        args = {"report": report_id_or_title, "report_title": report_title,
                "report_description": report_description, "date_from": date_from,
                "date_to": date_to, "tags": tags, "note": note}
        try:
            updated = edit_report(
                report_id_or_title,
                report_title=report_title,
                report_description=report_description,
                date_from=date_from,
                date_to=date_to,
                tags=tags,
                note=note,
                owner=current_user_id(),
            )
        except ValueError as exc:
            # A blank title, a blank start date, a malformed date, an ambiguous title
            # or an unknown report. All five are things the model can fix from the
            # text, so they come back in the body rather than as a protocol error.
            _log("update_report", args, started, "refused")
            return {"status": "error", "detail": str(exc)}
        changed, clipped = updated["changed"], updated["clipped"]
        outcome = ", ".join(changed) or "nothing changed"
        if clipped:
            # Logged because it is the one consequence the caller did not ask for:
            # the write succeeded and the next plot of this report draws less data.
            outcome += " | now outside the range: " + ", ".join(clipped)
        _log("update_report", args, started, outcome)
        return {"status": "ok", "changed": changed, "clipped": clipped,
                **_row(updated)}

    def delete_report(report_id: str) -> dict[str, Any]:
        started = perf_counter()
        # Owner-scoped, so this cannot reach another caller's report: an id that is
        # not theirs is simply not found, which is the same answer the store gives
        # for an id that does not exist. Takes an id and not a title on purpose --
        # a substring that matched two reports would make deletion a guess.
        gone = ReportCache._delete_report_sync(report_id, owner=current_user_id())
        _log("delete_report", {"report_id": report_id}, started,
             "deleted" if gone else "not found")
        if not gone:
            return {"status": "error",
                    "detail": f"No report {report_id} to delete. Find it with "
                              f"search_reports and pass its report_id."}
        return {"status": "ok", "report_id": report_id}

    server.add_tool(
        delete_report, name="delete_report",
        description=(
            "Delete one of the caller's saved reports, permanently.\n"
            "- report_id: the id, not a title — search_reports first if the user "
            "named it. A title can match several reports, and deleting the wrong "
            "one cannot be undone.\n"
            "The series themselves are untouched; only the report that grouped them "
            "is removed. Confirm with the user before calling this."),
    )

    server.add_tool(
        add_series_to_report, name="add_series_to_report",
        description=(
            "Add cached series to a report the caller already has, and return the "
            "report as it now stands.\n"
            "- report_id_or_title: the id, or a fragment of the title. A fragment "
            "matching several reports returns the candidates and changes nothing.\n"
            "- cache_ids: ids from fetch_fred_series or fetch_etf_series. Every id is "
            "checked before anything is written, so a bad one leaves the report "
            "untouched rather than half-updated. A series already in the report is "
            "reported back under already_present and added once, never twice.\n"
            "- extend_date_range: default true. A report's date range CLIPS every "
            "series when it is plotted, so adding a series that starts earlier than "
            "the range would otherwise draw it with its early years missing, on a "
            "chart that looks correct. True widens the range to cover what was added; "
            "it never narrows it. Pass false only to keep a deliberately narrow "
            "window, and expect the new series to be clipped to it.\n"
            "Use this when the user wants another series on an existing report. To "
            "start a new one, use create_report, or open_create_report_view when the "
            "user should pick the series."),
    )

    server.add_tool(
        remove_series_from_report, name="remove_series_from_report",
        description=(
            "Remove series from one of the caller's reports, and return the report as "
            "it now stands. The series themselves stay in the cache and on any other "
            "report holding them; only this report's membership changes.\n"
            "- report_id_or_title: the id, or a fragment of the title.\n"
            "- series: which series to drop, each named by its cache_id OR by its "
            "source id as list_reports shows it ('UNRATE'), case-insensitively. A name "
            "that is not on the report is reported under not_in_report rather than "
            "failing the call, unless none of them match, which changes nothing and "
            "says what the report does hold.\n"
            "Removing the last series is refused: a report with none cannot be "
            "plotted. Delete the whole report with delete_report instead.\n"
            "The date range is left as it is, so the remaining series keep the window "
            "they were plotted with."),
    )

    server.add_tool(
        create_report_tool, name="create_report",
        description=(
            "Create a saved time series report from series already in yada's cache, "
            "and return its report_id. A report is a named set of series plus a date "
            "range; plot_report draws it later without re-stating which series it "
            "holds.\n"
            "- report_title: what to call it.\n"
            "- cache_ids: ids from fetch_fred_series or fetch_etf_series. Every id is "
            "checked before anything is written, and an unknown one refuses the "
            "whole call rather than saving a report that cannot be plotted.\n"
            "- report_description: optional note about what it is for.\n"
            "- date_from / date_to: optional ISO dates. Leave date_to empty to keep "
            "the report tracking the latest data.\n"
            "- tags: short labels the USER asked for, e.g. [\"energy\", \"inflation\"]. "
            "Use the words they used; do not invent a taxonomy and do not tag a "
            "report they said nothing about. Tags are lowercased and deduped on "
            "write, and they are what a later search filters on, so a tag nobody "
            "asked for makes the report findable under a name the user never said.\n"
            "- note: a remark the user dictated about the report. Not a summary you "
            "wrote, and not the description — report_description says what the report "
            "is, note records what they said about it.\n"
            "Use this when the user wants to keep a set of series together, or asks "
            "to make or save a report whose series the request already fixes. For a "
            "one-off chart use plot_series instead — it needs no report.\n"
            "Fixed means the request names the series, or gives a rule needing no "
            "judgement ('the 5 most popular housing series'). The path is search, then "
            "fetch, then this: search_fred then fetch_fred_series for economic series, "
            "search_etf then fetch_etf_series for funds and tickers. A report may hold "
            "both — the cache_ids are the same kind of thing whichever tool minted "
            "them. When it asks for a "
            "report on a topic and leaves the picking to the user ('a report on "
            "housing prices'), call open_create_report_view instead — choosing a few "
            "here puts series on their report they never chose, and that view saves "
            "the report itself."),
    )

    server.add_tool(
        list_reports, name="list_reports",
        description=(
            "List the caller's saved reports, with the series each one holds. Returns "
            "metadata only — titles, ids, series counts and date ranges — never "
            "observations. Call this when the user asks what reports they have, or "
            "before plot_report when no report has been named."),
    )

    server.add_tool(
        search_reports, name="search_reports",
        description=(
            "Find saved reports by id or by a fragment of their title, e.g. "
            "'unemployment'. Titles are not unique, so this can return several; when "
            "it does, ask which one rather than guessing, and pass the chosen "
            "report_id to plot_report.\n"
            "- query: a report_id or any part of a title.\n"
            "Returns the same fields as list_reports. A report may hold series from "
            "any source — FRED economic series, ETF and fund price histories, or a "
            "mix — so do not assume the contents from the title. An empty result is a "
            "normal answer, not an error."),
    )

    server.add_tool(
        set_report_metadata_tool, name="set_report_metadata",
        description=(
            "Set the tags or the note on one of the caller's saved reports, leaving its "
            "series, title and dates untouched.\n"
            "- report_id_or_title: the id, or a fragment of the title. A fragment "
            "matching several reports returns the candidates and changes nothing.\n"
            "- tags: the labels to store, replacing any tags already there. Pass the "
            "full set the report should end up with, not just the new ones.\n"
            "- note: replaces the stored note.\n"
            "Each is merged on its own, so setting tags keeps an existing note and a "
            "call naming neither changes nothing. This cannot clear a value, only "
            "overwrite it. update_report diverges there: it REPLACES these two "
            "fields, so [] or an empty note clears them — that is the call for "
            "removing a tag, and the only one that can.\n"
            "Use this when the user wants to label, tag, annotate or re-tag a report "
            "that already exists. To set them while making a report, pass tags and note "
            "to create_report instead."),
    )

    server.add_tool(
        update_report, name="update_report",
        description=(
            "Change the title, description, date range, tags or note on one of the "
            "caller's saved reports, leaving its series alone, and return the report "
            "as it now stands. Pass only the fields that change; an omitted field "
            "keeps what is stored.\n"
            "- report_id_or_title: the id, or a fragment of the title. A fragment "
            "matching several reports returns the candidates and changes nothing.\n"
            "- report_title: the new title. An empty one is refused — report_title is "
            "required, and a nameless report cannot be found again.\n"
            "- report_description: the new description.\n"
            "- date_from / date_to: ISO dates, YYYY-MM-DD. An empty date_to means "
            "the report tracks the latest data again; an empty date_from is refused, "
            "a report has to start somewhere. NARROWING the range clips every series "
            "when the report is plotted, so the chart loses its early or late years "
            "and still looks entirely correct, and a series wholly outside the new "
            "window carries no data at all. Any such series comes back under clipped "
            "— say so, because the chart will not.\n"
            "- tags: the full set the report should end up with, not just the new "
            "ones. Lowercased and deduped on write.\n"
            "- note: replaces the stored note.\n"
            "An EMPTY value CLEARS the field: [] drops every tag, \"\" empties the "
            "note, the description or date_to. That is the asymmetry with "
            "set_report_metadata, which merges tags and note per key and can only "
            "overwrite them — reaching for it to remove a tag leaves the tag there. "
            "Use set_report_metadata for 'also tag it energy'; use this to rename, "
            "re-date, re-describe, or REMOVE something.\n"
            "The reply's changed lists the fields that actually moved, compared "
            "against what was stored — so a call that set a field to the value it "
            "already held comes back with changed empty."),
    )

    names = ["create_report", "list_reports", "search_reports", "delete_report",
             "add_series_to_report", "remove_series_from_report",
             "set_report_metadata", "update_report"]

    # Only when a page is bound. Registered unconditionally it would advertise an App
    # the client cannot resolve, and that fails silently at render time: the rows land
    # in a collapsed accordion and nothing says the page was missing.
    if picker_uri and picker_meta is not None:
        server.add_tool(
            open_manage_report_view, name="open_manage_report_view",
            meta=picker_meta,
            description=(
                "Open the manage-report VIEW: the caller's saved reports as a table they "
                "pick a row from and act on. Three actions, all in the page: Plot "
                "sends this conversation a user turn naming that report_id; Save "
                "rewrites its title, description, dates, tags and note; Delete removes "
                "it behind a confirm step. Only Plot comes back through you — the "
                "page's own writes never reach this transcript, so what changed is "
                "whatever it says on screen.\n"
                "Call this — not list_reports — on either shape: the request names a "
                "VIEW, table, picker or manager over reports that ALREADY EXIST ('open "
                "the report manager'); or it asks for a saved report to be acted on and "
                "leaves WHICH ONE undecided ('plot one of my reports') — choose for them "
                "and you chart a report they never picked. Titles are not unique and "
                "matching is a SUBSTRING, so 'GDP' finds both 'GDP Overview' and 'GDP "
                "Deflator' — the table settles by eye what text spends a turn listing.\n"
                "A report they already named ('plot my housing report') is plot_report: "
                "UUID first, then a case-insensitive title substring, refused when "
                "ambiguous rather than guessed; the view only makes them re-pick it. A "
                "question asked in words ('what reports do I have?') is list_reports or "
                "search_reports — metadata only, answered in the reply; a view answers "
                "nothing until a click. BUILDING a new report is "
                "open_create_report_view; this one searches nothing.\n"
                "- No arguments: it returns every report the caller has, owner-scoped "
                "from the bearer token, and the page filters them IN THE BROWSER by "
                "title, description, tag, note or series id — no tool filters reports "
                "by content.\n"
                "STOP and say the view is open. Do NOT call plot_report, update_report "
                "or delete_report after opening it: nobody has chosen yet, so you act on "
                "a row they never selected, and the page does those three itself — a "
                "second call duplicates or undoes what the user just did. Nor "
                "set_report_metadata: the page writes tags and note through "
                "update_report, which REPLACES them, so a merge puts back what they just "
                "removed. Their pick arrives as its own user turn carrying the "
                "report_id, so plot it then."),
        )
        names.append("open_manage_report_view")

    logger.info("Report tools registered: " + ", ".join(names))
