"""The series tools are two-source now, and the two sources must not share a verdict.

`fetch_fred_series`, `fetch_etf_series` and `plot_series` run one body per concern: one
readiness gate, one fetch, one projection. Sharing the body is the point -- two copies
drift into disagreeing about what a failure looks like -- but three things must stay
*per source*, and each is pinned here because each was wrong before:

1. **Readiness.** The gate keyed on `fred_series_observations` globally, so a meida
   publishing ETF tools and not FRED reported ETF unavailable, and a meida publishing
   FRED and not ETF reported ETF *ready* -- the ticker then failed somewhere inside the
   fetch rather than at the gate, with a message that did not name the cause.
2. **The id-shape hint.** A FRED id is a short code `search_fred` reports; an ETF id is
   an exchange listing symbol. Handing a ticker the FRED hint sends the caller to a
   search tool that will never match it.
3. **Dispatch.** `plot_series` took `series_ids` and hardcoded `"fred"`. Tickers have
   their own argument rather than a `source` argument, because a `source` would make
   "UNRATE against SPY" -- one chart, two sources -- unexpressible.

No network and no database: the registry and `fetch_series_into_cache` are stubbed, so
what is tested is the routing and the text, which is all this module owns.
"""

import asyncio

import pytest

from mcp.server.mcpserver import MCPServer

import mcp_server.series_tools as series_tools
from apps.agentic.agents.data.series_fetch import SERIES_SOURCE_SPECS


# --------------------------------------------------------------------- fakes

class _CapturingServer:
    """Collects the closures `register` builds, without an MCPServer's wire layer.

    `plot_series` and the two fetch tools are defined inside `register`, so this is how
    a test gets at them. Schema questions use a real `MCPServer` instead -- see below.
    """

    def __init__(self):
        self.tools: dict = {}
        self.descriptions: dict = {}

    def add_tool(self, fn, *, name, description="", meta=None):
        self.tools[name] = fn
        self.descriptions[name] = description


class _Registry:
    """Stands in for MCPToolRegistry, holding exactly the tool names it is given.

    `discoveries` is one tool-set per successive connect, the last repeating, so a test
    can model a meida that is fixed and restarted while this process keeps running.
    Without it a connect discovers whatever the registry already held.
    """

    def __init__(self, *names, initialized=True, discoveries=None):
        self.names = set(names)
        self._initialized = initialized
        self.connects = 0
        self.discoveries = [set(d) for d in discoveries] if discoveries else None

    def has(self, name):
        return self._initialized and name in self.names

    def get(self, name):
        return object() if name in self.names else None

    async def initialize(self, **kwargs):
        self._initialized = True
        if self.discoveries:
            self.names = self.discoveries[min(self.connects,
                                              len(self.discoveries) - 1)]
        self.connects += 1


#: meida's real tool names for each source, read from the spec rather than retyped --
#: a rename there should break these tests loudly rather than leave them passing on
#: names the server no longer publishes.
FRED_OBS = SERIES_SOURCE_SPECS["fred"][0]
ETF_OBS = SERIES_SOURCE_SPECS["etf"][0]


def _entry(source, native_id, *, units="USD", count=3):
    return {
        "cache_id": f"cache-{native_id}",
        "source": source,
        "native_id": native_id,
        "title": f"{native_id} title",
        "frequency": "daily",
        "observation_start": "1993-01-29",
        "observation_end": "2026-11-27",
        "metadata": {"units": units, "observation_count": count},
    }


@pytest.fixture
def stub(monkeypatch):
    """Install a registry holding both sources, and a recording fetch.

    Returns the recorder: `calls` is the (source, native_id) sequence the tools asked
    for, in order, which is what the dispatch assertions read.
    """
    reg = _Registry(FRED_OBS, ETF_OBS)
    monkeypatch.setattr(series_tools, "MCPToolRegistry", reg)

    class Recorder:
        def __init__(self):
            self.calls = []
            self.raises = None
            self.returns_none = False   # the "no such series" reply from the cache

        async def fetch(self, source, native_id):
            self.calls.append((source, native_id))
            if self.raises is not None:
                raise self.raises
            return None if self.returns_none else _entry(source, native_id)

    rec = Recorder()
    rec.registry = reg
    monkeypatch.setattr(series_tools, "fetch_series_into_cache", rec.fetch)
    # A fresh lock per test: the module-level one binds to the first event loop that
    # acquires it, and pytest-asyncio gives each test its own loop.
    monkeypatch.setattr(series_tools, "_registry_lock", asyncio.Lock())
    return rec


@pytest.fixture
def tools(stub):
    """The three closures, with plotting stubbed out at the point it leaves this module."""
    server = _CapturingServer()
    series_tools.register(server, "ui://yada/plot", {})
    return server


# ------------------------------------------------- 1. registration and schemas

def test_all_three_tools_register():
    """Spelled out, so adding one is a deliberate edit here."""
    server = MCPServer("test", version="0")
    series_tools.register(server, "ui://yada/plot", {})
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert names == {"fetch_fred_series", "fetch_etf_series", "plot_series"}


@pytest.mark.parametrize("name", ["fetch_fred_series", "fetch_etf_series"])
def test_each_fetch_tool_publishes_an_output_schema(name):
    """`-> dict` generates none, and the caller's structured_content is then None with
    nothing saying why. Same rule the report tools are pinned to."""
    server = MCPServer("test", version="0")
    series_tools.register(server, "ui://yada/plot", {})
    tool = {t.name: t for t in asyncio.run(server.list_tools())}[name]
    assert tool.output_schema is not None
    assert tool.output_schema.get("type") == "object"


def test_plot_series_accepts_tickers_beside_series_ids():
    """The argument the ETF path needs. A `source` argument instead would make one
    chart drawn from two sources impossible to ask for."""
    server = MCPServer("test", version="0")
    series_tools.register(server, "ui://yada/plot", {})
    tool = {t.name: t for t in asyncio.run(server.list_tools())}["plot_series"]
    props = (tool.input_schema or {}).get("properties", {})
    assert {"series_ids", "tickers", "cache_ids"} <= set(props)


def test_the_etf_fetch_description_names_the_id_shape_not_a_fund_name(tools):
    """These are chosen by a model from the description alone, and the commonest wrong
    call is a fund's name where a ticker belongs."""
    description = tools.descriptions["fetch_etf_series"]
    assert len(description) > 100
    assert "ticker" in description.lower()
    assert "SPY" in description


def test_the_plot_description_mentions_both_sources(tools):
    description = tools.descriptions["plot_series"]
    assert "series_ids" in description and "tickers" in description


# ------------------------------------------------------- 2. the readiness gate

async def test_a_source_is_ready_only_when_its_own_tool_is_present(monkeypatch):
    monkeypatch.setattr(series_tools, "MCPToolRegistry", _Registry(FRED_OBS, ETF_OBS))
    assert await series_tools._ensure_registry("fred") is True
    assert await series_tools._ensure_registry("etf") is True


async def test_missing_etf_tool_disables_etf_and_leaves_fred_alone(monkeypatch):
    """The plan's requirement, in one assertion pair: a meida without the ETF tool must
    not take FRED fetch down with it."""
    monkeypatch.setattr(series_tools, "MCPToolRegistry", _Registry(FRED_OBS))
    assert await series_tools._ensure_registry("fred") is True
    assert await series_tools._ensure_registry("etf") is False


async def test_missing_fred_tool_disables_fred_and_leaves_etf_alone(monkeypatch):
    """The direction the old global flag got backwards. It keyed on the FRED tool, so
    this registry would have reported ETF unavailable as well."""
    monkeypatch.setattr(series_tools, "MCPToolRegistry", _Registry(ETF_OBS))
    assert await series_tools._ensure_registry("etf") is True
    assert await series_tools._ensure_registry("fred") is False


async def test_an_unknown_source_is_not_ready(monkeypatch):
    monkeypatch.setattr(series_tools, "MCPToolRegistry", _Registry(FRED_OBS, ETF_OBS))
    assert await series_tools._ensure_registry("bloomberg") is False


async def test_a_ready_registry_is_never_reconnected(monkeypatch):
    reg = _Registry(FRED_OBS, ETF_OBS)
    monkeypatch.setattr(series_tools, "MCPToolRegistry", reg)
    monkeypatch.setattr(series_tools, "_registry_lock", asyncio.Lock())
    for _ in range(3):
        await series_tools._ensure_registry("etf")
    assert reg.connects == 0


async def test_a_failed_connect_is_retried_rather_than_latched(monkeypatch):
    """`initialize` leaves the registry uninitialised when the connect fails. If this
    latched, one restart of meida would need a restart of yada to be noticed."""
    reg = _Registry(initialized=False)

    async def never_connects(**kwargs):
        reg.connects += 1          # stays uninitialised, as a failed connect does

    reg.initialize = never_connects
    monkeypatch.setattr(series_tools, "MCPToolRegistry", reg)
    monkeypatch.setattr(series_tools, "_registry_lock", asyncio.Lock())
    assert await series_tools._ensure_registry("etf") is False
    assert await series_tools._ensure_registry("etf") is False
    assert reg.connects == 2


async def test_a_connect_that_succeeded_without_the_tool_is_also_retried(monkeypatch):
    """The gap the test above does NOT cover, and the regression a review caught.

    A connect can succeed and still not publish the tool -- `initialize` only *warns*
    about a missing `required` name and marks the registry initialised anyway. Gating
    the retry on "has a connect happened" therefore latches: the source stays
    unavailable until this process restarts, where keying on the tool retries. The
    distinction is invisible unless a test separates "connect failed" from "connect
    succeeded, tool absent", which is exactly why it got through.
    """
    reg = _Registry(FRED_OBS)                 # reachable, initialised, no ETF tool
    monkeypatch.setattr(series_tools, "MCPToolRegistry", reg)
    monkeypatch.setattr(series_tools, "_registry_lock", asyncio.Lock())

    assert await series_tools._ensure_registry("etf") is False
    assert await series_tools._ensure_registry("etf") is False
    assert reg.connects == 2, "a missing tool must re-dial, not latch on the flag"


async def test_a_source_recovers_when_a_later_connect_publishes_its_tool(monkeypatch):
    """meida fixed and restarted while this process keeps running -- the live case.

    meida's ETF rename landed in its newest commit, so the version before it publishes
    the old tool name. Upgrading meida mid-session must not require restarting yada.
    """
    reg = _Registry(FRED_OBS, discoveries=[[FRED_OBS], [FRED_OBS, ETF_OBS]])
    monkeypatch.setattr(series_tools, "MCPToolRegistry", reg)
    monkeypatch.setattr(series_tools, "_registry_lock", asyncio.Lock())

    assert await series_tools._ensure_registry("etf") is False   # connect 1: absent
    assert await series_tools._ensure_registry("etf") is True    # connect 2: now there
    assert await series_tools._ensure_registry("etf") is True
    assert reg.connects == 2, "no further dial-out once the tool is present"


async def test_an_empty_discovery_does_not_disable_both_sources_permanently(monkeypatch):
    """A connect returning zero tools marks the registry initialised with an empty map.
    Keyed on the flag that kills every source for the process' life."""
    reg = _Registry(discoveries=[[], [FRED_OBS, ETF_OBS]])   # finds nothing first
    monkeypatch.setattr(series_tools, "MCPToolRegistry", reg)
    monkeypatch.setattr(series_tools, "_registry_lock", asyncio.Lock())

    assert await series_tools._ensure_registry("fred") is False
    assert await series_tools._ensure_registry("fred") is True
    assert await series_tools._ensure_registry("etf") is True


# --------------------------------------------------------------- 3. _fetch

async def test_fetch_projects_the_cache_entry(tools, stub):
    out = await tools.tools["fetch_etf_series"]("spy  ")
    assert out["status"] == "ok"
    assert stub.calls == [("etf", "spy")]          # trimmed, case left to the cache
    assert out["cache_id"] == "cache-spy"
    assert out["source"] == "etf"
    assert out["units"] == "USD"                   # read out of metadata, not the row
    assert out["observation_count"] == 3
    assert "not in this reply" in out["detail"]


async def test_fetch_refuses_a_blank_id_naming_its_own_argument(tools, stub):
    """The two tools name different arguments, and a caller fixing the call needs the
    one it actually passed."""
    etf = await tools.tools["fetch_etf_series"]("   ")
    fred = await tools.tools["fetch_fred_series"]("")
    assert etf == {"status": "error", "detail": "ticker is required."}
    assert fred == {"status": "error", "detail": "series_id is required."}
    assert stub.calls == []                        # nothing was fetched


async def test_fetch_reports_unavailable_without_fetching_when_the_gate_is_shut(tools, stub):
    stub.registry.names = {FRED_OBS}               # ETF tool gone
    out = await tools.tools["fetch_etf_series"]("SPY")
    assert out["status"] == "unavailable"
    assert "etf" in out["detail"]
    assert "nothing was cached" in out["detail"]
    assert stub.calls == []


async def test_a_missing_series_carries_its_own_sources_hint(tools, stub):
    """The hint is the whole value of the message, and it differs per source: a ticker
    is not findable with search_fred, so sending the caller there is a dead end."""
    stub.returns_none = True
    etf = await tools.tools["fetch_etf_series"]("NOPE")
    fred = await tools.tools["fetch_fred_series"]("NOPE")

    assert etf["status"] == "error" and fred["status"] == "error"
    assert "exchange ticker" in etf["detail"]
    assert "search_fred" not in etf["detail"]
    assert "search_fred" in fred["detail"]
    assert "exchange ticker" not in fred["detail"]


async def test_a_raising_fetch_becomes_an_error_not_an_exception(tools, stub):
    """A tool that raises reaches the client as a protocol error the model cannot act
    on; a status it can read keeps the conversation going."""
    stub.raises = RuntimeError("provider said no")
    out = await tools.tools["fetch_etf_series"]("SPY")
    assert out["status"] == "error"
    assert "provider said no" in out["detail"]


async def test_an_unknown_id_gets_the_hint_and_not_only_a_parse_error(tools, stub):
    """The path a wrong ticker actually takes, and it is NOT the `entry is None` one.

    An id the provider does not know fails to parse as JSON, so it arrives here as
    `Expecting value: line 1 column 1 (char 0)` -- measured live against a real server
    with 'NOT_A_TICKER'. On its own that is useless to whoever typed the id, so the
    detail must lead with the id shape and keep the parse error only as the reason.
    """
    import json

    stub.raises = json.JSONDecodeError("Expecting value", "", 0)
    out = await tools.tools["fetch_etf_series"]("NOT_A_TICKER")
    assert out["status"] == "error"
    assert "NOT_A_TICKER" in out["detail"]
    assert "exchange ticker" in out["detail"]            # the actionable part
    assert "Expecting value" in out["detail"]            # kept, but not the whole story
    assert out["detail"].index("exchange ticker") < out["detail"].index("Expecting value")


async def test_the_hint_on_the_raising_path_is_still_per_source(tools, stub):
    """The same separation as the `entry is None` path -- a FRED failure must not send
    the caller looking for an exchange ticker."""
    stub.raises = RuntimeError("boom")
    etf = await tools.tools["fetch_etf_series"]("NOPE")
    fred = await tools.tools["fetch_fred_series"]("NOPE")
    assert "exchange ticker" in etf["detail"] and "search_fred" not in etf["detail"]
    assert "search_fred" in fred["detail"] and "exchange ticker" not in fred["detail"]


# ---------------------------------------------------- 4. plot_series dispatch

@pytest.fixture
def plot(tools, monkeypatch):
    """plot_series with the plotting stack stubbed out at this module's boundary.

    `render_series_plot` raising is the cheapest way to stop after the fetch loop
    without reaching `mcp_server.server`'s image helpers, which a unit test has no
    business loading.
    """
    monkeypatch.setattr(series_tools, "cache_entries_for", lambda ids: list(ids))

    async def refuse(*args, **kwargs):
        raise ValueError("stopped after dispatch")

    monkeypatch.setattr(series_tools, "render_series_plot", refuse)
    return tools.tools["plot_series"]


async def test_tickers_are_fetched_as_etf_and_series_ids_as_fred(plot, stub):
    """One chart, two sources -- the case a `source` argument would have made
    impossible to ask for."""
    await plot(series_ids=["UNRATE"], tickers=["SPY"])
    assert stub.calls == [("fred", "UNRATE"), ("etf", "SPY")]


async def test_series_ids_keep_their_place_ahead_of_tickers(plot, stub):
    """Fetch order is chart order, so it is part of the contract, not an accident."""
    await plot(series_ids=["GDP", "UNRATE"], tickers=["SPY", "QQQ"])
    assert stub.calls == [("fred", "GDP"), ("fred", "UNRATE"),
                          ("etf", "SPY"), ("etf", "QQQ")]


async def test_tickers_alone_need_no_series_ids(plot, stub):
    await plot(tickers=["SPY"])
    assert stub.calls == [("etf", "SPY")]


async def test_blank_and_whitespace_ids_are_skipped_not_fetched(plot, stub):
    await plot(series_ids=["", "  "], tickers=["SPY", ""])
    assert stub.calls == [("etf", "SPY")]


async def test_nothing_to_plot_names_all_three_arguments(plot, stub):
    out = await plot()
    text = out[0].text
    assert "series_ids" in text and "tickers" in text and "cache_ids" in text
    assert stub.calls == []


async def test_a_shut_gate_names_the_source_and_plots_nothing(plot, stub):
    stub.registry.names = {FRED_OBS}
    out = await plot(tickers=["SPY"])
    text = out[0].text
    assert "etf" in text
    assert "SPY" in text
    assert "Nothing was plotted" in text
    assert stub.calls == []


async def test_a_failed_ticker_fetch_gives_the_etf_hint_not_the_fred_one(plot, stub):
    stub.raises = RuntimeError("boom")
    out = await plot(tickers=["NOPE"])
    text = out[0].text
    assert "exchange ticker" in text
    assert "search_fred" not in text


async def test_a_failed_fred_fetch_gives_the_fred_hint_not_the_etf_one(plot, stub):
    stub.raises = RuntimeError("boom")
    out = await plot(series_ids=["NOPE"])
    text = out[0].text
    assert "search_fred" in text
    assert "exchange ticker" not in text


async def test_cache_ids_are_used_without_being_fetched(plot, stub):
    await plot(cache_ids=["already-cached"])
    assert stub.calls == []
