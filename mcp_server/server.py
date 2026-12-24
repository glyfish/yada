"""yada MCP server.

Exposes yada's capabilities to an MCP client (Goose), which supplies the agent.
This is the first slice of the migration described in
``sefer/planning/yada-mcp-migration-plan.md``: one tool, wrapping the existing
deterministic ``render_report_plot``.

Design rules this server follows, from §5.3 and §5.4 of that plan:

* **Id-passing.** Tools take ids and return rendered artifacts. The model never
  holds series values, so it cannot paraphrase or interpolate them.
* **The chart is shown by an App.** A tool result means the *client* decides how
  output appears, and Goose collapses images behind an expander. An App means yada
  decides, and it is the only component that can read ``hostContext.theme``.
* **Thin shell.** Everything SDK-specific lives in this module; tool bodies
  delegate immediately into existing app code — which is what kept the
  ``FastMCP`` → ``MCPServer`` move to three edits.

Runs on the ``mcp>=2`` line. SSE is still supported there; what 2.0 changed
was the class name and where the transport knobs live.
"""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]


def _logs_to_stderr() -> None:
    """Move every stdout log handler to stderr.

    On a stdio server **stdout is the JSON-RPC channel**, so one log line
    interleaved with the protocol makes the client reject the server. `lib.logger`
    attaches a `StreamHandler(sys.stdout)` (navi/lib/logger.py:24).

    This must run *before* the app imports: `apps.agentic.core.checkpointer`
    builds its saver at import time and warns on failure, which would otherwise
    reach stdout before anything could redirect it.
    """
    for log in [logging.getLogger()] + [
        logging.getLogger(n) for n in logging.root.manager.loggerDict
    ]:
        for handler in log.handlers:
            if isinstance(handler, logging.StreamHandler) and handler.stream is sys.stdout:
                handler.setStream(sys.stderr)


_logs_to_stderr()

# Put yada's root on sys.path so `apps`, `api` and `lib` resolve however this was
# started. The client spawns us, and it decides the working directory: running
# from anywhere but the repo root otherwise fails with
# "No module named 'mcp_server'" or "No module named 'apps'". Anchored to
# __file__, so it holds for `python -m mcp_server.server` and for an absolute
# path to this file alike.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Load .env before any app imports: the agent tree builds LLM clients at import
# time and needs provider/API-key env vars already set.
load_dotenv(ROOT / ".env")

# The checkpointer defaults to "./.langgraph/state.sqlite", i.e. relative to the
# working directory the client chose for us. From a read-only or unexpected cwd it
# fails and warns at import time. Anchor it to the repo so it is cwd-independent.
os.environ.setdefault("YADA_CHECKPOINT_DIR", str(ROOT / ".langgraph"))

import base64  # noqa: E402
import hashlib  # noqa: E402
import re  # noqa: E402
from importlib.metadata import version as _pkg_version  # noqa: E402

from mcp.server.apps import Apps  # noqa: E402
from mcp.server.mcpserver import MCPServer  # noqa: E402
from mcp.types import Annotations, ImageContent, TextContent  # noqa: E402

import shortuuid  # noqa: E402
from langchain_core.messages import HumanMessage  # noqa: E402
from langchain_core.runnables import RunnableConfig  # noqa: E402

from apps.agentic.agents.plots.time_series_report_plot_agent import render_report_plot  # noqa: E402
from apps.agentic.agents.data.series_fetch import SERIES_SOURCE_SPECS  # noqa: E402
from apps.agentic.core.agents.messages import WorkerState  # noqa: E402
from apps.agentic.db.report_cache import ReportCache  # noqa: E402
from apps.agentic.db.series_cache import SeriesCache  # noqa: E402
from apps.agentic.db.vocabulary import Vocabulary  # noqa: E402
from apps.core.environment import current_environment, verify_database  # noqa: E402
from mcp_server.document_tools import register as register_document_tools  # noqa: E402
from apps.core.identity import current_user_id  # noqa: E402
from mcp_server.fred_tools import register as register_fred_tools  # noqa: E402
from mcp_server.etf_tools import register as register_etf_tools  # noqa: E402
from mcp_server.picker_tools import register as register_picker_tools  # noqa: E402
from mcp_server.series_tools import (  # noqa: E402
    _ensure_registry, register as register_series_tools)
from mcp_server.report_tools import register as register_report_tools  # noqa: E402
from mcp_server.request_log import install as install_request_log  # noqa: E402
from mcp_server.plot_app import HTML as PLOT_APP_HTML, app_meta, meta_for
from mcp_server.series_picker_app import HTML as SERIES_PICKER_HTML  # noqa: E402
from mcp_server.report_manage_app import HTML as REPORT_MANAGE_HTML  # noqa: E402

from lib.logger import get_logger  # noqa: E402

logger = get_logger("YADA")
_logs_to_stderr()  # get_logger may have attached a fresh stdout handler

#: lib.logger sets DEBUG, which on this server means the generate prompt and every
#: response body on every call. INFO is the useful default; one dial raises all of it.
#:   INFO   one line per request and per result
#:   DEBUG  response bodies, the agent's prompts, the ranker's scores
logger.setLevel(os.getenv("YADA_LOG_LEVEL", "INFO").upper())

#: Transport is selectable so the same server serves a local client over stdio and a
#: remote one over HTTP. Defaults to stdio, which is what Goose spawns.
#:   stdio            — client spawns this process; no network (default)
#:   streamable-http  — single endpoint at <host>:<port>/mcp; the current spec transport
#:   sse              — legacy two-endpoint form; what meida still runs
TRANSPORT = os.getenv("YADA_MCP_TRANSPORT", "stdio")
HOST = os.getenv("YADA_MCP_HOST", "127.0.0.1")  # loopback: see the warning in run()
PORT = int(os.getenv("YADA_MCP_PORT", "8081"))  # 8000 is the yada API, 8080 is meida

#: Reply with plain JSON rather than an SSE-framed stream.
#:
#: This is not cosmetic -- it decides which clients can connect at all. With SSE
#: framing the SDK demands the client send BOTH content types and answers 406
#: otherwise (mcp/server/streamable_http.py:462). Goose's rmcp client does not,
#: so it fails to add the extension with "406 Not Acceptable" in the server log.
#: With json_response the check relaxes to application/json alone (:452-454),
#: which is strictly more permissive -- a client sending both still passes.
#: We send no progress notifications, so nothing needs the stream.
JSON_RESPONSE = os.getenv("YADA_MCP_JSON_RESPONSE", "1") not in ("0", "false", "False")

#: mcp 2.x took the transport knobs off the constructor -- host, port and
#: json_response are run()/app-factory keywords now, and the factories do NOT fall
#: back to anything set here. They must be passed at the call site in run().
#: Reported in serverInfo and in the startup log. The SDK version goes alongside
#: it because an SDK mismatch is invisible otherwise -- mcp 2.3.0 sat in this env
#: for a week against 1.x code before anyone noticed.
VERSION = "0.1.0"
MCP_VERSION = _pkg_version("mcp")

#: The chart is shown by an App rather than returned as a bare image block, so
#: yada controls the presentation (Goose collapses tool-result images behind an
#: expander) and so the app can read hostContext.theme. See plan §5.4.
PLOT_URI = "ui://yada/plot"

#: The report builder: a search's hits as a multi-select table that writes the report
#: itself. The MCP-native form of the browser's showSeriesSelectionTable.
SERIES_PICKER_URI = "ui://yada/series-picker"

#: The report picker: the caller's saved reports as a table, which hands the chosen one
#: back to the model through `ui/message` so the ORDINARY plot path draws it. A page
#: cannot mount another page, so this is the only route that avoids a second renderer.
REPORT_MANAGE_URI = "ui://yada/report-manage"

apps = Apps()

#: Every App page, as (uri, html, name, title, description). A list rather than four
#: constants because the single-App assumptions used to be spread over the module, and
#: the second one existing is what makes them visible: a page added here is registered,
#: stamped and checkable, and a page added anywhere else is not.
_APP_PAGES = [
    (PLOT_URI, PLOT_APP_HTML, "yada-plot", "yada chart",
     "Displays a chart returned by the plot tools."),
    (SERIES_PICKER_URI, SERIES_PICKER_HTML, "yada-series-picker",
     "yada report builder",
     "Select series from a search and save them as a report."),
    (REPORT_MANAGE_URI, REPORT_MANAGE_HTML, "yada-report-manage",
     "yada report manager",
     "Pick one of the caller's saved reports and plot, edit or delete it."),
]


def _stamp(html: str) -> str:
    """Stamp a page with a hash of itself.

    So a stale build is visible at a glance rather than mistaken for a code bug: the
    client caches nothing, but the SERVER must be restarted for an edit to a page to
    take effect, and with two pages a restart that picked up only one is now possible.
    """
    return html.replace("__BUILD__", hashlib.sha256(html.encode()).hexdigest()[:6])


#: Kept for the plot page specifically, which is what the existing tests name.
APP_BUILD = hashlib.sha256(PLOT_APP_HTML.encode()).hexdigest()[:6]

for _uri, _html, _name, _title, _description in _APP_PAGES:
    apps.add_html_resource(_uri, _stamp(_html), name=_name, title=_title,
                           description=_description)

#: The URIs an `add_tool`-registered tool may bind to. `@apps.tool` raises for an
#: unregistered resource_uri (mcp/server/apps.py), but `add_tool(meta=app_meta(...))`
#: is unchecked -- `meta` is opaque to it -- so a typo there produces a tool that
#: advertises an App and renders nothing. Checked here instead.
_REGISTERED_APP_URIS = frozenset(uri for uri, *_ in _APP_PAGES)


def _bind(uri: str) -> dict:
    """The `_meta` binding an add_tool call needs, refusing an unregistered page."""
    if uri not in _REGISTERED_APP_URIS:
        raise ValueError(
            f"{uri!r} is not a registered App page; add it to _APP_PAGES. Binding a "
            f"tool to a missing resource fails silently at render time in the client.")
    return app_meta(uri, ["model", "app"])

# `server` is constructed AFTER the tool definitions below: MCPServer collects an
# extension's tools at construction, so decorators that run later are invisible to it.

#: The plotting code writes the PNG under html/plots/ and hands back a URL-shaped
#: "./plots/<name>.png". That URL is now VESTIGIAL -- it addressed a static mount in
#: api/main.py, which was deleted with the legacy stack, and nothing serves that path
#: any more. Only the <img src> escapes render_report_plot, so the name is recovered
#: from it and resolved on disk.
#:
#: `html/` is otherwise gone; this directory stays because apps/plots/*.py hardcode
#: './html/plots' as the savefig target at seven call sites. It is gitignored, so it
#: survives in the working tree but is not in the repository -- a fresh clone creates
#: it on the first plot only because matplotlib's savefig does, not because anything
#: here does. Moving the path out of html/ is the tidy-up this is waiting for.
PLOT_DIR = ROOT / "html" / "plots"
_IMG_SRC = re.compile(r'<img src="([^"]+)"')


def _plot_file(html: str) -> Path | None:
    """Resolve the PNG that `html` references, or None if it cannot be found."""
    match = _IMG_SRC.search(html)
    if not match:
        return None
    path = PLOT_DIR / match.group(1).rsplit("/", 1)[-1]
    return path if path.is_file() else None


def _series_key_text(key: list[dict]) -> str:
    """The id -> name mapping, as a markdown pipe table.

    The chart's legend carries bare series ids, because it has to: the median FRED title
    is 81 characters and renders about as wide as the whole plot, and 99.4% of the
    catalogue is over 30. So the id names the curve and this names the id.

    The browser gets the same mapping as an HTML table above the chart. An MCP client
    gets only the image, so without this a report plots as three indistinguishable
    coloured lines.

    Pipe-delimited rather than space-aligned because the App renders this in a
    proportional font, where padding to a column width aligns nothing -- the pipes are
    what survive. The cells are ALSO padded, so the same string still reads as a table
    in a client that shows it as plain text, and `plot_app.py` turns it into a real
    <table> with ruled columns.

    The title goes LAST because it is the one column with no bound -- titles run to 482
    characters -- and a variable-width field in the middle breaks the alignment of
    everything after it.
    """
    if not key:
        return ""

    def _cell(value) -> str:
        # 2,363 FRED titles contain a pipe ("39) ... Disputes with Clients | Dealers"),
        # which would split one cell into two and hand the row an extra column. Escaped
        # the way markdown escapes it; `plot_app.py` splits on unescaped pipes only.
        return str(value or "").replace("|", r"\|")

    def _val(row, field) -> str:
        """`14.8 (2020-04)` — the value, and the month it occurred.

        Month rather than the full date to keep four numeric columns inside a line:
        "April 2020" is the resolution anyone asks a chart for, and the clipped day is
        not a number anyone quotes. Empty when the series carried no bounds, which is
        how a caller that predates them still renders.
        """
        v = row.get(field)
        if v in (None, ""):
            return ""
        when = str(row.get(f"{field}_date") or "")[:7]
        return f"{v} ({when})" if when else str(v)

    twin = any(row.get("axis") for row in key)
    # Only when something has them: a chart whose series all failed to load should not
    # grow four empty columns.
    bounds = any(row.get("first") not in (None, "") for row in key)
    bound_cols = ["First", "Last", "Low", "High"] if bounds else []
    header = (["ID", "Units"] + (["Axis"] if twin else [])
              + bound_cols + ["Series"])
    rows = [[_cell(row.get("native_id")), _cell(row.get("units"))]
            + ([_cell(row.get("axis"))] if twin else [])
            + ([_cell(_val(row, f)) for f in ("first", "last", "low", "high")]
               if bounds else [])
            + [_cell(row.get("title"))]
            for row in key]
    # Pad every column but the last; padding an unbounded title buys nothing.
    widths = [max(len(r[i]) for r in [header, *rows]) for i in range(len(header) - 1)]

    def _line(cells: list[str]) -> str:
        padded = [c.ljust(w) for c, w in zip(cells, widths)] + [cells[-1]]
        return "| " + " | ".join(padded) + " |"

    rule = "|" + "|".join("-" * (w + 2) for w in [*widths, len(header[-1])]) + "|"
    return "\n".join([_line(header), rule, *(_line(r) for r in rows)])


def _as_image(path: Path) -> ImageContent:
    data = base64.b64encode(path.read_bytes()).decode()
    logger.info(f"returning {path.name} ({path.stat().st_size} bytes)")
    return ImageContent(type="image", data=data, mime_type="image/png")


def _content_to_text(content) -> str:
    """Flatten a message's content to plain text.

    LangChain content is sometimes a LIST of blocks (Anthropic format, e.g.
    `[{"type": "text", "text": "..."}]`) rather than a string. `str()` on that yields
    the list's repr, so the HTML the plot agent returns never matches `_split_html`'s
    `<img>` pattern and a Python literal leaks into the tool's text.

    Moved here from the orchestrator when that was deleted. It is the one piece of that
    module the MCP surface needed: `plot` reads the agent's last message directly, and
    did so with a bare `str()` until this arrived.
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for chunk in content:
            if isinstance(chunk, dict):
                text = chunk.get("text")
                if isinstance(text, str):
                    parts.append(text)
                    continue
            parts.append(str(chunk))
        return "\n".join(parts)
    return str(content)


def _split_html(output: str) -> tuple[str, list[Path]]:
    """Split an agent's HTML output into prose and the PNGs it references.

    Plot tools return ``<div class="..."><img src="./plots/x.png"></div>``, and the
    bar-chart agent prepends markdown commentary. Strip the image markup, keep the
    rest as text, and resolve each image on disk.
    """
    files: list[Path] = []
    for src in _IMG_SRC.findall(output):
        path = PLOT_DIR / src.rsplit("/", 1)[-1]
        if path.is_file():
            files.append(path)
        else:
            logger.warning(f"agent referenced a missing plot file: {src}")
    text = re.sub(r'<div class="[^"]*">\s*<img src="[^"]+">\s*</div>', "", output)
    # The plot agents' model intermittently echoes the wrapper's class name as a
    # pseudo-tag -- a stray "</bar-chart>" on its own line. It survives the rule
    # above (no <img> inside) and renders as literal text in the app, which escapes
    # HTML. Strip the known wrapper names, and any tag left alone on a line.
    text = re.sub(r"</?(?:bar-chart|multi-bar-chart|time-series-plot)>", "", text)
    text = re.sub(r"^\s*</?[A-Za-z][\w-]*\s*/?>\s*$", "", text, flags=re.MULTILINE)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip(), files


_initialized = False


def _initialize() -> None:
    """Verify the database and wire the caches. Idempotent."""
    global _initialized
    if _initialized:
        return
    environment = current_environment()
    logger.info(f"Starting yada MCP server: {verify_database(environment)}")
    SeriesCache.initialize(environment.db_url)
    ReportCache.initialize(environment.db_url)
    # Rows only -- no Chroma scan. Rebuilding here would add 34 s to every boot of
    # a server that stays up for days, and even verifying costs 3.8 s on the code
    # store, so staleness is checked lazily on first use instead.
    Vocabulary.initialize(environment.db_url)
    _initialized = True


#: Appended to every chart reply. The tool DESCRIPTION carries the same rule, but a
#: description is read before the call and this is read while the answer is written,
#: which is where the failure happens: a model naming UNRATE's 10.8 / 10.0 / 14.8 peaks
#: is not reading the axes, it is recalling the series and using the chart as the
#: pretext. Unconditional, unlike the NOT REFRESHED line, because the risk is present
#: on every chart and is worst exactly where the recall happens to be right.
NOTE = (
    "The key table gives each series' first, last, low and high with the month each "
    "occurred, taken from the data that was plotted. **Cite those; state no other "
    "figure** — not read off the axes, not recalled from memory. No observations are "
    "in this reply, so any number not in the table above is an estimate however "
    "confident it sounds.")

_plot_agent = None


@apps.tool(
    resource_uri=PLOT_URI,
    visibility=["model", "app"],
    meta=meta_for(PLOT_URI, ["model", "app"]),
    name="plot",
    description=(
        "Chart data that YOU ALREADY HAVE, from the request, and return an image. "
        "Handles bar charts (categorical or labelled data) and time series.\n"
        "**Do not use this for economic or market data.** It looks nothing up, so any "
        "series it draws must be supplied in the request — and values recalled rather "
        "than fetched produce a chart that looks correct and is not. Measured: asked "
        "for US GDP this way, the values came out 2.4% wrong on average and 6.8% at "
        "worst, on a chart indistinguishable from a right one.\n"
        "Use plot_series for anything in FRED and for any traded ticker — ETFs, mutual "
        "funds, stocks — since it fetches and draws from stored data; or plot_report "
        "for a saved report. Reach for this only when the numbers come from the user, "
        "or from a source with no fetch tool of its own."
    ),
)
async def plot(request: str) -> list[TextContent | ImageContent]:
    """Delegate to PlotAgent, which routes between bar charts and time series."""
    global _plot_agent
    _initialize()

    if _plot_agent is None:
        # Built lazily: constructing it makes an LLM client, which should not be a
        # cost of merely listing tools.
        from apps.agentic.agents.plots.plot_agent import PlotAgent

        _plot_agent = PlotAgent()

    state: WorkerState = {"messages": [HumanMessage(content=request)]}
    config = RunnableConfig(
        configurable={"thread_id": shortuuid.uuid()}, recursion_limit=50
    )
    try:
        result = await _plot_agent.agent.ainvoke(state, config)
    except Exception as exc:
        logger.warning(f"plot({request!r}) failed: {exc}")
        return [TextContent(type="text", text=f"Could not create the plot: {exc}")]

    output = _content_to_text(result["messages"][-1].content)
    text, files = _split_html(output)

    if not files:
        # No chart was produced. Say so plainly rather than returning prose that
        # could be mistaken for a result.
        logger.warning(f"plot({request!r}) produced no image")
        return [TextContent(type="text", text=text or "No chart was produced.")]

    content: list[TextContent | ImageContent] = []
    if text:
        content.append(TextContent(type="text", text=text))
    content.extend(_as_image(f) for f in files)
    return content


@apps.tool(
    resource_uri=PLOT_URI,
    visibility=["model", "app"],
    meta=meta_for(PLOT_URI, ["model", "app"]),
    name="plot_report",
    description=(
        "Render a stored time series report as a chart and return it as an image. "
        "Takes a report UUID, or a case-insensitive substring of the report title. "
        "The chart is drawn from the series cached under that report — it is never "
        "built from values supplied in the request, so the returned numbers are "
        "always the stored ones. Plot type and axis scale are chosen automatically "
        "from the series count and their units. Use this whenever the user asks to "
        "see, plot, chart or visualise a report they have already created.\n"
        "**Quote figures only from the key table in the reply.** It carries each "
        "series' first, last, low and high with the month each occurred, computed from "
        "the data actually drawn, so it cannot disagree with the image. Any other "
        "number is an estimate, whether read off the axes or recalled from memory, and "
        "no tool here returns observations so nothing downstream can catch it.\n"
        "A `NOT REFRESHED:` line in the reply means those series are drawn from stored "
        "snapshots of unknown age because the data server could not be reached. Say so "
        "when reporting the chart; do not present it as current."
    ),
)
async def plot_report(report_id_or_title: str) -> list[TextContent | ImageContent]:
    _initialize()

    # Warm the registry before the render's per-series refresh reaches for it.
    # `render_report_plot` lives in apps/agentic and cannot import this gate, so its
    # refresh is a no-op unless something else in this process has already connected --
    # which is how `plot_report` as the first call of a session drew a chart from
    # twelve-day-old snapshots and said nothing. `plot_series` has always gated; this
    # tool never did.
    #
    # Best-effort, unlike plot_series, which refuses outright: there the series are
    # being fetched for the first time and there is nothing to draw without them, while
    # here a saved report has a stored snapshot that is still worth plotting when meida
    # is down -- provided the reply says the data was not refreshed, which is what
    # `not_refreshed` below is for. One dial-out covers both sources: meida is a single
    # server publishing the fred_* and etf_* tools together.
    for _source in SERIES_SOURCE_SPECS:
        await _ensure_registry(_source)

    try:
        # The owner comes from the token on THIS message, resolved by the request-log
        # middleware -- never from an argument, which a model could supply. None when
        # no users are configured, which leaves the lookup unscoped exactly as before.
        result = await render_report_plot(report_id_or_title, owner=current_user_id())
    except ValueError as exc:
        # Report missing, or no series could be loaded. Fail loudly rather than
        # returning an empty success the model might paper over with prose.
        logger.warning(f"plot_report({report_id_or_title!r}) failed: {exc}")
        return [TextContent(type="text", text=f"Could not plot report: {exc}")]

    summary = (
        f"{result['report_title']} — {result['plot_type']} plot of "
        f"{result['series_count']} series (report_id {result['report_id']})"
    )
    key = _series_key_text(result.get("key") or [])
    if key:
        summary = f"{summary}\n\n{key}"
    summary = f"{summary}\n\nNo observation values are in this reply. Describe the chart's shape and name no figures — not from the axes, not from memory."

    # Say it in the reply, not only in the server log. A chart drawn from a snapshot of
    # unknown age is indistinguishable from a current one, and the model cannot see the
    # log line that would have told it otherwise.
    not_refreshed = result.get("not_refreshed") or []
    if not_refreshed:
        summary = (f"{summary}\n\nNOT REFRESHED: {', '.join(not_refreshed)}. The data "
                   f"server could not be reached, so these are plotted from their "
                   f"stored snapshots and may be out of date. Say so when reporting "
                   f"this chart.")

    plot_file = _plot_file(result["html"])
    if plot_file is None:
        logger.error(f"plot_report: rendered {result['report_id']} but found no PNG")
        return [TextContent(type="text", text=f"{summary}\n\n(plot file missing)")]

    return [TextContent(type="text", text=summary),
            TextContent(type="text", text=NOTE,
                        annotations=Annotations(audience=["assistant"])),
            _as_image(plot_file)]


server = MCPServer("yada", version=VERSION, extensions=[apps])

# After the server exists, not before -- the opposite of the @apps.tool rule above,
# which has to be earlier because MCPServer collects extension tools at construction.
# These are registered with add_tool because their descriptions are generated from the
# vocabulary, and a decorator takes a literal. Needs the database, so initialize first;
# that is a Postgres connect and a reflect, with no Chroma scan.
_initialize()
register_document_tools(server)
register_fred_tools(server)
register_picker_tools(server, SERIES_PICKER_URI, _bind(SERIES_PICKER_URI))
register_series_tools(server, PLOT_URI, _bind(PLOT_URI))
register_etf_tools(server)
register_report_tools(server, REPORT_MANAGE_URI, _bind(REPORT_MANAGE_URI))
install_request_log(server)


def run() -> None:
    """Start the server on the transport named by YADA_MCP_TRANSPORT.

    Over a network transport the server is **unauthenticated**: anything that can
    reach the port can plot, and `plot_report` reads the report store. The default
    binds loopback only. Before setting YADA_MCP_HOST to 0.0.0.0, put a
    `token_verifier`/`auth` on the FastMCP constructor or a reverse proxy in front —
    both are supported by this SDK version.
    """
    if TRANSPORT == "stdio":
        logger.info(f"Starting yada MCP server {VERSION} (mcp {MCP_VERSION}, transport=stdio, "
                    f"log level {logging.getLevelName(logger.level)})")
    else:
        path = "/mcp" if TRANSPORT == "streamable-http" else "/sse"
        logger.info(
            f"Starting yada MCP server {VERSION} (mcp {MCP_VERSION}) on "
            f"http://{HOST}:{PORT}{path} (transport={TRANSPORT}, "

            f"log level {logging.getLevelName(logger.level)})"
        )
        if HOST not in ("127.0.0.1", "localhost", "::1"):
            logger.warning(
                f"yada MCP server is bound to {HOST} with no authentication configured"
            )

    # Each transport takes its own keywords in 2.x, so dispatch rather than pass
    # one bag. json_response is load-bearing for Goose (see its note above) and is
    # NOT inherited from anywhere — omitting it here silently restores SSE framing
    # and the 406 it causes.
    if TRANSPORT == "streamable-http":
        server.run(transport="streamable-http", host=HOST, port=PORT,
                   json_response=JSON_RESPONSE)
    elif TRANSPORT == "sse":
        server.run(transport="sse", host=HOST, port=PORT)
    else:
        server.run(transport="stdio")


if __name__ == "__main__":
    run()
