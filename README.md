# YADA

A conversational, multi-agent system for economic and financial **data analysis**. YADA pairs a
FastAPI backend with a LangGraph agent orchestrator and a web UI: ask a question in natural
language and the agents search data sources, fetch and cache time series, run statistical
analysis, and generate plots and reports.

## Dependency on `navi`

> **YADA requires the [`navi`](https://github.com/glyfish/navi) library and does not run without it.**

YADA is the agent/application layer; **[`navi`](https://github.com/glyfish/navi) is the underlying quantitative-finance
library** it is built on. `navi` provides the `lib` package that YADA imports throughout
(`from lib.logger import get_logger`, API clients, statistical models, plots, DB helpers, and the
MCP client).

It is wired up as an **editable install of a sibling directory** — the first line of
[`requirements.in`](requirements.in) is:

```text
-e ../navi
```

This means:

- `navi` must be cloned **next to** `yada` so the layout is:

  ```text
  gly.fish/
  ├── navi/      # the library (provides the `lib` package) — required
  ├── meida/     # the MCP data server (FRED and ETF tools over SSE) — required to run
  └── yada/      # this repo
  ```

- Installing YADA's requirements (`pip install -r requirements.txt`) installs `navi` in editable
  mode, so local changes to `navi` are picked up immediately.
- The SSE **MCP client** lives in `navi`; the data API clients (FRED, ETF, BLS and the rest) live
  in `meida`. YADA calls them through the agents and the MCP tool registry.

See [navi's README](https://github.com/glyfish/navi) for the library's own setup and feature list.

## Architecture

A single **orchestrator** agent ([`apps/agentic/agents/orchestrator.py`](apps/agentic/agents/orchestrator.py))
receives each request and delegates to specialized sub-agents:

| Delegate | Responsibility |
| --- | --- |
| `delegate_to_document_agent` | RAG search over local ChromaDB stores — FRED metadata, ETF/mutual-fund info, GitHub code repos, PDF & research libraries |
| `delegate_to_time_series_agent` | Fetch time series from external sources via the MCP server and cache them |
| `delegate_to_data_info_agent` | Inspect already-cached series and report metadata |
| `delegate_to_plot_agent` | Build charts, time-series plots, and report plots |
| `delegate_to_search_agent` | Web search (Tavily) for anything not covered by the local stores |

Supporting pieces:

- **LLMs** via LangChain — OpenAI or Anthropic, selectable through env vars.
- **Vector stores** — ChromaDB collections persisted under `.db/` (FRED, ETF, GitHub, research, PDF).
- **Relational cache** — PostgreSQL (SQLAlchemy + Alembic) holding the time-series cache and saved reports (`public`), the strategy-config registry and promotion log (`trading`), and the run output of each trading mode (`backtest`, `paper`, `live` schemas). One database per environment (`yada` for prod, `yada_dev` for dev), selected by `YADA_ENV`; the API verifies on startup that the database is migrated to the code's head.
- **MCP** — the agents fetch live data through the [`meida`](https://github.com/glyfish/meida) MCP server (FastMCP, `fred_*` and `etf_*` tools over SSE).
- **Web UI** — a static frontend in `html/`, served at `/`.
- **Tracing** — optional LangSmith integration.

## Repository layout

```text
api/                 FastAPI app (api.main:app) and routers
apps/agentic/        Agent orchestrator, sub-agents, document loaders, DB cache models
apps/backtrader/     Backtesting: strategies, indicators, backtest DB, dashboards (moved from navi)
clients/fred/        FRED category/series data exports
alembic/             Database migrations
document_library/    Source documents for the RAG stores
research_library/
notebooks/           Jupyter notebooks for data loading and exploration
html/                Static web UI (served at /)
requirements.in      Top-level deps (includes `-e ../navi`); compiled to requirements.txt
```

## Prerequisites

- **Python 3.14** (this repo pins `3.14.7`)
- **[`navi`](https://github.com/glyfish/navi)** cloned as a sibling directory (see above)
- **PostgreSQL** — one database per environment (`yada` for prod, `yada_dev` for dev) holding the cache, reports, and trading tables
- The **[`meida`](https://github.com/glyfish/meida)** MCP server running — exposes the FRED and ETF tools at `MCP_URL` (default `http://localhost:8080/sse`); also a sibling repo built on `navi`
- API keys (see [Configuration](#configuration))

## Setup

```bash
# 1. Clone navi alongside yada (if not already present)
#    gly.fish/navi  and  gly.fish/yada  must be siblings
git clone <navi-repo-url> ../navi

# 2. Create and activate a Python 3.14 environment, then install.
#    This installs navi in editable mode via `-e ../navi`.
pip install -r requirements.txt

# 3. Configure environment variables
cp .env.example .env   # then edit (see Configuration below)

# 4. Run database migrations. Alembic targets the environment in .env (YADA_ENV,
#    default dev -> yada_dev); set it explicitly to migrate production.
alembic upgrade head
YADA_ENV=prod alembic upgrade head
```

## Running

```bash
# 1. Start the meida MCP server (sibling repo) so the FRED and ETF tools are
#    reachable at MCP_URL. From the meida checkout:
#        python mcp_server/server.py        # serves SSE on http://localhost:8080
#    See https://github.com/glyfish/meida for its setup.

# 2. Start the API + UI
#    --reload-dir limits the watcher to source dirs so indexing into .repos
#    (load_github_repo) doesn't trigger spurious restarts.
uvicorn api.main:app --reload --reload-dir api --reload-dir apps --port 8000
```

Then open <http://localhost:8000/> — the web UI is served from `html/` at the API root.

### Key endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/api/request` | Submit a request (non-streaming) |
| `POST` | `/api/request/stream` | Submit a request with streamed (SSE) responses |
| `POST` | `/api/request/resume` | Resume a run paused for human input |
| `GET` | `/api/reports`, `/api/reports/{id}` | List / fetch saved reports |
| `PUT` / `DELETE` | `/api/reports/{id}` | Update / delete a report |

## Configuration

Environment variables are loaded from `.env` at startup. `FRED_API_KEY` and `BLS_API_KEY` are used
by this repo — the FRED discovery crawl reads the former directly. There is **no ETF provider key
here**: yada reaches the ETF data provider only through meida's MCP server, so that key lives in
meida's `.env` as `ETF_DATA_API_KEY`.

| Variable | Required | Description |
| --- | --- | --- |
| `OPENAI_API_KEY` | yes¹ | OpenAI key (default LLM provider) |
| `ANTHROPIC_API_KEY` | yes¹ | Anthropic key (if `LLM_MODEL_PROVIDER=anthropic`) |
| `LLM_MODEL_PROVIDER` | no | `openai` (default) or `anthropic` |
| `AGENT_LLM_MODEL` | no | Orchestrator/agent model (default `gpt-4.1`) |
| `FILTER_LLM_MODEL` / `SCORING_LLM_MODEL` | no | Models for query-filter extraction and RAG scoring |
| `FRED_API_KEY` | yes | Federal Reserve Economic Data |
| `BLS_API_KEY` | no | Bureau of Labor Statistics |
| `TAVILY_API_KEY` | yes | Web search |
| `GITHUB_API_KEY` | no | Loading GitHub repos into the code RAG store |
| `YADA_ENV` | no | Environment, `dev` (default) or `prod`; selects the database (`yada_dev` / `yada`) for the app, `TradingDb`, and Alembic |
| `YADA_DB_URL` | no | Override of the database URL for non-default hosts/credentials; must agree with `YADA_ENV` |
| `MCP_URL` | no | MCP server URL (default `http://localhost:8080/sse`) |
| `RAG_SCORE_THRESHOLD` | no | Minimum similarity score for RAG retrieval |
| `YADA_CHECKPOINT_DIR` | no | LangGraph checkpoint directory (default `.langgraph`) |
| `LANGCHAIN_TRACING_V2`, `LANGCHAIN_API_KEY` / `LANGSMITH_API_KEY`, `LANGCHAIN_PROJECT` | no | LangSmith tracing |

¹ Provide the key matching your selected `LLM_MODEL_PROVIDER`.

## Notebooks

`notebooks/` contains Jupyter notebooks for loading the document stores (e.g.
`notebooks/documents/etf_document_loader.ipynb`) and exploring data. They import the same
`apps.agentic` and `navi` code as the application, so the editable `navi` install must be in place.

## FRED metadata store

The FRED document store is built from YAML exports under `clients/fred/`:

- `categories/<name>.yaml` — leaf FRED categories, each with its full path (breadcrumb) from the
  root category.
- `series/<name>.yaml` — the series metadata (id, title, observation range, frequency, units,
  notes) for every series in each leaf category.

These files are **not** generated in `yada`, and they are **not committed** (the directory is
gitignored) — they are produced offline in the [`meida`](https://github.com/glyfish/meida) repo
and copied in. The exporter (`meida/notebooks/fred/utils.py`) crawls the FRED category tree through
the meida MCP server — which wraps `navi`'s `FredClient` → the FRED API — in two stages:

1. **`find_leaf_categories()`** — breadth-first walks the category tree via the
   `fred_category_children` tool, recording every leaf category and its breadcrumb path, then writes
   `categories/<name>.yaml`. One driver notebook per top-level category lives under
   `meida/notebooks/fred/categories/` (`finance.ipynb`, `population.ipynb`, `international.ipynb`, …).
2. **`export_finance_category_series()`** — reads a categories file and, for each leaf, calls the
   `fred_category_series` tool to pull the series metadata, then writes `series/<name>.yaml` (driven
   by `meida/notebooks/fred/series/series_info.ipynb`).

Both stages rate-limit at ~2 s/call to stay polite to the FRED API. Once the exports are in place,
load them into the FRED Chroma collection with [`clients/bin/fred.py`](clients/bin/fred.py):

```bash
python clients/bin/fred.py                                     # ingest every export
python clients/bin/fred.py --filename fred_finance_32991.yaml  # ingest a single export
```
