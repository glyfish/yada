from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field, PrivateAttr

from apps.agentic.core.agents.caching_data_tool import CachingDataTool
from lib.logger import get_logger

logger = get_logger("YADA")

#: Days of history per request to meida.
#:
#: The same 1 MiB ceiling `caching_fred_tool` pages around, reached on a different axis.
#: meida relays one JSON-RPC reply as a single SSE event, and the cap on one event is
#: `max_event_size: int | None = 1024 * 1024` in `sse_within_origin`
#: (`mcp/shared/_httpx_utils.py:163`), which `mcp/client/sse.py:70` calls without
#: passing one. On mcp 2.x that limit is enforced by `httpx2` and surfaces as
#: `httpx2.SSEError`; `httpx2`'s own `DEFAULT_MAX_EVENT_SIZE_BYTES` is the same 1 MiB but
#: applies only when `max_event_size` is None, which is not this path.
#:
#: FRED's fix was `limit`/`offset`, which Tiingo's upstream tool does not publish; it
#: takes `start_date`/`end_date`, so the axis here is the date range. Measured: one
#: serialized `ETFPriceRow` is 264 bytes across its 13 fields, so 1 MiB holds ~3,970
#: rows -- about 15.8 years of daily data. Five years is ~1,260 trading rows, ~332 KB,
#: roughly a 3x margin. The margin is for tickers whose values are wider than a share
#: price and for a bar shorter than daily, if one ever reaches this path.
_WINDOW_DAYS = 365 * 5

#: Backstop so a coverage range that never terminates cannot spin here forever. 40
#: windows is 200 years, an order of magnitude past any equity price history.
_MAX_WINDOWS = 40

#: Used when the info tool cannot say when the ticker starts -- it is down, it raised, or
#: it returned a reply with no `start_date`, which meida's own contract allows and which
#: is the likeliest of the three.
#:
#: Measured against Tiingo's published `supported_tickers.csv` (109,430 rows): the
#: earliest coverage of ANY asset type is 1960-01-29 -- mutual funds 1960-01-29, stocks
#: 1962-01-02, ETFs 1978-01-03 -- so nothing is reachable before this date and no data is
#: given up by starting here. The previous 1900 floor cost 24 guaranteed-empty round
#: trips on this path, against 14 from 1960; the comment then claimed "a few".
#:
#: It is still a fallback, not a target. An empty window is deliberately not read as the
#: end of the series, so every one of those windows is paid for.
_FLOOR_START = date(1960, 1, 1)


def _as_date(value: Any) -> date | None:
    """An ISO date or ISO timestamp to `date`; None when it cannot be read."""
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


class _Input(BaseModel):
    ticker: str = Field(..., description="Ticker symbol, e.g. SPY or VFIAX")


class CachingTiingoTool(CachingDataTool):
    """Caching wrapper for the MCP etf_price_series tool.

    Normalizes Tiingo's EOD payload into the same observation shape the FRED path
    produces -- ``{"observations": [{"date": "YYYY-MM-DD", "value": <adj close>, ...}]}``
    -- so the cache and all downstream plotting code treat Tiingo and FRED series
    identically.

    Windows the fetch. The previous version asked for ``start_date=1900-01-01`` with no
    end date and no loop, which overflows the 1 MiB SSE event for anything past ~15.8
    years of daily data. Measured on this path: a monthly full history (172 KB) and five
    years of daily (522 KB) both arrived; ten years of daily did not. Unlike the FRED
    case nothing was silently truncated -- the failure is an `SSEError` -- so ETF series
    worked for short or low-frequency ranges and failed for exactly the range anyone
    wants.

    `_Input` deliberately takes no date arguments. The cache is keyed on the ticker
    alone, so a caller-supplied range would be stored as though it were the whole
    series, and the next reader could not tell the difference.
    """

    source: str = "etf"
    name: str = "etf_price_series"
    description: str = (
        "Fetch the end-of-day price history for an ETF, mutual fund, or stock ticker "
        "from Tiingo. Returns a SeriesRef JSON object identifying where the data is "
        "cached. Provide the ticker symbol, e.g. SPY."
    )

    _wrapped: BaseTool = PrivateAttr()
    _info_tool: BaseTool | None = PrivateAttr(default=None)
    #: `get_meta` replies, keyed by ticker. Both `_fetch_raw` (for the coverage bounds)
    #: and `_fetch_metadata` (for the title) need one, and the base class calls them
    #: separately, so without this every cache miss asks twice. Bounded by the distinct
    #: tickers fetched in a process; each entry is a few hundred bytes.
    _meta_cache: dict[str, dict] = PrivateAttr(default_factory=dict)

    def __init__(self, wrapped: BaseTool, info_tool: BaseTool | None = None, **kwargs: Any):
        super().__init__(args_schema=_Input, **kwargs)
        self._wrapped = wrapped
        self._info_tool = info_tool

    def _native_id(self, **kwargs: Any) -> str:
        return kwargs["ticker"].upper()

    async def _meta(self, ticker: str) -> dict:
        """`get_meta` for one ticker, memoized per ticker.

        Best-effort: a failure must not fail the price fetch, which can still run against
        the floor-to-today fallback.

        A failure is **not** memoized. langgraph's `ToolNode` runs one message's tool
        calls concurrently on this shared instance, and the base class calls `_fetch_raw`
        before `_fetch_metadata`, so caching a failure let one request's transient
        timeout reach the *other* request's second lookup -- which then dropped the
        frequency that is part of the cache's unique key. It also pinned the ticker to
        the floor-start path for the life of the process.

        The computed value is returned rather than re-read from the dict only because it
        is clearer; a review flagged the re-read as a clobber race and it is not one,
        since no `await` separates the write from the return.
        """
        if self._info_tool is None:
            return {}
        cached = self._meta_cache.get(ticker)
        if cached is not None:
            return cached
        try:
            info = self._parse_mcp_json(
                await self._info_tool.ainvoke({"ticker": ticker}))
        except Exception as exc:
            logger.warning(f"{self.name}: get_meta({ticker}) failed: {exc}")
            return {}
        self._meta_cache[ticker] = info
        return info

    async def _coverage(self, ticker: str) -> tuple[date, date]:
        """The ticker's first and last trading day, as the info tool reports them.

        Asked rather than assumed, because the ETF catalogue holds 1,716 delisted funds.
        Windowing forward to today would spend requests on years that cannot contain
        data, and walking backward from today would stop at the first empty window --
        which for a fund delisted years ago is the very first one.
        """
        info = await self._meta(ticker)
        start = _as_date(info.get("start_date")) or _FLOOR_START
        end = _as_date(info.get("end_date")) or date.today()

        # Two degenerate shapes, both repaired by discarding BOTH bounds rather than
        # trusting either. Keeping the reported `start` and extending the end looks like
        # the smaller repair and is not: if the pair is simply swapped then `start` is
        # really the coverage end, so the loop asks for one window at the end of the
        # history and caches a one-row series as though it were the whole thing -- keyed
        # on the ticker alone, so nothing downstream can tell. Measured on a 7,973-day
        # coverage: 1 row kept, 7,972 lost.
        #
        # Swapping the pair instead is no better, because it fails the mirror case: a
        # placeholder end_date with a real start (at least as likely a vendor defect as
        # two distinctly named fields being transposed) then loses the RECENT end, which
        # is the direction this module and `caching_fred_tool` both single out as the
        # dangerous one. Falling back to the floor costs extra windows and recovers the
        # whole series under either cause, so it is the only repair that does not bet on
        # a guess about which field is wrong.
        if end < start or start > date.today():
            reason = ("end_date before start_date" if end < start
                      else "a start_date in the future")
            logger.warning(
                f"{self.name}: {ticker} reports {reason} "
                f"(start={info.get('start_date')!r}, end={info.get('end_date')!r}); "
                f"both bounds discarded, walking {_FLOOR_START} to today instead.")
            start, end = _FLOOR_START, date.today()
        return start, end

    async def _fetch_raw(self, **kwargs: Any) -> dict:
        """Fetch the whole price history in `_WINDOW_DAYS`-sized date windows."""
        ticker = self._native_id(**kwargs)
        start, end = await self._coverage(ticker)

        prices: list[dict] = []
        seen: set[str] = set()
        duplicates = 0
        cursor = start
        windows = 0
        #: Sum of meida's per-window `count`, which is what Tiingo SENT -- not what
        #: survived mapping. Its own field description says `count != len(prices)` means
        #: rows were dropped in translation, and this tool previously read no
        #: completeness signal of any kind.
        sent = 0

        while cursor <= end and windows < _MAX_WINDOWS:
            stop = min(cursor + timedelta(days=_WINDOW_DAYS), end)
            payload = self._parse_mcp_json(await self._wrapped.ainvoke({
                "ticker": ticker,
                "start_date": cursor.isoformat(),
                "end_date": stop.isoformat(),
            }))
            windows += 1
            window_rows = payload.get("prices") or []
            claimed = payload.get("count")
            if isinstance(claimed, int):
                sent += claimed
                if claimed != len(window_rows):
                    logger.warning(
                        f"{self.name}: {ticker} window {cursor}..{stop} reports "
                        f"count={claimed} but carries {len(window_rows)} rows; "
                        f"{claimed - len(window_rows)} were dropped in translation.")
            for row in window_rows:
                day = str(row.get("date") or "")[:10]
                if not day:
                    continue
                if day in seen:
                    duplicates += 1
                    continue
                seen.add(day)
                prices.append(row)
            # An empty window is NOT the end of the series -- the opposite of the FRED
            # tool's "a short page is the last page". Here a gap means a trading halt, a
            # pre-listing window from the floor fallback, or simply a quiet stretch. Only
            # the coverage end and the backstop stop this loop.
            cursor = stop + timedelta(days=1)

        if windows >= _MAX_WINDOWS and cursor <= end:
            logger.warning(
                f"{self.name}: stopped windowing {ticker} at {_MAX_WINDOWS} windows "
                f"with {len(prices)} rows, having reached {cursor} of {end}. The cached "
                f"series is incomplete.")
        if duplicates:
            # Windows are disjoint by construction, so a duplicate means the vendor
            # treats a bound differently than assumed. Never silent.
            logger.warning(
                f"{self.name}: {ticker} returned {duplicates} duplicate dates across "
                f"windows; kept the first row for each date.")
        if not prices:
            # Raise rather than cache. The base class does not validate what it is
            # given, so returning an empty list here stores a series with NULL bounds
            # and a count of 0 -- and because the TTL is one day, every call for the
            # next 24h is a cache HIT on that empty row, surfacing as a blank chart
            # instead of an error. A request for a series the provider has no data for
            # should fail saying so.
            raise ValueError(
                f"No price data for '{ticker}'. The provider returned no rows across "
                f"{windows} request(s) spanning {start} to {end}. Check the symbol -- it "
                f"must be the exact exchange listing symbol, e.g. 'SPY' -- or it may not "
                f"be covered by the configured data provider.")
        if windows > 1:
            logger.debug(f"{self.name}: {ticker} fetched in {windows} windows, "
                         f"{len(prices)} rows")

        # `_obs_range` reads the first and last element as the series bounds, so the
        # order is load-bearing. Windows are requested ascending and Tiingo returns rows
        # ascending within one, but sorting here means a vendor that stops doing either
        # cannot silently invert the cached observation_start/observation_end.
        prices.sort(key=lambda row: str(row.get("date") or "")[:10])

        observations = [
            {
                "date": p["date"][:10],          # ISO timestamp → YYYY-MM-DD for the plotter
                "value": str(p["adj_close"]),    # adjusted close is the series value
                "open": p["open"],
                "high": p["high"],
                "low": p["low"],
                "close": p["close"],
                "volume": p["volume"],
                "adj_open": p["adj_open"],
                "adj_high": p["adj_high"],
                "adj_low": p["adj_low"],
                "adj_close": p["adj_close"],
                "adj_volume": p["adj_volume"],
                "div_cash": p["div_cash"],
                "split_factor": p["split_factor"],
            }
            for p in prices
        ]
        return {"observations": observations}

    def _obs_range(self, data: dict) -> tuple[str, str, int]:
        observations = data.get("observations", [])
        obs_start = observations[0]["date"] if observations else ""
        obs_end = observations[-1]["date"] if observations else ""
        return obs_start, obs_end, len(observations)

    async def _fetch_metadata(self, native_id: str) -> dict:
        """Title from the vendor; frequency and units are constants of this source.

        The constants are returned even when the info lookup failed, and that is the
        whole point of this shape. `frequency` is part of the cache's unique key
        (`uq_tsc_source_native_frequency`), and `_put_sync` substitutes `"unknown"` for a
        missing one -- so returning `{}` here files the series under
        `(etf, SPY, 'unknown')` instead of `(etf, SPY, 'daily')`. That row is a
        permanent second entry, and because the duplicate can only be written while the
        `'daily'` row is expired, the index scan keeps handing back the expired one,
        `get_by_native_id` keeps answering None, and the ticker stops caching entirely
        until a successful info call lands back on the right key.

        Dropping `units` is its own defect: `_select_plot_type` keys off the number of
        distinct units, so one series with `''` beside another with `'USD'` reads as two
        units and draws a two-axis plot where one shared axis was right.

        Only `title` is genuinely the vendor's to supply, so only `title` goes missing.
        """
        info = await self._meta(native_id)
        return {
            "title": info.get("name") or None,
            "frequency": "daily",
            "units": "USD",
        }
