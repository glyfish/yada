"""
Response models for `search_etf` and `describe_etf`.

Own models rather than an import from `fred_models`, because the deliberate divergences
are the interesting part and a shared base would hide them:

``no popularity, so ``best_score`` means something``
    FRED publishes a 0-100 usage score and `search_fred` sorts on it, which makes its
    text rank an implementation detail not worth returning. There is no such score here,
    so relevance *is* `ts_rank_cd` and the model is told what it was -- and told that the
    row order is not relevance order, because venue and listing shape outrank it.

``include_delisted=False, the inverse of currently_relevant``
    FRED's discontinued series are two thirds of the store and are *not* filtered by
    default, because popularity already sinks them and a dead series is sometimes the one
    wanted. Nothing sinks a delisted fund, so the default here excludes them. `delisted`
    is nullable -- the three collections that share this table do not carry it -- so the
    predicate is `IS NOT TRUE`, and a fund of unknown status counts as live.

``available is exhaustive for four facets and candidate-shaped for one``
    `category_group` (19), `category` (32), `currency` (33) and `region` (6) are closed
    vocabularies small enough to return whole, so a `no_match` can say exactly what the
    legal values are. `family` has 637 values and a long tail -- 182 hold one fund -- so
    it comes back as the top candidates plus a count, never as a complete list.

The row order is **not** "most popular first" and must never be described that way. It
ranks venue, then listing shape, then ticker shape, then text relevance. Any prose that
calls it popularity is wrong, and `search_fred` is the tool whose ordering really is a
published popularity score.
"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class ETFStatus(str, Enum):
    ok = "ok"
    no_match = "no_match"
    error = "error"


class ETFOutcome(BaseModel):
    """Shared envelope. Mirrors `FredOutcome` so one reader learns both surfaces."""

    status: ETFStatus
    request: str = Field(
        default="",
        description="The query as it was interpreted, after hyphen normalisation")
    filters_requested: dict[str, str] = Field(
        default_factory=dict,
        description="What the caller asked for, verbatim")
    filters_applied: dict[str, str] = Field(
        default_factory=dict,
        description="What was actually used. A family may differ from what was asked: it "
                    "resolves through exact name, then brand, then substring, and this "
                    "names the rung that matched so the canonical value is learnable")
    available: dict[str, list[str]] = Field(
        default_factory=dict,
        description="Legal values for a filter that matched nothing. Exhaustive for "
                    "category_group, category, currency and region; the top families "
                    "plus a count for family, which has 637 values")
    detail: str | None = Field(
        default=None,
        description="Why a no_match happened, or what to try instead")


class ETFFund(BaseModel):
    """One fund. `symbol` is the only field another tool consumes."""

    rank: int = Field(description="Position in this result, 1-based. NOT a quality score")
    symbol: str = Field(
        description="The exchange listing symbol. Pass it to fetch_etf_series or to "
                    "plot_series' tickers argument")
    name: str | None = Field(
        description="The fund's name. Null for 8 of 32,270 rows, which are kept: a fund "
                    "with no name still has a ticker")
    family: str | None = Field(description="The issuer as the source spells it")
    category_group: str | None = Field(description="One of 19 values")
    category: str | None = Field(description="One of 32 values")
    exchange: str | None = Field(description="Short venue code, e.g. PCX, NMS, LSE")
    region: str | None = Field(
        description="Venue region, joined from etf_exchange. 'US' is the first sort key")
    currency: str | None = Field(
        description="The listing currency as the source spells it. Quote it verbatim; "
                    "it is what the prices are denominated in, so a cross-listed fund "
                    "shown without it invites comparing USD and EUR figures directly")
    delisted: bool | None = Field(
        description="Null means the source does not say, which counts as live")
    best_score: float = Field(
        description="ts_rank_cd against the query. Comparable WITHIN one result set only, "
                    "and NOT the sort key -- venue, listing shape and ticker shape all "
                    "outrank it")
    listings: int = Field(
        default=1,
        description="How many venues list this same fund. 1 means this is the only one")
    other_symbols: list[str] = Field(
        default_factory=list,
        description="The other symbols for the same fund, when listings > 1. Cross-"
                    "listings are collapsed so one fund occupies one row")
    fetch_tool: str = Field(
        default="fetch_etf_series",
        description="The tool that fetches this fund's price history. It returns a "
                    "cache_id for plot_series and deliberately not the observations")


class ETFHits(ETFOutcome):
    """Three different counts, because conflating them is the mistake this invites.

    A fund can list on many venues under different tickers. The rows returned are one per
    fund *per venue region* -- a US listing and a European listing of the same fund are
    both useful answers, with different tickers and currencies, so they are not merged.
    Measured on BlackRock's funds: **2,217 funds, 4,997 listings, 33 exchanges**. Three
    questions, three answers, and quoting one for another is the mistake this envelope
    exists to prevent.

    The row count itself -- 2,474 for that search, one per fund per region -- is
    **deliberately not returned**. It was, twice, first as `total` and then as
    `rows_available`, and both times a model reported it as the listing count: the data
    was right and the label lost. It could not even be used for paging, because
    `search_etf` takes no offset. `has_more` carries what a caller actually needs from
    it without carrying a magnitude that can be mistaken for an answer.
    """

    funds: list[ETFFund] = Field(default_factory=list)
    distinct_funds: int = Field(
        default=0,
        description="Actual distinct funds matched, collapsing every cross-listing "
                    "worldwide. **This is the number to quote when asked how many funds "
                    "there are.**")
    total_listings: int = Field(
        default=0,
        description="Exchange listings matched, one per ticker. **This is the number to "
                    "quote when asked how many listings there are.** Always >= "
                    "distinct_funds, because a fund can list on many venues")
    exchanges: int = Field(
        default=0,
        description="Distinct VENUES the matched listings sit on. **This is the number "
                    "to quote when asked how many exchanges.** Measured on BlackRock: "
                    "2,217 funds, 4,997 listings, 33 exchanges -- three different "
                    "questions with three different answers")
    by_exchange: list[ETFFacet] = Field(
        default_factory=list,
        description="Listings per venue, over EVERY match rather than the returned page. "
                    "Use this for any 'which exchanges' or 'how many on X' question: "
                    "counting the rows in `funds` answers a question about the page, "
                    "which is at most `limit` of `total_listings` and will be wrong. "
                    "These sum to total_listings")
    by_region: list[ETFFacet] = Field(
        default_factory=list,
        description="Listings per region, over every match. Also sums to total_listings")
    has_more: bool = Field(
        default=False,
        description="True when the search matched more than `limit` could return. Raise "
                    "`limit` to see them. Deliberately a flag and not a number: every "
                    "magnitude this envelope carries is a count of something a person "
                    "might ask about, and an extra one kept being quoted as the answer")
    limit: int = Field(default=10)


class ETFFamily(BaseModel):
    label: str = Field(description="What to show and what a caller should pass: the brand "
                                   "where one is seeded, otherwise the family name")
    family: str = Field(description="The canonical value stored on every fund")
    funds: int
    us_funds: int = Field(description="How many of them list on a US venue")


class ETFFamilies(ETFOutcome):
    """The family vocabulary. The one place family *size* orders anything."""

    families: list[ETFFamily] = Field(default_factory=list)
    total: int = Field(default=0, description="Families in the catalogue, before the limit")
    limit: int = Field(default=40)


class ETFFacet(BaseModel):
    value: str
    funds: int


class ETFFacets(ETFOutcome):
    """`describe_etf`: what can be filtered on, and how much each value holds."""

    facet: str = Field(description="Which vocabulary this is")
    values: list[ETFFacet] = Field(default_factory=list)
    total: int = Field(default=0)
    exhaustive: bool = Field(
        default=True,
        description="False only for family, where the tail is truncated")
