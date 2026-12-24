"""`open_create_report_view` — the report-builder view, loaded from ids the model chose.

**The page knows nothing about sources, and that is the design.** It renders rows the
server built, and submits what was ticked. It does not search, does not branch on row
type, and names no source-specific tool. Everything that differs between FRED series and
ETF listings is resolved here, before the rows ever reach it.

Why the model passes ids rather than a query
--------------------------------------------
The view used to take `search_fred`'s five arguments and run that search itself, which
made it FRED-only in its *schema*, not merely its prose: its filters were FRED's
vocabulary and its rows were `FredSeries`. Generalising it by teaching the page two
shapes would have meant the page branching on source forever.

Instead the model searches — with `search_fred`, `search_etf`, or both — and hands over
only its conclusions: `["fred:GDP", "etf:SPY"]`. The server re-reads the authoritative
row for each from its own catalogues. Three things follow:

* **The model does the vocabulary translation, which is the part it is good at and a page
  cannot do at all.** A user asking about "inflation" needs `consumer price index`; a
  user asking for "the S&P" needs `SPY`. That translation was the standing objection to
  a page-driven search.
* **A mixed candidate list becomes possible.** "A report on housing prices" can offer
  `CSUSHPINSA` beside `VNQ` and `XLRE` in one table. The old view structurally could not:
  it rendered whatever one FRED search returned.
* **Only ids pass through the model, and a wrong one is visible.** Rows would be a
  hundred records of tokens twice over and silently mangleable; an id is short, every
  field is re-read from the catalogue, and an id that resolves to nothing comes back in
  `missing` rather than quietly vanishing from the table.

What it deliberately costs
--------------------------
In-page re-search is gone. Refining the candidate set is a model turn now, where the old
page could re-query without one. That was FRED-only re-search, so refining *across*
sources was never possible anyway — but a FRED-only refinement did get cheaper, and this
is the trade.

The model must also search before opening the view: two tool calls where there was one.
The view has exactly one job, which is why it takes no query.

Hydration
---------
One statement over both catalogues, measured at 38 ms for seven ids. `fred_series` is
keyed on `series_id` and `security` on `symbol`, both primary keys, so this stays flat as
the list grows.

`source:id` rather than a list of objects: **(m)** no id in either catalogue contains a
colon — 0 of 854,318 FRED ids and 0 of 32,270 symbols — so the split is unambiguous, and
a flat list of strings is markedly easier for a model to emit correctly than a list of
two-key objects.
"""

from __future__ import annotations

import asyncio
from time import perf_counter
from typing import Any

import sqlalchemy as sa
from pydantic import BaseModel, Field
from sqlalchemy.engine import Engine

from apps.agentic.agents.data.series_fetch import SERIES_SOURCE_SPECS
from apps.agentic.core.mcp_tool_registry import MCPToolRegistry
from apps.core.environment import db_url
from mcp_server.series_tools import _ensure_registry

from lib.logger import get_logger

logger = get_logger("YADA")

_engine: Engine | None = None

#: How many ids one call will hydrate. The page is a picker, not a corpus: a hundred
#: rows is already more than anyone reads, and the model had to name every one of them.
MAX_SERIES = 200

#: Which argument each source's fetch tool takes, read from the spec rather than
#: retyped -- `series_fetch.py` already records it because `fetch_series_into_cache`
#: needs the same thing. The page sends `{[row.fetch_arg]: row.native_id}`, so it never
#: has to know that FRED says `series_id` and ETF says `ticker`.
_FETCH_ARG = {source: spec[3] for source, spec in SERIES_SOURCE_SPECS.items()}
_FETCH_TOOL = {"fred": "fetch_fred_series", "etf": "fetch_etf_series"}


class PickerRow(BaseModel):
    """One candidate, in the shape `time_series_cache` already uses.

    Common columns plus a source-keyed `extra`, which is the same arrangement the cache
    and a report's `time_series_info` entries use. Adopting it rather than inventing a
    shape means a row here, a cached row and a stored report entry all read alike.
    """

    source: str = Field(description="'fred' or 'etf'")
    native_id: str = Field(description="The id in its own catalogue: a FRED series id, "
                                       "or an exchange listing symbol")
    title: str | None = Field(description="Null for 8 ETF rows, which are kept: a fund "
                                          "with no name still has a ticker")
    frequency: str | None = Field(
        description="FRED's normalised class, or 'daily' for ETFs -- which is a property "
                    "of the provider's end-of-day feed, not of the fund")
    units: str | None = Field(description="FRED's units, or the listing currency")
    observation_start: str | None = Field(
        description="May be BLANK FOR ETFs and that is expected, not a short series: "
                    "FRED publishes coverage in its catalogue, while a fund's range is "
                    "only known once its prices have been fetched at least once. Where "
                    "an ETF shows a range, it came from that earlier fetch")
    observation_end: str | None = Field(description="Blank for unfetched ETFs, as above")
    range_from_cache: bool = Field(
        default=False,
        description="True when the range came from a previous fetch rather than from a "
                    "catalogue. The end may be a few days stale; the start is exact")
    fetch_tool: str = Field(description="The tool that fetches this row's observations")
    fetch_arg: str = Field(description="The argument name that tool takes for the id")
    extra: dict[str, Any] = Field(
        default_factory=dict,
        description="What does not generalise: popularity and seasonal adjustment for "
                    "FRED, family and exchange for ETFs. Rendered as optional columns")


class PickerRows(BaseModel):
    status: str = Field(default="ok", description="'ok', or 'error' with a detail")
    series: list[PickerRow] = Field(default_factory=list)
    missing: list[str] = Field(
        default_factory=list,
        description="Requested ids that resolved to nothing, verbatim. An id the model "
                    "invented appears HERE rather than vanishing from the table, so a "
                    "short list is always explained")
    total: int = Field(default=0, description="Rows loaded into the view")
    detail: str | None = Field(default=None)


def _conn():
    global _engine
    if _engine is None:
        _engine = sa.create_engine(db_url(), pool_pre_ping=True)
    return _engine.connect()


#: One statement, both catalogues. The LEFT JOINs are what make a miss reportable: an
#: unmatched id still produces a row, with `found` false.
_HYDRATE = sa.text("""
WITH ask(ord, source, id) AS (
    SELECT * FROM unnest(CAST(:ords AS int[]), CAST(:sources AS text[]),
                         CAST(:ids AS text[]))
)
SELECT a.ord, a.source, a.id,
       coalesce(f.series_title, s.name)              AS title,
       coalesce(f.frequency_class, 'daily')          AS frequency,
       coalesce(f.units, s.currency)                 AS units,
       -- The catalogue first, then the cache. FRED publishes its own coverage and is
       -- authoritative; the ETF catalogue has no date column at all, so an ETF range
       -- can only come from a previous fetch. Expiry is deliberately ignored: a start
       -- date never moves, an end a few days stale is still the right order of
       -- magnitude, and this is a hint for choosing rather than a value anyone plots.
       coalesce(f.observation_start, c.observation_start)::text AS observation_start,
       coalesce(f.observation_end,   c.observation_end)::text   AS observation_end,
       (f.observation_start IS NULL AND c.observation_start IS NOT NULL) AS range_from_cache,
       f.popularity, f.seasonal_adjustment,
       s.family, s.exchange, s.category_group, s.category,
       (f.series_id IS NOT NULL OR s.symbol IS NOT NULL) AS found
  FROM ask a
  LEFT JOIN fred_series f ON a.source = 'fred' AND f.series_id = a.id
  LEFT JOIN security    s ON a.source = 'etf'  AND s.asset_class = 'etf'
                         AND s.symbol = a.id
  LEFT JOIN time_series_cache c ON c.source = a.source AND c.native_id = a.id
 ORDER BY a.ord
""")


def _parse(entry: str) -> tuple[str, str] | None:
    """`"fred:GDP"` -> `("fred", "GDP")`, or None when it is not that shape."""
    text = str(entry or "").strip()
    source, _, native = text.partition(":")
    source = source.strip().lower()
    native = native.strip()
    if not native or source not in SERIES_SOURCE_SPECS:
        return None
    return source, native


def hydrate(entries: list[str]) -> PickerRows:
    """Read the authoritative row for each `source:id`, preserving the given order.

    Order is preserved because the model chose it: a candidate list is ranked by whatever
    the model was asked for, and re-sorting it here would discard that for no reason the
    user could see.
    """
    asked = [str(e).strip() for e in (entries or []) if str(e).strip()]
    if not asked:
        return PickerRows(status="error", detail=(
            "No series given. Search first with search_fred or search_etf, then pass the "
            "ids you want the user to choose from, as 'fred:GDP' or 'etf:SPY'."))
    if len(asked) > MAX_SERIES:
        return PickerRows(status="error", detail=(
            f"{len(asked)} ids given; the view holds {MAX_SERIES}. Narrow the search "
            f"rather than paging: the user picks from what is shown."))

    parsed, malformed = [], []
    for entry in asked:
        got = _parse(entry)
        (parsed if got else malformed).append(got or entry)

    rows: list[PickerRow] = []
    missing = list(malformed)
    if parsed:
        with _conn() as conn:
            found = conn.execute(_HYDRATE, {
                "ords": list(range(len(parsed))),
                "sources": [s for s, _ in parsed],
                "ids": [i for _, i in parsed],
            }).mappings().all()
        for r in found:
            if not r["found"]:
                missing.append(f"{r['source']}:{r['id']}")
                continue
            extra = {k: r[k] for k in
                     ("popularity", "seasonal_adjustment", "family", "exchange",
                      "category_group", "category") if r[k] is not None}
            rows.append(PickerRow(
                source=r["source"], native_id=r["id"], title=r["title"],
                frequency=r["frequency"], units=r["units"],
                observation_start=r["observation_start"],
                observation_end=r["observation_end"],
                range_from_cache=bool(r["range_from_cache"]),
                fetch_tool=_FETCH_TOOL[r["source"]], fetch_arg=_FETCH_ARG[r["source"]],
                extra=extra))

    detail = None
    if missing:
        detail = (f"{len(missing)} id(s) matched nothing and are not in the table: "
                  f"{', '.join(missing[:8])}"
                  + (f" and {len(missing) - 8} more" if len(missing) > 8 else "")
                  + ". Check the spelling against search_fred or search_etf.")
    return PickerRows(status="ok" if rows else "error", series=rows,
                      missing=missing, total=len(rows),
                      detail=detail or (None if rows else "No id resolved to a series."))


#: How long the whole range-filling pass may take. The view opening is the point; a
#: blank column is a far smaller cost than a page that hangs on a slow provider.
_RANGE_TIMEOUT = 5.0


async def fill_missing_ranges(rows: list[PickerRow]) -> int:
    """Ask the provider for the coverage of any ETF row the cache could not date.

    The catalogue has no date column, so a fund nobody has fetched shows a blank range
    -- and a blank range is exactly what makes a picker hard to use: HOUST runs from
    1959, XHB from 2006 and NAIL from 2015, and choosing between them without knowing
    that is guesswork.

    **(m)** `etf_series_info` costs 0.15s for nine tickers in parallel, so this is worth
    doing on every open. Entirely best-effort: a provider that is down, slow or missing
    the tool leaves the column blank and the view still opens. Nothing here is written
    to the cache, which holds observations rather than hearsay about them.
    """
    blank = [r for r in rows
             if r.source == "etf" and not r.observation_start and not r.observation_end]
    if not blank or not await _ensure_registry("etf"):
        return 0
    info = MCPToolRegistry.get("etf_series_info")
    if info is None:
        return 0

    async def one(row: PickerRow):
        reply = await info.arun({"ticker": row.native_id})
        if isinstance(reply, str):
            import json
            reply = json.loads(reply)
        if isinstance(reply, list) and reply:           # content blocks
            import json
            reply = json.loads(getattr(reply[0], "text", None) or reply[0]["text"])
        return row, (reply or {}).get("start_date"), (reply or {}).get("end_date")

    filled = 0
    try:
        done = await asyncio.wait_for(
            asyncio.gather(*(one(r) for r in blank), return_exceptions=True),
            timeout=_RANGE_TIMEOUT)
    except (TimeoutError, asyncio.TimeoutError):
        logger.warning(f"picker: range lookup timed out for {len(blank)} ticker(s)")
        return 0
    for got in done:
        if isinstance(got, BaseException):
            continue
        row, start, end = got
        if start or end:
            row.observation_start, row.observation_end = start, end
            row.range_from_cache = False
            filled += 1
    return filled


def register(server, picker_uri: str | None = None,
             picker_meta: dict | None = None) -> None:
    """Register `open_create_report_view`, when a page is bound to it."""

    if not picker_uri or picker_meta is None:
        return

    async def open_create_report_view(series: list[str]) -> PickerRows:
        started = perf_counter()
        result = hydrate(series)
        filled = await fill_missing_ranges(result.series) if result.series else 0
        logger.info(
            f"open_create_report_view <- {len(series or [])} id(s) | "
            f"{result.total} loaded, {len(result.missing)} missing, "
            f"{filled} range(s) looked up in {perf_counter() - started:.2f}s")
        return result

    server.add_tool(
        open_create_report_view, name="open_create_report_view",
        meta=picker_meta,
        description=(
            "Open the report-builder VIEW, loaded with series YOU have already found, so "
            "the user picks which ones the report holds and the view saves it.\n"
            "- series: ids as 'source:id' — 'fred:GDP', 'etf:SPY'. Up to 200, in the "
            "order you want them shown. **Search first**: search_fred for economic "
            "series, search_etf for funds and tickers, or both — one view can hold a "
            "mix, so 'a report on housing prices' can offer CSUSHPINSA beside VNQ and "
            "XLRE.\n"
            "Call this when the request asks for a report but leaves WHICH series "
            "undecided ('build me a report on housing prices'), or names a create / "
            "build / new report view or picker. Choosing for them puts series on their "
            "report they never picked.\n"
            "When the request fixes the set itself — named series, or a rule needing no "
            "judgement ('the 5 most popular housing series') — use fetch_fred_series or "
            "fetch_etf_series then create_report instead; the view would only make them "
            "re-pick it, and it returns no report_id.\n"
            "An id that matches nothing comes back in `missing` rather than being "
            "dropped, so check that field before describing what the user is seeing.\n"
            "STOP and say the view is open. Do NOT call fetch_* or create_report after "
            "it: the view does both on Create, and that save is invisible to this "
            "conversation, so never report a report_id you were not given."),
    )

    logger.info("Picker tools registered: open_create_report_view")
