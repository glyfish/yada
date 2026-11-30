"""Unit tests for CachingTiingoTool's windowed fetch (no network, no cache).

The bug these guard: the tool asked meida for `start_date=1900-01-01` with no end date
and no loop. meida relays one JSON-RPC reply as a single SSE event, and one event is
capped at 1 MiB by `sse_within_origin`'s default (`mcp/shared/_httpx_utils.py:163`),
which `mcp/client/sse.py:70` does not override. So any reply past ~3,970 price rows --
about 15.8 years of daily data at the measured 264 bytes per row -- failed. Measured on
the real path: monthly full history (172 KB) and five years of daily (522 KB) arrived;
ten years of daily did not.

Tiingo's upstream tool publishes no `limit`/`offset`, only `start_date`/`end_date`, so
the fix windows the date range rather than paging an offset. Two things follow that the
FRED tests do not have to cover, and both are asserted below:

* **An empty window is not the end of the series.** The FRED loop stops on a short page;
  here a gap can be a halt, a quiet stretch, or a pre-listing window from the floor
  fallback. Stopping on one would truncate from the FRONT.
* **The coverage bounds come from `get_meta`.** 1,716 of the ETF catalogue's funds are
  delisted, so walking backward from today would stop at the first empty window, which
  for those funds is the first one tried.

`_fetch_raw` is exercised directly against fake wrapped tools, so these assert the
windowing arithmetic rather than Tiingo's current data.
"""

import json
from datetime import date, timedelta

import pytest

from apps.agentic.agents.data.caching_tiingo_tool import (
    _FLOOR_START, _MAX_WINDOWS, _WINDOW_DAYS, CachingTiingoTool,
)

_ROW_FIELDS = ("open", "high", "low", "close", "volume", "adj_open", "adj_high",
               "adj_low", "adj_close", "adj_volume", "div_cash", "split_factor")


def _row(day: date) -> dict:
    """One price row, with every field the tool's observation mapping reads."""
    return {"date": f"{day.isoformat()}T00:00:00.000Z",
            **{f: 1.0 for f in _ROW_FIELDS}}


class _FakePrices:
    """Stands in for meida's etf_price_series.

    Serves one row per day in `[listed, delisted]` intersected with the requested
    window, in the MCP content-block shape `_parse_mcp_json` expects, and records every
    request so a test can assert how the fetch was windowed.
    """

    def __init__(self, listed: date, delisted: date, *, gap: tuple[date, date] | None = None,
                 echo_bounds: bool = False):
        self.listed = listed
        self.delisted = delisted
        #: An inclusive stretch inside the listing that returns no rows at all.
        self.gap = gap
        #: Return the window bounds as rows regardless of the listing, so a test can
        #: prove a window was actually requested.
        self.echo_bounds = echo_bounds
        self.calls: list[dict] = []

    async def ainvoke(self, args: dict):
        self.calls.append(dict(args))
        lo = date.fromisoformat(args["start_date"])
        hi = date.fromisoformat(args["end_date"])
        rows = []
        day = max(lo, self.listed)
        while day <= min(hi, self.delisted):
            in_gap = self.gap and self.gap[0] <= day <= self.gap[1]
            if not in_gap:
                rows.append(_row(day))
            day += timedelta(days=1)
        if self.echo_bounds and not rows:
            rows = [_row(lo)]
        return [{"type": "text", "text": json.dumps({"ticker": args["ticker"],
                                                     "count": len(rows),
                                                     "prices": rows})}]


class _FakeMeta:
    """Stands in for meida's etf_series_info."""

    def __init__(self, start: date | None, end: date | None, *, name: str = "Test Fund",
                 fail: bool = False):
        self.start = start
        self.end = end
        self.name = name
        self.fail = fail
        self.calls = 0

    async def ainvoke(self, args: dict):
        self.calls += 1
        if self.fail:
            raise RuntimeError("meta unavailable")
        payload = {"ticker": args["ticker"], "name": self.name}
        if self.start:
            payload["start_date"] = self.start.isoformat()
        if self.end:
            payload["end_date"] = self.end.isoformat()
        return [{"type": "text", "text": json.dumps(payload)}]


def _tool(prices, meta=None) -> CachingTiingoTool:
    return CachingTiingoTool(wrapped=prices, info_tool=meta)


# ---------- the whole history, however many windows it takes ----------

@pytest.mark.parametrize("years,expected_windows", [
    (1, 1),
    (5, 1),                   # exactly one window
    (6, 2),
    (10, 2),                  # the range that used to fail outright
    (26, 6),
])
@pytest.mark.asyncio
async def test_fetches_the_whole_history(years, expected_windows):
    listed = date(2026, 1, 1) - timedelta(days=365 * years)
    delisted = date(2026, 1, 1)
    prices = _FakePrices(listed, delisted)
    meta = _FakeMeta(listed, delisted)
    data = await _tool(prices, meta)._fetch_raw(ticker="SPY")

    assert len(prices.calls) == expected_windows
    assert len(data["observations"]) == (delisted - listed).days + 1
    assert data["observations"][0]["date"] == listed.isoformat()
    assert data["observations"][-1]["date"] == delisted.isoformat()


@pytest.mark.asyncio
async def test_windows_are_contiguous_and_do_not_overlap():
    """No gap and no overlap: the windows must walk the range exactly once."""
    listed, delisted = date(2000, 1, 1), date(2026, 1, 1)
    prices = _FakePrices(listed, delisted)
    data = await _tool(prices, _FakeMeta(listed, delisted))._fetch_raw(ticker="SPY")

    bounds = [(date.fromisoformat(c["start_date"]), date.fromisoformat(c["end_date"]))
              for c in prices.calls]
    assert bounds[0][0] == listed
    assert bounds[-1][1] == delisted
    for (_, prev_end), (next_start, _) in zip(bounds, bounds[1:]):
        assert next_start == prev_end + timedelta(days=1)
    # Every day appears exactly once.
    assert len(data["observations"]) == (delisted - listed).days + 1
    assert len({o["date"] for o in data["observations"]}) == len(data["observations"])


@pytest.mark.asyncio
async def test_no_window_is_wider_than_the_window_size():
    """The window width is what keeps each response under the SSE cap."""
    listed, delisted = date(1990, 1, 1), date(2026, 1, 1)
    prices = _FakePrices(listed, delisted)
    await _tool(prices, _FakeMeta(listed, delisted))._fetch_raw(ticker="SPY")

    for call in prices.calls:
        span = date.fromisoformat(call["end_date"]) - date.fromisoformat(call["start_date"])
        assert span.days <= _WINDOW_DAYS


# ---------- an empty window is not the end ----------

@pytest.mark.asyncio
async def test_a_gap_in_the_middle_does_not_end_the_fetch():
    """The FRED loop stops on a short page; this one must not.

    A whole empty window inside the listing has to be stepped over, or everything after
    it is lost -- and because the walk is forward, the loss is from the RECENT end.
    """
    listed, delisted = date(1990, 1, 1), date(2026, 1, 1)
    # At least TWO windows wide, so one window is entirely empty whatever the
    # alignment. A gap merely wider than one window can still straddle two boundaries
    # and leave every window holding something, which makes the test pass without
    # exercising the invariant at all.
    gap = (date(2000, 1, 1), date(2000, 1, 1) + timedelta(days=_WINDOW_DAYS * 2 + 2))
    prices = _FakePrices(listed, delisted, gap=gap)
    data = await _tool(prices, _FakeMeta(listed, delisted))._fetch_raw(ticker="SPY")

    windows = [(date.fromisoformat(c["start_date"]), date.fromisoformat(c["end_date"]))
               for c in prices.calls]
    assert any(gap[0] <= lo and hi <= gap[1] for lo, hi in windows), \
        "no window falls wholly inside the gap, so this asserts nothing"

    days = {o["date"] for o in data["observations"]}
    assert listed.isoformat() in days
    assert delisted.isoformat() in days, "rows after the gap were dropped"
    assert gap[0].isoformat() not in days
    assert len(days) == (delisted - listed).days + 1 - ((gap[1] - gap[0]).days + 1)


@pytest.mark.asyncio
async def test_a_floor_start_with_no_early_data_still_reaches_the_recent_end():
    """With no metadata the walk starts at the floor, so the first windows are empty."""
    listed, delisted = date(2020, 1, 1), date(2026, 1, 1)
    prices = _FakePrices(listed, delisted)
    data = await _tool(prices, _FakeMeta(None, None))._fetch_raw(ticker="SPY")

    assert date.fromisoformat(prices.calls[0]["start_date"]) == _FLOOR_START
    days = {o["date"] for o in data["observations"]}
    assert days, "the floor fallback returned nothing at all"
    assert min(days) == listed.isoformat()
    assert max(days) == delisted.isoformat()


# ---------- the coverage bounds ----------

@pytest.mark.asyncio
async def test_a_delisted_fund_is_not_windowed_up_to_today():
    """1,716 catalogue funds are delisted; requesting past their end wastes calls."""
    listed, delisted = date(2005, 1, 1), date(2010, 6, 30)
    prices = _FakePrices(listed, delisted)
    await _tool(prices, _FakeMeta(listed, delisted))._fetch_raw(ticker="DEAD")

    assert date.fromisoformat(prices.calls[-1]["end_date"]) == delisted
    assert len(prices.calls) == 2


@pytest.mark.asyncio
async def test_metadata_is_fetched_once_per_ticker():
    """`_fetch_raw` needs the bounds and `_fetch_metadata` needs the title."""
    listed, delisted = date(2020, 1, 1), date(2021, 1, 1)
    meta = _FakeMeta(listed, delisted)
    tool = _tool(_FakePrices(listed, delisted), meta)

    await tool._fetch_raw(ticker="SPY")
    info = await tool._fetch_metadata("SPY")

    assert meta.calls == 1
    assert info["title"] == "Test Fund"


@pytest.mark.asyncio
async def test_a_failing_metadata_call_does_not_fail_the_fetch():
    """The price fetch must still run, against the floor-to-today fallback."""
    listed, delisted = date(2024, 1, 1), date(2025, 1, 1)
    prices = _FakePrices(listed, delisted)
    data = await _tool(prices, _FakeMeta(None, None, fail=True))._fetch_raw(ticker="SPY")
    assert len(data["observations"]) == (delisted - listed).days + 1


@pytest.mark.asyncio
async def test_a_failing_metadata_call_still_supplies_frequency_and_units():
    """These are constants of this source, not values the vendor reports.

    Returning `{}` here filed the series under `(tiingo, SPY, 'unknown')` instead of
    `(tiingo, SPY, 'daily')`, because `frequency` is part of
    `uq_tsc_source_native_frequency` and `_put_sync` substitutes `"unknown"` for a
    missing one. That second row is permanent, and since it can only be written while
    the `'daily'` row is expired, the lookup keeps returning the expired one and the
    ticker stops caching entirely. Dropping `units` separately flips
    `_select_plot_type` to a two-axis plot.
    """
    tool = _tool(_FakePrices(date(2024, 1, 1), date(2025, 1, 1)),
                 _FakeMeta(None, None, fail=True))
    info = await tool._fetch_metadata("SPY")

    assert info["frequency"] == "daily", "frequency is part of the cache's unique key"
    assert info["units"] == "USD"
    assert info["title"] is None, "only the title is the vendor's to supply"


@pytest.mark.asyncio
async def test_a_failed_metadata_lookup_is_not_memoized():
    """A transient failure must not pin the ticker to the degraded path for the process."""
    listed, delisted = date(2024, 1, 1), date(2025, 1, 1)
    meta = _FakeMeta(listed, delisted, fail=True)
    tool = _tool(_FakePrices(listed, delisted), meta)

    assert await tool._meta("SPY") == {}
    meta.fail = False
    assert (await tool._meta("SPY")).get("name") == "Test Fund", \
        "the failure was cached and the recovery never seen"


#: Deliberately NOT tested: that `_meta` returns its computed value rather than
#: re-reading `self._meta_cache[ticker]`. A review raised it as a concurrent-clobber
#: race, and it is not one -- there is no `await` between the memo write and the return,
#: so asyncio cannot switch tasks in that gap, in either the old shape or the new. The
#: form is kept because it is clearer, not because it fixes anything, and a test for it
#: could only ever pass. What was real in that finding is the memoized failure above.


@pytest.mark.asyncio
async def test_no_info_tool_at_all_still_fetches():
    listed, delisted = date(2024, 1, 1), date(2025, 1, 1)
    prices = _FakePrices(listed, delisted)
    data = await _tool(prices, None)._fetch_raw(ticker="SPY")
    assert len(data["observations"]) == (delisted - listed).days + 1


@pytest.mark.asyncio
async def test_the_floor_fallback_does_not_predate_tiingo_itself():
    """Every window before Tiingo's earliest coverage is a guaranteed-empty round trip.

    Measured against Tiingo's published supported_tickers.csv (109,430 rows): the
    earliest coverage of any asset type is 1960-01-29 -- mutual funds 1960-01-29,
    stocks 1962-01-02, ETFs 1978-01-03. A 1900 floor cost 24 empty requests on this
    path and the constant's comment described that as "a few".
    """
    assert _FLOOR_START >= date(1960, 1, 1), "the floor predates all Tiingo coverage"
    assert _FLOOR_START <= date(1960, 1, 29), "the floor would skip real coverage"

    listed, delisted = date(2020, 1, 1), date(2026, 1, 1)
    prices = _FakePrices(listed, delisted)
    await _tool(prices, None)._fetch_raw(ticker="SPY")

    empty = sum(1 for c in prices.calls
                if date.fromisoformat(c["end_date"]) < listed)
    assert len(prices.calls) <= 15, f"fallback cost {len(prices.calls)} round trips"
    assert empty <= 13, f"{empty} guaranteed-empty requests"


@pytest.mark.asyncio
async def test_a_series_with_no_data_fails_instead_of_caching_an_empty_one():
    """A request for a series the provider cannot serve must fail, not cache nothing.

    The base class does not validate what `_fetch_raw` returns, so an empty list is
    stored as a series with NULL bounds and count 0 -- and because the TTL is one day,
    every call for the next 24h is a cache HIT on that row, so the caller sees a blank
    chart rather than an error.
    """
    prices = _FakePrices(date(2010, 1, 1), date(2010, 1, 1),
                         gap=(date(2000, 1, 1), date(2026, 1, 1)))
    tool = _tool(prices, _FakeMeta(date(2010, 1, 1), date(2012, 1, 1)))

    with pytest.raises(ValueError, match="No price data for 'GONE'"):
        await tool._fetch_raw(ticker="GONE")


@pytest.mark.asyncio
async def test_a_provider_error_propagates_rather_than_being_swallowed():
    """An unknown ticker 404s at the provider; that must reach the caller as an error.

    Nothing wraps the per-window call, deliberately: the price fetch is the authority
    on whether a series exists, and a swallowed failure here would cache a partial or
    empty series as though it were whole.
    """
    class _Missing:
        calls = 0

        async def ainvoke(self, args):
            type(self).calls += 1
            raise RuntimeError("Tiingo request failed: ticker not found")

    prices = _Missing()
    with pytest.raises(RuntimeError, match="ticker not found"):
        await _tool(prices, _FakeMeta(None, None, fail=True))._fetch_raw(ticker="NOPE")
    assert prices.calls == 1, "the fetch kept windowing after a provider error"


@pytest.mark.asyncio
async def test_rows_dropped_in_translation_are_reported(caplog):
    """meida publishes a per-window `count` of what Tiingo SENT, not what survived.

    Its own field description says `count != len(prices)` means rows were dropped in
    translation. The tool previously read no completeness signal of any kind.
    """
    import logging

    listed, delisted = date(2024, 1, 1), date(2024, 1, 10)

    class _Lossy(_FakePrices):
        async def ainvoke(self, args):
            reply = await super().ainvoke(args)
            payload = json.loads(reply[0]["text"])
            payload["count"] = len(payload["prices"]) + 3      # claim more than sent
            return [{"type": "text", "text": json.dumps(payload)}]

    with caplog.at_level(logging.WARNING):
        await _tool(_Lossy(listed, delisted),
                    _FakeMeta(listed, delisted))._fetch_raw(ticker="SPY")

    assert any("dropped in translation" in r.message for r in caplog.records)


@pytest.mark.parametrize("meta_start,meta_end", [
    (date(2024, 1, 1), date(2000, 1, 1)),    # bounds transposed
    (date(2030, 1, 1), None),                # start in the future, no end
    (date(2030, 1, 1), date(2031, 1, 1)),    # whole range in the future
])
@pytest.mark.asyncio
async def test_a_degenerate_range_recovers_the_WHOLE_series(meta_start, meta_end):
    """A nonsense range must not yield a TRUNCATED series, not merely a non-empty one.

    Asserting only `data["observations"]` is what let this ship broken: the first
    parametrisation returned 367 of 9,133 rows and passed, because a one-window tail of
    a real history is non-empty. A degenerate range is only handled if the fallback
    recovers everything.
    """
    listed, delisted = date(2000, 1, 1), date(2025, 1, 1)
    prices = _FakePrices(listed, delisted)
    data = await _tool(prices, _FakeMeta(meta_start, meta_end))._fetch_raw(ticker="SPY")

    assert len(data["observations"]) == (delisted - listed).days + 1
    assert data["observations"][0]["date"] == listed.isoformat()
    assert data["observations"][-1]["date"] == delisted.isoformat()


@pytest.mark.asyncio
async def test_a_future_start_date_does_not_cache_an_empty_series():
    """`end = max(start, today)` was a no-op for a future start.

    It asked for one window at a date where data cannot exist, cached zero rows, and
    logged "fetching through today instead" -- a claim the code did not carry out.
    """
    listed, delisted = date(2010, 1, 1), date(2024, 1, 1)
    prices = _FakePrices(listed, delisted)
    data = await _tool(prices, _FakeMeta(date(2030, 1, 1), None))._fetch_raw(ticker="SPY")

    assert len(data["observations"]) == (delisted - listed).days + 1
    assert all(date.fromisoformat(c["start_date"]) <= date.today()
               for c in prices.calls), "a window was requested wholly in the future"


# ---------- termination ----------

@pytest.mark.asyncio
async def test_an_unbounded_range_cannot_spin_forever():
    """Only the backstop ends a range whose end never arrives."""
    listed = date(1000, 1, 1)
    prices = _FakePrices(listed, date(9999, 12, 31), echo_bounds=True)
    meta = _FakeMeta(listed, date(9999, 12, 31))
    data = await _tool(prices, meta)._fetch_raw(ticker="SPY")

    assert len(prices.calls) == _MAX_WINDOWS
    assert data["observations"]


@pytest.mark.asyncio
async def test_a_single_day_listing_is_one_window():
    day = date(2024, 3, 15)
    prices = _FakePrices(day, day)
    data = await _tool(prices, _FakeMeta(day, day))._fetch_raw(ticker="ONE")
    assert len(prices.calls) == 1
    assert len(data["observations"]) == 1


# ---------- the observation shape is unchanged ----------

@pytest.mark.asyncio
async def test_observations_keep_the_shape_the_cache_and_plotter_expect():
    """The windowing must not change what a cached row looks like."""
    listed, delisted = date(2024, 1, 1), date(2024, 1, 3)
    prices = _FakePrices(listed, delisted)
    data = await _tool(prices, _FakeMeta(listed, delisted))._fetch_raw(ticker="SPY")

    first = data["observations"][0]
    assert first["date"] == "2024-01-01", "the ISO timestamp must be cut to a date"
    assert first["value"] == "1.0", "value is the adjusted close, as a string"
    for field in _ROW_FIELDS:
        assert field in first


@pytest.mark.asyncio
async def test_observations_come_back_in_date_order():
    """`_obs_range` reads the first and last element as the series bounds.

    The fake returns each window's rows DESCENDING, which is the only way this asserts
    the sort rather than the fake's own ordering: against an ascending fake, deleting
    the sort changes nothing and the test passes on broken code.
    """
    listed, delisted = date(2010, 1, 1), date(2026, 1, 1)

    class _Descending(_FakePrices):
        async def ainvoke(self, args):
            reply = await super().ainvoke(args)
            payload = json.loads(reply[0]["text"])
            payload["prices"].reverse()
            return [{"type": "text", "text": json.dumps(payload)}]

    prices = _Descending(listed, delisted)
    tool = _tool(prices, _FakeMeta(listed, delisted))
    data = await tool._fetch_raw(ticker="SPY")

    dates = [o["date"] for o in data["observations"]]
    assert dates == sorted(dates)
    obs_start, obs_end, count = tool._obs_range(data)
    assert obs_start == listed.isoformat()
    assert obs_end == delisted.isoformat()
    assert count == len(dates)


@pytest.mark.asyncio
async def test_duplicate_dates_across_windows_are_collapsed():
    """If a vendor ever treats a window bound as inclusive on both sides."""
    listed, delisted = date(2000, 1, 1), date(2020, 1, 1)

    class _Overlapping(_FakePrices):
        async def ainvoke(self, args):
            # Widen every window by a day at the front, forcing an overlap.
            lo = date.fromisoformat(args["start_date"]) - timedelta(days=1)
            return await super().ainvoke({**args, "start_date": lo.isoformat()})

    prices = _Overlapping(listed, delisted)
    data = await _tool(prices, _FakeMeta(listed, delisted))._fetch_raw(ticker="SPY")

    dates = [o["date"] for o in data["observations"]]
    assert len(dates) == len(set(dates)), "a duplicated date reached the cache"
