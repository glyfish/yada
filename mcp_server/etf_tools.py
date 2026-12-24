"""
`search_etf` and `describe_etf`, over the Postgres catalogue.

Three orderings live here, in three places, and conflating them is the mistake this
module is shaped to avoid.

**`DISTINCT ON` hijacks the leading `ORDER BY`.** Postgres requires the `DISTINCT ON`
expressions to come first in `ORDER BY`, so dedup and ranking cannot share one statement:
written as one query the rows arrive ordered by *name*, with text ranks in no relevance
order at all. (Measured: the single-statement form returned ranks 0.306, 0.309, 0.063 in
that order.) So the row query is two stages -- an inner `DISTINCT ON` that picks which
listing represents a fund, and an outer `ORDER BY` that ranks between funds.

Window functions run *before* `DISTINCT ON` applies, which is what makes `listings` and
`other_symbols` free: `count(*) OVER (PARTITION BY ...)` and `array_agg(...) OVER (...)`
see every row of the group, so a fund cross-listed on four venues reports all four while
occupying one row.

**The row order is venue, then listing shape, then ticker shape, then relevance.**

    ORDER BY (region = 'US') DESC, (symbol !~ '\\.') DESC,
             (length(symbol) <= 3) DESC, rank DESC, symbol

Scored over 20 queries with a known-correct answer, that beats `ts_rank_cd` alone
3/20 -> 17/20 in the top three, and moves the median rank of the right fund from 215 to 6.
The third tier is **empirical and its mechanism is unknown**: short tickers are
disproportionately flagship funds, but the scarcity explanation does not hold -- only 827
of 17,576 three-letter combinations are in use. It is the third tier, so it only reorders
within US primary listings, and it is a tier rather than a score multiplier so a strongly
matching long ticker is not buried.

Never describe this as "most popular first". There is no popularity column here; that is
`search_fred`, whose ordering really is a published score.

**Family is a filter, not a ranking signal**, and it resolves through a ladder in Python
rather than one clever SQL predicate: exact name, then brand, then substring, first
non-empty rung wins. `filters_applied` reports which rung matched, so a caller that said
"iShares" learns the stored value is "BlackRock". Family *size* orders exactly one thing:
the vocabulary list in `describe_etf`.
"""

from __future__ import annotations

from time import perf_counter
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Engine

from apps.core.environment import db_url
from mcp_server.etf_models import (
    ETFFacet, ETFFacets, ETFFamilies, ETFFamily, ETFFund, ETFHits, ETFStatus,
)

from lib.logger import get_logger

logger = get_logger("YADA")

_engine: Engine | None = None

#: Normalises a letter-digit hyphen, exactly as the generated column does. Applied to the
#: QUERY too: dehyphening only the stored text would leave "nasdaq-100" unmatchable
#: against a vector that holds 'nasdaq' and '100'.
_DEHYPHEN = r"regexp_replace(:q, '([A-Za-z])-([0-9])', '\1 \2', 'g')"

#: Closed vocabularies, returned whole on a no_match so the caller learns the legal set.
_EXHAUSTIVE_FACETS = ("category_group", "category", "currency", "region")

#: The family ladder. Order is the precedence; the first rung with any row wins.
_FAMILY_RESOLVERS = (
    ("exact family", "lower(family) = lower(:v)"),
    ("brand", "lower(brand) = lower(:v)"),
    ("contains", "(family ILIKE '%%' || :v || '%%' OR brand ILIKE '%%' || :v || '%%')"),
)

_ASSET_CLASS = "etf"


def _conn():
    global _engine
    if _engine is None:
        _engine = sa.create_engine(db_url(), pool_pre_ping=True)
    return _engine.connect()


def _log(tool: str, arguments: dict, started: float, outcome: str) -> None:
    shown = " ".join(f"{k}={v!r}" for k, v in arguments.items() if v is not None)
    logger.info(f"{tool} <- {shown} | {outcome} in {perf_counter() - started:.2f}s")


def _resolve_family(conn, value: str) -> tuple[str | None, str | None]:
    """(canonical family, which rung matched), or (None, None).

    A ladder rather than one predicate because the rungs have different precision: an
    exact name must beat a substring, or asking for "Vanguard" could resolve to
    "Vanguard Group Hong Kong" when both exist.
    """
    for label, predicate in _FAMILY_RESOLVERS:
        row = conn.execute(
            sa.text(f"SELECT family FROM etf_family WHERE {predicate} "
                    f"ORDER BY funds DESC LIMIT 1"),
            {"v": value}).first()
        if row:
            return row[0], label
    return None, None


def _facet_values(conn, facet: str, limit: int | None = None) -> list[ETFFacet]:
    """Counts per value for one facet, biggest first."""
    if facet == "region":
        sql = ("SELECT x.region AS value, count(*) AS funds "
               "FROM security f JOIN etf_exchange x USING (exchange) "
               "WHERE f.asset_class = :cls AND f.delisted IS NOT TRUE "
               "GROUP BY 1 ORDER BY 2 DESC")
    elif facet == "family":
        sql = ("SELECT coalesce(brand, family) AS value, funds "
               "FROM etf_family ORDER BY funds DESC, family")
    else:
        sql = (f"SELECT {facet} AS value, count(*) AS funds FROM security "
               f"WHERE asset_class = :cls AND delisted IS NOT TRUE "
               f"AND {facet} IS NOT NULL GROUP BY 1 ORDER BY 2 DESC")
    if limit:
        sql += f" LIMIT {int(limit)}"
    rows = conn.execute(sa.text(sql), {"cls": _ASSET_CLASS}).mappings().all()
    return [ETFFacet(value=str(r["value"]), funds=int(r["funds"])) for r in rows]


def _available_for(conn, failed: list[str]) -> dict[str, list[str]]:
    """Legal values for whichever filters produced nothing."""
    available: dict[str, list[str]] = {}
    for facet in failed:
        if facet == "family":
            top = _facet_values(conn, "family", limit=40)
            total = conn.execute(sa.text("SELECT count(*) FROM etf_family")).scalar_one()
            available["family"] = [f.value for f in top] + [
                f"... and {total - len(top)} more; call describe_etf(facet='family')"
            ] if total > len(top) else [f.value for f in top]
        elif facet in _EXHAUSTIVE_FACETS:
            available[facet] = [f.value for f in _facet_values(conn, facet)]
    return available


def register(server) -> None:
    """Register search_etf and describe_etf."""

    async def search_etf(query: str | None = None,
                         family: str | None = None,
                         region: str | None = None,
                         exchange: str | None = None,
                         category_group: str | None = None,
                         category: str | None = None,
                         currency: str | None = None,
                         include_delisted: bool = False,
                         limit: int = 10) -> ETFHits:
        started = perf_counter()
        requested = {k: str(v) for k, v in (
            ("query", query), ("family", family), ("region", region),
            ("exchange", exchange), ("category_group", category_group),
            ("category", category), ("currency", currency),
        ) if v}
        limit = max(1, min(int(limit or 10), 50))

        if not any((query, family, region, exchange, category_group, category, currency)):
            return ETFHits(
                status=ETFStatus.error, filters_requested=requested,
                detail="Give a query (e.g. 'gold miners'), or at least one filter. "
                       "describe_etf lists what can be filtered on.")

        try:
            with _conn() as conn:
                applied: dict[str, str] = {}
                where = ["f.asset_class = :cls"]
                params: dict[str, Any] = {"cls": _ASSET_CLASS}

                if not include_delisted:
                    # IS NOT TRUE, not NOT delisted: the column is nullable and a fund of
                    # unknown status is treated as live.
                    where.append("f.delisted IS NOT TRUE")

                if family:
                    canonical, rung = _resolve_family(conn, family)
                    if canonical is None:
                        _log("search_etf", requested, started, "no family")
                        return ETFHits(
                            status=ETFStatus.no_match, filters_requested=requested,
                            available=_available_for(conn, ["family"]),
                            detail=f"No family matches '{family}' by name, brand or "
                                   f"substring.")
                    where.append("f.family = :family")
                    params["family"] = canonical
                    applied["family"] = (canonical if rung == "exact family"
                                         else f"{canonical} (matched by {rung})")

                for column, value in (("region", region), ("exchange", exchange),
                                      ("category_group", category_group),
                                      ("category", category), ("currency", currency)):
                    if not value:
                        continue
                    if column == "region":
                        where.append("x.region = :region")
                    else:
                        where.append(f"lower(f.{column}) = lower(:{column})")
                    params[column] = value
                    applied[column] = value

                # An exact symbol is not a text search. "SPY" tokenises to 'spy',
                # which matches SPYQ, YSPY and every summary mentioning the word -- and
                # ts_rank_cd has no reason to put the fund actually called SPY first.
                # Measured before this branch existed: query="SPY" returned SPYQ, YSPY,
                # BUFR. So a query that IS a symbol in the catalogue resolves to it, and
                # the text search becomes the fallback rather than the only path.
                exact_symbol = None
                if query and not applied:
                    candidate = query.strip().upper()
                    if candidate and " " not in candidate:
                        row = conn.execute(
                            sa.text("SELECT symbol FROM security "
                                    "WHERE asset_class = :cls AND upper(symbol) = :s"),
                            {"cls": _ASSET_CLASS, "s": candidate}).first()
                        exact_symbol = row[0] if row else None

                if exact_symbol:
                    where.append("f.symbol = :symbol")
                    params["symbol"] = exact_symbol
                    applied["symbol"] = exact_symbol
                elif query:
                    where.append("f.search_tsv @@ qq.q")
                    params["q"] = query

                from_clause = ("FROM security f "
                               "LEFT JOIN etf_exchange x USING (exchange)")
                if query and not exact_symbol:
                    cte = (f"WITH qq AS (SELECT websearch_to_tsquery('english', "
                           f"{_DEHYPHEN}) AS q) ")
                    from_clause += ", qq"
                    rank_expr = "ts_rank_cd(f.search_tsv, qq.q)"
                else:
                    cte = ""
                    rank_expr = "0::real"

                # Stage one: one row per distinct fund, choosing which listing represents
                # it. The DISTINCT ON key MUST lead ORDER BY, which is why ranking cannot
                # happen here. Window functions run before the dedup, so the listing
                # count and sibling symbols see the whole group.
                inner = f"""
                {cte}SELECT DISTINCT ON (f.name, f.family, x.region)
                       f.symbol, f.name, f.family, f.category_group, f.category,
                       f.exchange, x.region, f.currency, f.delisted,
                       {rank_expr} AS rank,
                       count(*) OVER (PARTITION BY f.name, f.family, x.region) AS listings,
                       array_agg(f.symbol) OVER (PARTITION BY f.name, f.family, x.region)
                           AS group_symbols
                  {from_clause}
                 WHERE {' AND '.join(where)}
                 ORDER BY f.name, f.family, x.region,
                          (f.symbol !~ '\\.') DESC,
                          length(f.symbol), f.symbol
                """

                # Stage two: the order the caller actually sees.
                outer = f"""
                WITH cand AS ({inner})
                SELECT *, count(*) OVER () AS total FROM cand
                 ORDER BY (region = 'US') DESC NULLS LAST,
                          (symbol !~ '\\.') DESC,
                          (length(symbol) <= 3) DESC,
                          rank DESC,
                          symbol
                 LIMIT {limit}
                """
                rows = conn.execute(sa.text(outer), params).mappings().all()

                # The other two counts, from the same predicate without the dedup. Two
                # extra indexed counts per search, against a model quoting a number that
                # means something other than what it says.
                counted = f"""
                {cte}SELECT count(*) AS listings,
                       count(DISTINCT (f.name, f.family)) AS funds
                  {from_clause}
                 WHERE {' AND '.join(where)}
                """
                totals = conn.execute(sa.text(counted), params).mappings().first()

                # Breakdowns over the WHOLE match, not the page. Without these a model
                # asked "which exchanges" can only tally the rows it was given -- and it
                # does: observed summarising 4,997 listings from a 50-row page, and
                # saying so. An aggregate the tool computes cannot be sampled wrongly.
                grouped = f"""
                {cte}SELECT coalesce(f.exchange, '(none)') AS value, count(*) AS funds
                  {from_clause}
                 WHERE {' AND '.join(where)}
                 GROUP BY 1 ORDER BY 2 DESC, 1
                """
                by_exchange = conn.execute(sa.text(grouped), params).mappings().all()
                grouped_region = f"""
                {cte}SELECT coalesce(x.region, '(unmapped)') AS value, count(*) AS funds
                  {from_clause}
                 WHERE {' AND '.join(where)}
                 GROUP BY 1 ORDER BY 2 DESC, 1
                """
                by_region = conn.execute(sa.text(grouped_region), params).mappings().all()

                if not rows:
                    failed = [k for k in ("region", "exchange", "category_group",
                                          "category", "currency") if requested.get(k)]
                    available = _available_for(conn, failed)
                    detail = (f"Nothing matches {requested}."
                              if not query else
                              f"No fund matches '{query}'"
                              + (f" with {applied}" if applied else "") + ".")
                    if not failed and query:
                        detail += (" Try fewer words, or describe_etf to see the "
                                   "category and family vocabularies.")
                    _log("search_etf", requested, started, "no match")
                    return ETFHits(
                        status=ETFStatus.no_match, request=query or "",
                        filters_requested=requested, filters_applied=applied,
                        available=available, detail=detail)

                funds = []
                for i, r in enumerate(rows, 1):
                    siblings = [s for s in (r["group_symbols"] or []) if s != r["symbol"]]
                    funds.append(ETFFund(
                        rank=i, symbol=r["symbol"], name=r["name"], family=r["family"],
                        category_group=r["category_group"], category=r["category"],
                        exchange=r["exchange"], region=r["region"],
                        currency=r["currency"], delisted=r["delisted"],
                        best_score=float(r["rank"] or 0.0),
                        listings=int(r["listings"] or 1),
                        other_symbols=sorted(siblings),
                    ))

                _log("search_etf", requested, started, f"{len(funds)} of {rows[0]['total']}")
                return ETFHits(
                    status=ETFStatus.ok, request=query or "",
                    filters_requested=requested, filters_applied=applied,
                    funds=funds, has_more=int(rows[0]["total"]) > limit,
                    distinct_funds=int(totals["funds"] or 0),
                    total_listings=int(totals["listings"] or 0),
                    exchanges=len(by_exchange),
                    by_exchange=[ETFFacet(value=r["value"], funds=int(r["funds"]))
                                 for r in by_exchange],
                    by_region=[ETFFacet(value=r["value"], funds=int(r["funds"]))
                               for r in by_region],
                    limit=limit)
        except Exception as exc:
            logger.warning(f"search_etf({requested}) failed: {exc}")
            _log("search_etf", requested, started, "error")
            return ETFHits(status=ETFStatus.error, filters_requested=requested,
                           detail=f"Search failed: {exc}")

    async def describe_etf(facet: str = "family", limit: int = 40) -> ETFFacets | ETFFamilies:
        """The filter vocabularies. `family` is the only one that is truncated."""
        started = perf_counter()
        facet = (facet or "family").strip().lower()
        legal = ("family", "category_group", "category", "currency", "region", "exchange")
        if facet not in legal:
            return ETFFacets(
                status=ETFStatus.error, facet=facet,
                detail=f"Unknown facet {facet!r}. One of: {', '.join(legal)}.")
        try:
            with _conn() as conn:
                if facet == "family":
                    limit = max(1, min(int(limit or 40), 200))
                    rows = conn.execute(sa.text(
                        "SELECT coalesce(brand, family) AS label, family, funds, us_funds "
                        "FROM etf_family ORDER BY funds DESC, family LIMIT :lim"),
                        {"lim": limit}).mappings().all()
                    total = conn.execute(
                        sa.text("SELECT count(*) FROM etf_family")).scalar_one()
                    shown = sum(r["funds"] for r in rows)
                    everything = conn.execute(sa.text(
                        "SELECT coalesce(sum(funds), 0) FROM etf_family")).scalar_one()
                    _log("describe_etf", {"facet": facet}, started, f"{len(rows)}/{total}")
                    return ETFFamilies(
                        status=ETFStatus.ok, limit=limit, total=int(total),
                        families=[ETFFamily(label=r["label"], family=r["family"],
                                            funds=int(r["funds"]),
                                            us_funds=int(r["us_funds"])) for r in rows],
                        detail=(f"Top {len(rows)} of {total} families, covering "
                                f"{shown:,} of {everything:,} funds. The tail is long, so "
                                f"pass a bigger limit or filter by name rather than "
                                f"reading the whole list. Pass `label` or `family` to "
                                f"search_etf's family argument."))

                values = _facet_values(conn, facet)
                _log("describe_etf", {"facet": facet}, started, f"{len(values)} values")
                return ETFFacets(
                    status=ETFStatus.ok, facet=facet, values=values, total=len(values),
                    exhaustive=True,
                    detail=f"All {len(values)} values of {facet}, with live fund counts. "
                           f"Pass any of them to search_etf.")
        except Exception as exc:
            logger.warning(f"describe_etf({facet!r}) failed: {exc}")
            return ETFFacets(status=ETFStatus.error, facet=facet,
                             detail=f"Lookup failed: {exc}")

    server.add_tool(
        search_etf, name="search_etf",
        description=(
            "Find ETFs, mutual funds and other listed funds by what they are, and return "
            "their tickers. **This is how a ticker is found** — pass the result's symbol "
            "to fetch_etf_series, or to plot_series' tickers argument.\n"
            "- query: what the fund does, in the user's words, e.g. 'gold miners', "
            "'nasdaq 100', 'inverse treasury'. Searched over name, issuer, category and "
            "the prospectus summary.\n"
            "- family: the issuer. Resolves by name, then brand, then substring, so "
            "'iShares' finds BlackRock's funds; filters_applied reports the canonical "
            "name.\n"
            "- region / exchange / category_group / category / currency: filters. "
            "describe_etf lists every legal value.\n"
            "- include_delisted: default false.\n"
            "- limit: default 10, max 50.\n"
            "Cross-listings of one fund collapse into a single row, with the other "
            "tickers under other_symbols. Results are ordered by venue (US first), then "
            "primary-over-cross listing, then ticker shape, then text relevance — NOT by "
            "size, assets or popularity.\n"
            "**This catalogue holds no size, assets, age, expense ratio or liquidity, "
            "so state none of them.** Saying one fund is the largest, oldest or most "
            "liquid of a result set is recall, not retrieval, and it reads as "
            "retrieval — measured: a gold-miner search came back with 'GDX is the "
            "largest/most established (oldest, most liquid)', none of which any field "
            "here carries. It is the most dangerous shape on this tool because it is "
            "the claim a reader picks a fund on, it is right often enough to be "
            "trusted, and nothing in the reply marks it as unsourced. Report what the "
            "rows say — issuer, venue, how many listings, whether delisted — and say "
            "plainly that size and liquidity are not in this catalogue.\n"
            "Use search_fred instead for economic statistics; this covers traded funds "
            "only."),
    )

    server.add_tool(
        describe_etf, name="describe_etf",
        description=(
            "List the values a search_etf filter accepts, with how many funds each "
            "holds. Call this when a filter returned nothing, or to find out what the "
            "catalogue can distinguish before guessing.\n"
            "- facet: 'family' (637 issuers, returned biggest-first and truncated), or "
            "'category_group' (19), 'category' (32), 'currency' (33), 'region' (6) or "
            "'exchange' — those five are complete.\n"
            "- limit: families only, default 40, max 200.\n"
            "Family is the only facet whose size means anything: the counts tell you "
            "whether a filter will narrow usefully. For the funds themselves, call "
            "search_etf."),
    )

    logger.info("ETF tools registered: search_etf, describe_etf")
