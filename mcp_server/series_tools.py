"""
The two tools that make a chart real: fetch a series into the cache, plot from the cache.

Why these exist
---------------
Asked to plot US GDP, the chain produced a correct-looking chart of **invented numbers**.
The leaf agent said so in a message the plumbing then discarded -- *"I don't have a live
data connection to pull the exact GDP figures"* -- and supplied 22 values from memory,
2.4% out on average and 6.8% at worst. It was not a bug: `search_fred` can tell a client
that `GDP` exists, nothing on the MCP surface could hand back its observations, and
`plot` charts whatever it is given. Fabrication was the only route available.

`server.py`'s own rule says why that matters:

    Tools take ids and return rendered artifacts. The model never holds series values,
    so it cannot paraphrase or interpolate them.

The rule was never violated. There was simply no tool obeying it, so these two are it:
`fetch_fred_series` returns a cache id and no observations, `plot_series` renders from
the cache and never from the request. Between them the model holds ids and pictures,
never numbers.

They ship together on purpose. A `plot_series` without a fetch is unreachable -- no
other tool on this server mints a cache id -- and a fetch without a plot just moves the
observations somewhere the client cannot use.

The registry, and a silent failure it was already causing
---------------------------------------------------------
`fetch_series_into_cache` needs `MCPToolRegistry` holding meida's tools, and this server
never initialised it: `_initialize()` in server.py is sync and runs at import, while
`MCPToolRegistry.initialize` is async. So the registry was empty here, and
`render_report_plot`'s per-series refresh -- which calls the same function and swallows
failures -- has been a no-op over MCP since it was written. Every `plot_report` plotted
the persisted snapshot. The lazy initialise below fixes that too, as a side effect of
being the first caller that needs the registry to work.
"""

from __future__ import annotations

import asyncio
from time import perf_counter
from typing import Any

from mcp.types import Annotations, ImageContent, TextContent

from apps.agentic.agents.data.series_fetch import (
    SERIES_SOURCE_SPECS, fetch_series_into_cache,
)
from apps.agentic.agents.plots.time_series_report_plot_agent import render_series_plot
from apps.agentic.core.constants import MCP_URL
from apps.agentic.core.mcp_tool_registry import MCPToolRegistry
from apps.agentic.db.series_cache import cache_entries_for

from lib.logger import get_logger

logger = get_logger("YADA")

#: Appended to every chart reply. The tool description carries the same rule, but a
#: description is read before the call and this is read while the answer is written,
#: which is where the failure happens: a model naming UNRATE's 10.8 / 10.0 / 14.8 peaks
#: is not reading the axes -- the gridlines are 2 apart -- it is recalling the series
#: and using the chart as the pretext. Unconditional, unlike the NOT REFRESHED line,
#: because the risk is on every chart and is worst where the recall happens to be right.
_NO_VALUES_NOTE = (
    "The key table gives each series' first, last, low and high with the month each "
    "occurred, taken from the data that was plotted. **Cite those; state no other "
    "figure** — not read off the axes, not recalled from memory. No observations are "
    "in this reply, so any number not in the table above is an estimate however "
    "confident it sounds.")

#: Guards the one-time registry connect. Several tool calls can arrive concurrently and
#: `initialize` is not idempotent-safe against itself.
_registry_lock = asyncio.Lock()

#: Per-source id vocabulary, for the one place a caller learns what shape an id has.
#: A wrong id is the commonest failure on this surface and the two sources disagree
#: about what an id even looks like: `search_fred` reports FRED's short codes, while an
#: ETF id is the exchange listing symbol. The ETF text names the shape rather than a
#: search tool because this server does not publish one for ETFs yet -- pointing at a
#: tool that does not exist is worse than not pointing.
_ID_HINT = {
    "fred": ("If that is not an exact FRED series id, find it with search_fred — the id "
             "is the short code like 'GDP' or 'UNRATE', not the series title."),
    "etf": ("If that is not an exact exchange ticker, check the symbol — it is the short "
            "listing symbol like 'SPY' or 'QQQ', not the fund's name."),
}


async def _ensure_registry(source: str) -> bool:
    """Connect to meida's MCP server once, lazily; report whether THIS source is usable.

    Per source rather than one global flag. meida publishes the FRED and ETF tools
    independently, and a single flag keyed on `fred_series_observations` was wrong in
    both directions: a meida without FRED would have disabled ETF fetch too, and a
    meida without ETF reported ready, so a ticker failed somewhere inside the fetch
    instead of at the gate with a message naming the cause.

    Lazy because this cannot happen at import: `MCPServer` is constructed at module
    scope in server.py and `_initialize()` there is sync, while this is async. Doing it
    on first use also means merely listing tools never dials out.
    """
    spec = SERIES_SOURCE_SPECS.get(source)
    if spec is None:
        logger.warning(f"series_tools: no fetch spec for source {source!r}")
        return False
    obs_tool = spec[0]
    # Keyed on THIS TOOL's presence, never on whether a connect has happened. A connect
    # that succeeds without publishing the tool still marks the registry initialised --
    # `initialize` only *warns* about a missing `required` name -- so gating on that
    # flag latches the "unavailable" verdict: meida could be fixed and restarted and
    # this server would go on refusing the source until restarted itself. Keyed on the
    # tool, a later connect picks it up. That is the self-healing the module-global flag
    # this replaced already had; the per-source change must not cost it.
    #
    # Present already: no lock and no dial-out, and every fetch passes through here.
    if MCPToolRegistry.has(obs_tool):
        return True
    async with _registry_lock:
        if MCPToolRegistry.has(obs_tool):
            return True
        await MCPToolRegistry.initialize(
            servers={"fred": {"transport": "sse", "url": MCP_URL}},
            required=["fred_series_observations"],
        )
    ready = MCPToolRegistry.has(obs_tool)
    if not ready:
        logger.warning(f"series_tools: '{obs_tool}' unavailable from {MCP_URL}")
    return ready


async def _fetch(source: str, raw_id: str, *, id_label: str) -> dict[str, Any]:
    """One body behind every `fetch_<source>_series` tool.

    Already source-generic apart from three things, which are now arguments: the source
    key, the argument name to quote in a validation error, and the id-shape hint. The
    rest -- the readiness gate, the cache call, the projection and the "observations are
    not in this reply" contract -- is identical per source, and duplicating it is how
    two tools drift into disagreeing about what a failure looks like.
    """
    tool = f"fetch_{source}_series"
    started = perf_counter()
    native_id = (raw_id or "").strip()
    if not native_id:
        return {"status": "error", "detail": f"{id_label} is required."}

    if not await _ensure_registry(source):
        _log(tool, {id_label: native_id}, started, "no registry")
        return {"status": "unavailable",
                "detail": f"Cannot reach the data server at {MCP_URL}, or it does not "
                          f"publish the {source} fetch tool. The series was not "
                          f"fetched; nothing was cached."}
    try:
        entry = await fetch_series_into_cache(source, native_id)
    except Exception as exc:
        # An id the provider does not know does NOT come back as an empty result: the
        # error body fails to parse as JSON and surfaces here as
        # "Expecting value: line 1 column 1", which tells whoever typed the id nothing
        # at all. Lead with the likely cause and the id shape, keep the underlying
        # reason after it so a genuine transport fault is still diagnosable, and keep
        # the original in the log either way.
        logger.warning(f"{tool}({native_id!r}) failed: {exc}")
        _log(tool, {id_label: native_id}, started, "error")
        return {"status": "error",
                "detail": f"Could not fetch '{native_id}'. {_ID_HINT[source]} "
                          f"The underlying failure was: {exc}"}
    if entry is None:
        _log(tool, {id_label: native_id}, started, "no entry")
        return {"status": "error",
                "detail": f"No series was returned for '{native_id}'. "
                          f"{_ID_HINT[source]}"}

    _log(tool, {id_label: native_id}, started, "ok")
    return {
        "status": "ok",
        "cache_id": str(entry["cache_id"]),
        "source": str(entry.get("source") or source),
        "native_id": str(entry.get("native_id") or native_id),
        "title": str(entry.get("title") or ""),
        "frequency": str(entry.get("frequency") or ""),
        "units": str((entry.get("metadata") or {}).get("units") or ""),
        "observation_start": str(entry.get("observation_start") or ""),
        "observation_end": str(entry.get("observation_end") or ""),
        "observation_count": int((entry.get("metadata") or {}).get("observation_count") or 0),
        "detail": "Pass cache_id to plot_series. The observations are in the cache, "
                  "not in this reply, and should not be reproduced from memory.",
    }


def _log(tool: str, arguments: dict, started: float, outcome: str) -> None:
    shown = " ".join(f"{k}={v!r}" for k, v in arguments.items() if v is not None)
    logger.info(f"{tool} <- {shown} | {outcome} in {perf_counter() - started:.2f}s")


def register(server, plot_uri: str, plot_meta: dict) -> None:
    """Register fetch_fred_series and plot_series.

    `plot_uri`/`plot_meta` are passed in rather than imported because server.py defines
    them and imports this module; taking them as arguments keeps the dependency one-way.
    """

    async def fetch_fred_series(series_id: str) -> dict[str, Any]:
        return await _fetch("fred", series_id, id_label="series_id")

    async def fetch_etf_series(ticker: str) -> dict[str, Any]:
        return await _fetch("etf", ticker, id_label="ticker")

    async def plot_series(series_ids: list[str] | None = None,
                          tickers: list[str] | None = None,
                          cache_ids: list[str] | None = None,
                          title: str = "Time Series",
                          date_from: str | None = None,
                          date_to: str | None = None) -> list[TextContent | ImageContent]:
        started = perf_counter()
        ids = [str(c).strip() for c in (cache_ids or []) if str(c).strip()]

        # Fetching here is what makes the honest path the SHORT one. Plotting a FRED
        # series used to be three calls -- search, fetch, plot -- against `plot`'s one,
        # and a tool that is cheaper to call wins regardless of what the other tools'
        # descriptions say about provenance. "Plot US GDP" is one call now, and the
        # observations still never enter the conversation.
        #
        # Two id lists rather than one list plus a `source` argument: a `source` makes
        # "UNRATE against SPY" unexpressible, and drawing series from different sources
        # on one chart is the whole reason they share a cache. The order below is the
        # order they reach the chart, so series_ids stay leftmost in the legend.
        requested = ([("fred", s) for s in (series_ids or [])]
                     + [("etf", t) for t in (tickers or [])])
        for source, raw in requested:
            sid = str(raw).strip()
            if not sid:
                continue
            if not await _ensure_registry(source):
                return [TextContent(type="text", text=(
                    f"Cannot reach the data server at {MCP_URL}, or it does not publish "
                    f"the {source} fetch tool, so '{sid}' could not be fetched. Nothing "
                    f"was plotted."))]
            try:
                entry = await fetch_series_into_cache(source, sid)
            except Exception as exc:
                # An unknown id comes back as a JSON parse failure from the vendor
                # reply, which says nothing useful to whoever typed the id. Name the
                # likely cause and keep the original for the log.
                logger.warning(f"plot_series: fetch {source}:{sid!r} failed: {exc}")
                return [TextContent(type="text", text=(
                    f"Could not fetch '{sid}'. {_ID_HINT[source]} "
                    f"Nothing was plotted."))]
            if entry is None:
                return [TextContent(type="text", text=(
                    f"No series '{sid}'. {_ID_HINT[source]} Nothing was plotted."))]
            ids.append(str(entry["cache_id"]))

        if not ids:
            return [TextContent(type="text", text=(
                "Give series_ids (FRED ids like 'GDP'), tickers (exchange symbols like "
                "'SPY'), or cache_ids from fetch_fred_series / fetch_etf_series."))]
        try:
            entries = cache_entries_for(ids)
            # refresh=False: the caller has just fetched, and a second round trip per
            # series would double the cost of a preview for data minutes old.
            result = await render_series_plot(entries, title, date_from, date_to,
                                              refresh=False)
        except ValueError as exc:
            _log("plot_series", {"cache_ids": ids}, started, "refused")
            return [TextContent(type="text", text=f"Could not plot: {exc}")]

        # The legend table render_series_plot builds never reaches an MCP client -- only
        # the first <img> survives -- so the id/title/units mapping goes in the text, or
        # the chart arrives with a legend of bare ids and no key.
        from mcp_server.server import (   # late: server imports us
            _as_image, _plot_file, _series_key_text)
        # Built from what was actually drawn, not from `entries`: a series that failed
        # to load is absent from the chart and must be absent from its key too.
        key = _series_key_text(result.get("key") or [])
        summary = (f"{title} — {result['plot_type']} plot of {result['series_count']} "
                   f"series from cache")
        if key:
            summary = f"{summary}\n\n{key}"

        path = _plot_file(result["html"])
        if path is None:
            logger.error("plot_series: rendered but found no PNG")
            _log("plot_series", {"cache_ids": ids}, started, "no png")
            return [TextContent(type="text", text=f"{summary}\n\n(plot file missing)")]
        _log("plot_series", {"cache_ids": ids}, started, result["plot_type"])
        return [TextContent(type="text", text=summary),
                TextContent(type="text", text=_NO_VALUES_NOTE,
                            annotations=Annotations(audience=["assistant"])),
                _as_image(path)]

    server.add_tool(
        fetch_fred_series, name="fetch_fred_series",
        description=(
            "Fetch a FRED series into yada's cache and return a cache_id. Returns the "
            "series' metadata and the id — NOT its observations, which stay in the "
            "cache so they cannot be paraphrased or misremembered on the way to a "
            "chart.\n"
            "- series_id: a FRED series id as search_fred reports it, e.g. 'GDP', "
            "'UNRATE', 'CPIAUCSL'.\n"
            "Idempotent: fetching the same series again returns the same cache_id and "
            "re-reads the source only once its data is stale. Pass the cache_id to "
            "plot_series to draw it. Use this rather than fetching observations "
            "yourself whenever the data is going to be charted."),
    )

    server.add_tool(
        fetch_etf_series, name="fetch_etf_series",
        description=(
            "Fetch the end-of-day price history of an ETF, mutual fund or stock into "
            "yada's cache and return a cache_id. Returns the series' metadata and the "
            "id — NOT its observations, which stay in the cache so they cannot be "
            "paraphrased or misremembered on the way to a chart.\n"
            "- ticker: an exchange listing symbol, e.g. 'SPY', 'QQQ', 'VFIAX'. Not a "
            "fund name: 'S&P 500 ETF' is not a ticker.\n"
            "The cached series value is the split- and dividend-adjusted close, so it "
            "is comparable across splits and distributions; the unadjusted OHLCV is "
            "kept alongside it. Idempotent: fetching the same ticker again returns the "
            "same cache_id and re-reads the provider only once its data is stale. Pass "
            "the cache_id to plot_series, or give plot_series the ticker directly and "
            "skip this call."),
    )

    # Bound to the chart App, exactly as `plot` and `plot_report` are. A bare image
    # block is a *tool result*, which means the CLIENT decides how it appears -- and
    # Goose collapses those behind an "Output" expander, so a chart you asked for
    # arrives folded away. An App means yada decides, and it renders inline. This is
    # what plot_app.py was written for; plot_series simply was not wired to it.
    #
    # Registered with add_tool rather than @apps.tool because the decorator must run
    # before MCPServer is constructed and this runs after. add_tool takes the same
    # `meta`, which is how the Apps extension registers its own tools -- but the
    # decorator also stamps the nested `_meta["ui"]` entry, and that is the only one
    # Goose reads. So the meta here must come from `app_meta`, not `meta_for`.
    server.add_tool(
        plot_series, name="plot_series", meta=plot_meta,
        description=(
            "Chart economic series and traded tickers and return the image. **This is "
            "the tool for charting data** — it fetches what it needs and draws only "
            "from stored values, so the numbers are never ones the model supplied.\n"
            "- series_ids: FRED ids, e.g. ['GDP'] or ['GDP','GDPC1'].\n"
            "- tickers: exchange listing symbols for ETFs, mutual funds and stocks, "
            "e.g. ['SPY'] or ['SPY','QQQ']. Drawn on the adjusted close.\n"
            "- cache_ids: ids already returned by fetch_fred_series or "
            "fetch_etf_series.\n"
            "- title: chart title.\n"
            "- date_from / date_to: optional ISO dates to restrict the window.\n"
            "All three mix freely and anything not already cached is fetched, so 'plot "
            "US GDP' and 'plot SPY' are each one call, and series_ids=['UNRATE'] with "
            "tickers=['SPY'] draws both on one chart. The plot type and axes are chosen "
            "from the series' count and units. Use this rather than `plot` for anything "
            "in FRED or any traded ticker: `plot` charts whatever it is handed, so if "
            "the data has to come from somewhere it comes from the model, and the chart "
            "will look right and be wrong.\n"
            "**Quote figures only from the key table in the reply.** It carries each "
            "series' first, last, low and high with the month each occurred, computed "
            "from the data actually drawn — so a date window that clips a spike clips "
            "it from `high` too, and the table can never disagree with the image. Any "
            "other number is an estimate, whether read off the axes or recalled: asked "
            "for UNRATE a model offered '~10.8%' and 'nearly 15%' for the 1980s and "
            "2020 peaks, which reads as quoted fact. Famous series come out close and "
            "obscure ones come out wrong, in the same voice, and no tool here returns "
            "observations so nothing downstream can tell them apart. For anything the "
            "table does not cover, narrow the date window and plot again — the table "
            "recomputes over the window."),
    )

    logger.info("Series tools registered: fetch_fred_series, fetch_etf_series, plot_series")
