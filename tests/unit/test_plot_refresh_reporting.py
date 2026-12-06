"""A chart drawn from a stale snapshot must say so.

The defect these pin, found while exercising the MCP surface from Goose on 2026-12-06:
`plot_report` as the first call of a session returned a normal-looking chart of
twelve-day-old data. Three things lined up to make it silent.

1. `fetch_series_into_cache` looks the tool up in `MCPToolRegistry` BEFORE the TTL is
   consulted -- the TTL check lives inside the caching tool, which is constructed from
   the registry handle -- so with an empty registry the TTL is never evaluated at all.
2. On that path it **returns None rather than raising**. `render_series_plot` discarded
   the return value and guarded only the raise, so "I did nothing" was indistinguishable
   from "refreshed" at the call site.
3. `plot_report` never called `_ensure_registry`. Only the two fetch tools, `plot_series`
   and the picker did, so whether a report plotted current data depended on what had run
   earlier in the same server process.

The loader then falls back to the persisted snapshot via `include_expired`, which is the
right behaviour -- a stored snapshot beats no chart -- but it has to be reported.
"""

from datetime import datetime

import pytest

from apps.agentic.agents.plots import time_series_report_plot_agent as plot_agent


def _entry(native_id: str, source: str = "fred") -> dict:
    """One row of the 8-key cache projection a report stores."""
    return {
        "cache_id": f"cache-{native_id}",
        "title": native_id,
        "source": source,
        "native_id": native_id,
        "frequency": "D",
        "observation_start": "1986-01-02",
        "observation_end": "2026-11-24",
        "metadata": {"units": "Dollars per Barrel"},
    }


@pytest.fixture
def rendered(monkeypatch):
    """Render without touching Postgres, the network, or matplotlib.

    Everything after the refresh loop is stubbed: the point of these tests is which
    series the loop reports, not what the chart looks like.
    """
    # Lists, matching the real loader's `tuple[list[datetime], list[float]]`. Returning
    # numpy arrays here makes the `if not times:` guard downstream raise on the array's
    # ambiguous truth value, which fails every test for a reason unrelated to the claim.
    monkeypatch.setattr(
        plot_agent, "_load_series_by_cache_id",
        lambda cache_id, date_from, date_to: (
            [datetime(2026, 11, 20), datetime(2026, 11, 24)],
            [1.0, 2.0],
        ))
    monkeypatch.setattr(plot_agent, "generate_time_series_plot",
                        lambda **kw: "plot.png")
    monkeypatch.setattr(plot_agent, "generate_time_series_comparison",
                        lambda **kw: "plot.png")
    monkeypatch.setattr(plot_agent, "_apply_plot_style", lambda: None)
    return None


async def test_a_none_return_is_reported_not_swallowed(rendered, monkeypatch):
    """The exact shape of the live defect: no raise, no refresh, no word of it.

    `fetch_series_into_cache` returns None when the source is unknown or its MCP tool
    is absent from the registry. Before the fix this test's assertion was impossible to
    write, because the information never left the function.
    """
    async def never_refreshes(source, native_id):
        return None

    monkeypatch.setattr(plot_agent, "fetch_series_into_cache", never_refreshes)

    result = await plot_agent.render_series_plot([_entry("DCOILWTICO")], "Crude")

    assert result["not_refreshed"] == ["DCOILWTICO"]
    # The chart is still produced -- falling back to the snapshot is deliberate.
    assert result["series_count"] == 1
    assert "img src" in result["html"]


async def test_a_raising_refresh_is_reported_too(rendered, monkeypatch):
    """The branch that was already caught still has to reach the caller.

    It was logged and dropped. A log line the model cannot see is not a report.
    """
    async def explodes(source, native_id):
        raise RuntimeError("meida said no")

    monkeypatch.setattr(plot_agent, "fetch_series_into_cache", explodes)

    result = await plot_agent.render_series_plot([_entry("DCOILWTICO")], "Crude")

    assert result["not_refreshed"] == ["DCOILWTICO"]


async def test_a_successful_refresh_reports_nothing(rendered, monkeypatch):
    """The negative case, so the warning cannot become permanent furniture.

    A warning that is always present is a warning nobody reads.
    """
    async def refreshes(source, native_id):
        return {"cache_id": f"cache-{native_id}"}

    monkeypatch.setattr(plot_agent, "fetch_series_into_cache", refreshes)

    result = await plot_agent.render_series_plot([_entry("DCOILWTICO")], "Crude")

    assert result["not_refreshed"] == []


async def test_every_unrefreshed_series_is_named(rendered, monkeypatch):
    """Not just the first. A report whose members come from two sources can have one
    source reachable and the other not -- meida publishes the fred_* and etf_* tools
    independently, which is why `_ensure_registry` is keyed per source."""
    async def only_fred_works(source, native_id):
        return {"cache_id": "x"} if source == "fred" else None

    monkeypatch.setattr(plot_agent, "fetch_series_into_cache", only_fred_works)

    result = await plot_agent.render_series_plot(
        [_entry("USSTHPI"), _entry("XHB", source="etf"), _entry("NAIL", source="etf")],
        "Housing")

    assert result["not_refreshed"] == ["XHB", "NAIL"]


async def test_refresh_false_reports_nothing(rendered, monkeypatch):
    """`plot_series` passes refresh=False because it has just fetched every series.

    Reporting those as unrefreshed would put a staleness warning on the one path that
    is guaranteed current.
    """
    async def must_not_be_called(source, native_id):
        raise AssertionError("refresh=False must not re-fetch")

    monkeypatch.setattr(plot_agent, "fetch_series_into_cache", must_not_be_called)

    result = await plot_agent.render_series_plot(
        [_entry("DCOILWTICO")], "Crude", refresh=False)

    assert result["not_refreshed"] == []


async def test_render_report_plot_passes_it_through(rendered, monkeypatch):
    """`render_report_plot` spreads `**result`, so this is the contract that carries
    the flag to the MCP tool. Pinned because a future refactor that names the keys
    explicitly would drop it silently -- exactly how this defect behaved."""
    async def never_refreshes(source, native_id):
        return None

    monkeypatch.setattr(plot_agent, "fetch_series_into_cache", never_refreshes)
    monkeypatch.setattr(plot_agent, "resolve_report_or_raise", lambda ref, owner, action: {
        "report_id": "11111111-1111-1111-1111-111111111111",
        "report_title": "Crude Oil Prices",
        "time_range_from": "1986-01-02",
        "time_range_to": None,
        "time_series_info": [_entry("DCOILWTICO")],
    })

    result = await plot_agent.render_report_plot("Crude Oil Prices")

    assert result["not_refreshed"] == ["DCOILWTICO"]
    assert result["report_title"] == "Crude Oil Prices"


# --- The key table's value bounds -------------------------------------------------
#
# Added 2026-12-06 after the no-values rule failed twice. Prohibition alone left the
# model with no truthful way to answer "how high did it get", so it estimated off the
# gridlines -- '~10.8%', 'nearly 15%' -- which reads as quoted fact. These four numbers
# per series close that gap without handing over the observations: a curve still cannot
# be paraphrased or interpolated from them.

from mcp_server.server import _series_key_text


async def test_bounds_come_from_the_plotted_data(rendered, monkeypatch):
    """First/last/low/high with the date each occurred."""
    async def fresh(source, native_id):
        return {"cache_id": "x"}
    monkeypatch.setattr(plot_agent, "fetch_series_into_cache", fresh)
    monkeypatch.setattr(
        plot_agent, "_load_series_by_cache_id",
        lambda cache_id, date_from, date_to: (
            [datetime(2020, 1, 1), datetime(2020, 4, 1), datetime(2020, 7, 1)],
            [3.6, 14.8, 11.1],
        ))

    row = (await plot_agent.render_series_plot([_entry("UNRATE")], "U"))["key"][0]

    assert (row["first"], row["first_date"]) == ("3.6", "2020-01-01")
    assert (row["last"], row["last_date"]) == ("11.1", "2020-07-01")
    assert (row["low"], row["low_date"]) == ("3.6", "2020-01-01")
    assert (row["high"], row["high_date"]) == ("14.8", "2020-04-01")


async def test_a_value_is_not_rounded(rendered, monkeypatch):
    """243.164 must not arrive as 243. Rounding reintroduces the estimation these
    replace -- the point is that the figure is quotable."""
    async def fresh(source, native_id):
        return {"cache_id": "x"}
    monkeypatch.setattr(plot_agent, "fetch_series_into_cache", fresh)
    monkeypatch.setattr(
        plot_agent, "_load_series_by_cache_id",
        lambda c, f, t: ([datetime(1947, 1, 1), datetime(2026, 7, 1)],
                         [243.164, 33010.036]))

    row = (await plot_agent.render_series_plot([_entry("GDP")], "G"))["key"][0]

    assert row["first"] == "243.164"
    assert row["high"] == "33010.036"


async def test_bounds_track_the_date_window(rendered, monkeypatch):
    """The whole reason to compute these from the plotted arrays rather than the cache
    row: a window that clips the spike must clip it out of `high` too, or the table
    quotes a peak the chart does not show."""
    async def fresh(source, native_id):
        return {"cache_id": "x"}
    monkeypatch.setattr(plot_agent, "fetch_series_into_cache", fresh)
    # Stands in for _load_series_by_cache_id having applied date_from/date_to.
    monkeypatch.setattr(
        plot_agent, "_load_series_by_cache_id",
        lambda c, f, t: ([datetime(2021, 1, 1), datetime(2021, 4, 1)], [6.4, 5.9]))

    row = (await plot_agent.render_series_plot(
        [_entry("UNRATE")], "U", date_from="2021-01-01"))["key"][0]

    assert row["high"] == "6.4"          # not 14.8 -- April 2020 is outside the window


def test_the_table_renders_the_columns():
    key = [{"native_id": "UNRATE", "title": "Unemployment Rate", "units": "%",
            "axis": "", "first": "3.4", "first_date": "1948-01-01",
            "last": "4.1", "last_date": "2026-10-01",
            "low": "2.5", "low_date": "1953-05-01",
            "high": "14.8", "high_date": "2020-04-01"}]

    text = _series_key_text(key)

    assert "High" in text and "14.8 (2020-04)" in text
    assert "2.5 (1953-05)" in text
    # Month, not the full date: four numeric columns have to fit on a line.
    assert "2020-04-01" not in text


def test_a_key_without_bounds_grows_no_columns():
    """A caller predating the bounds, or a chart whose series all failed to load,
    renders as it always did rather than with four empty columns."""
    text = _series_key_text([{"native_id": "GDP", "title": "Gross Domestic Product",
                              "units": "Bil. of $", "axis": ""}])

    assert "First" not in text and "High" not in text
    assert "GDP" in text
