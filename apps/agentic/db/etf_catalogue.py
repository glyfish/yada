"""
Build the ETF catalogue in Postgres from the `financedatabase` package.

Replaces the Chroma `.db/etf` collection, which costs 1.3 GB for rows that measure 39 MB
as relations, and which answers an exact-ticker lookup through a vectorstore `get()`.

One pass, one transaction, delete-then-insert -- the same shape as
`fred_catalogue.build()`. That is correct here for the reason it is correct there: the
source is a single static table read in full, so a partial load has no meaning. It is
*not* the pattern `fred_discovery.py` uses, and the difference is worth keeping straight:
a paced crawl over 1,100 HTTP requests must never delete, because an interrupted run has
to leave the catalogue larger rather than emptier. Nothing here is paced and nothing here
can be interrupted halfway through a source.

Three things are derived rather than copied, because no query over the source could
reconstruct them:

``etf_exchange``
    `exchange` is a short venue code and cannot answer "US funds" on its own. The seed in
    `etf_seeds.py` resolves every code the data uses to a MIC, a country and a region.

``etf_family.funds`` / ``us_funds``
    Rebuilt in the same transaction as the rows they count, so they cannot go stale. The
    US count needs the exchange seed, which is why families are written after exchanges.

``etf_family.brand``
    Hand-seeded. `iShares` appears zero times in the `family` column and thousands of
    times in fund names, so `family = 'iShares'` matches nothing without an alias -- and
    deriving the alias from the dominant leading token mangles multi-word brands. See
    `etf_seeds.py`.

Every value is written as SQL `NULL` rather than the string `"N/A"`. The source has no
literal `"N/A"` values; that special-casing exists in the Chroma path because the
vectorstore cannot hold a null, and it goes away with it.
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version
from typing import Any

from sqlalchemy import MetaData, create_engine, delete, func, select
from sqlalchemy.engine import Engine

from apps.agentic.db.etf_seeds import EXCHANGES, FAMILY_BRANDS
from apps.core.environment import db_url as environment_db_url

from lib.logger import get_logger

logger = get_logger("YADA")

#: The one `asset_class` this loader writes. The table admits `fund`, `index` and
#: `moneymarket` -- the other three `financedatabase` collections whose columns fit
#: inside this shape -- without a migration, which is why the column exists. None of
#: them is loaded yet: each needs its own ordering and filter vocabulary.
ASSET_CLASS = "etf"

#: Source column -> table column. `name` and `summary` carry the text that the generated
#: tsvector weights A and D; the rest are filters.
_COLUMNS = ("name", "family", "category_group", "category",
            "exchange", "mic", "currency", "isin", "summary")

_BATCH = 5_000


def package_version() -> str:
    """The installed `financedatabase` version, or `"unknown"`.

    Recorded in `etf_load` so `status` can compare what is loaded against what is
    installed without re-reading 32,270 rows.
    """
    try:
        return version("financedatabase")
    except PackageNotFoundError:          # pragma: no cover -- not installed
        return "unknown"


def _clean(value: Any) -> Any:
    """A source cell as SQL wants it: NULL for anything absent or blank."""
    if value is None:
        return None
    # Avoid importing pandas for an isna check the loader makes 290,000 times.
    if isinstance(value, float) and value != value:        # NaN
        return None
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return value


def read_source() -> list[dict[str, Any]]:
    """Every ETF row from the package, as table-shaped dicts.

    All 32,270, **including the 8 whose `name` is null.** Skipping them is why the Chroma
    collection holds 32,262: a fund with no name is still a fund with a ticker, and
    dropping it makes an exact-symbol lookup fail for no reason the caller can see.
    """
    import financedatabase as fd

    frame = fd.ETFs().select()
    rows: list[dict[str, Any]] = []
    for symbol, record in zip(frame.index, frame.to_dict("records")):
        symbol = _clean(symbol)
        if symbol is None:
            continue
        row: dict[str, Any] = {"symbol": str(symbol), "asset_class": ASSET_CLASS}
        for column in _COLUMNS:
            row[column] = _clean(record.get(column))
        delisted = _clean(record.get("delisted"))
        # Nullable on purpose: the three collections that share this shape do not carry
        # the column, and a default of false would assert they are all listed.
        row["delisted"] = None if delisted is None else bool(delisted)
        rows.append(row)
    return rows


def family_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`etf_family`, counted from the rows being written and the exchange seed."""
    us_codes = {code for code, venue in EXCHANGES.items() if venue["region"] == "US"}
    counts: dict[str, dict[str, int]] = {}
    for row in rows:
        family = row["family"]
        if family is None:
            continue
        entry = counts.setdefault(family, {"funds": 0, "us_funds": 0})
        entry["funds"] += 1
        if row["exchange"] in us_codes:
            entry["us_funds"] += 1
    return [
        {"family": family, "brand": FAMILY_BRANDS.get(family), **entry}
        for family, entry in sorted(counts.items())
    ]


def exchange_rows() -> list[dict[str, Any]]:
    return [{"exchange": code, **venue} for code, venue in sorted(EXCHANGES.items())]


def _engine(url: str | None = None) -> Engine:
    return create_engine(url or environment_db_url(), pool_pre_ping=True)


def build(url: str | None = None) -> dict[str, int]:
    """
    Rebuild the catalogue. One transaction, replacing everything of this asset class.

    Scoped to `asset_class` rather than truncating `security`: the table is shared by
    design, so a loader that cleared the whole thing would delete another class's rows
    the first time two are loaded. Nothing else is scoped -- `etf_exchange` and
    `etf_family` describe this class alone today, and widening them is the job of
    whichever load adds the next one.
    """
    rows = read_source()
    if not rows:
        raise RuntimeError(
            "financedatabase returned no ETF rows. Refusing to replace the catalogue "
            "with nothing -- check the package is installed and importable.")

    exchanges = exchange_rows()
    families = family_rows(rows)
    unmapped = sorted({r["exchange"] for r in rows if r["exchange"]} - set(EXCHANGES))
    if unmapped:
        # Loud, not fatal: an unmapped venue means those funds have no country or region
        # and silently drop out of every region-filtered search.
        logger.warning(
            f"ETF catalogue: {len(unmapped)} exchange code(s) absent from the seed and "
            f"therefore unfilterable by region: {unmapped}")

    engine = _engine(url)
    metadata = MetaData()
    metadata.reflect(bind=engine,
                     only=["security", "etf_exchange", "etf_family", "etf_load"])
    t_security = metadata.tables["security"]
    t_exchange = metadata.tables["etf_exchange"]
    t_family = metadata.tables["etf_family"]
    t_load = metadata.tables["etf_load"]

    delisted = sum(1 for r in rows if r["delisted"])

    with engine.begin() as conn:
        conn.execute(delete(t_security).where(t_security.c.asset_class == ASSET_CLASS))
        conn.execute(delete(t_exchange))
        conn.execute(delete(t_family))
        conn.execute(delete(t_load).where(t_load.c.source == ASSET_CLASS))

        for start in range(0, len(rows), _BATCH):
            conn.execute(t_security.insert(), rows[start:start + _BATCH])
        if exchanges:
            conn.execute(t_exchange.insert(), exchanges)
        for start in range(0, len(families), _BATCH):
            conn.execute(t_family.insert(), families[start:start + _BATCH])
        conn.execute(t_load.insert(), {
            "source": ASSET_CLASS,
            "package_version": package_version(),
            "fund_count": len(rows),
            "delisted_count": delisted,
        })

    # Counted from the rows, not summed from `etf_family`: 319 US funds have no family
    # at all, so the family sum reports 6,575 where the catalogue holds 6,894. Both are
    # right about what they measure, and only one of them answers "how many US funds".
    us_codes = {code for code, venue in EXCHANGES.items() if venue["region"] == "US"}
    us_funds = sum(1 for r in rows if r["exchange"] in us_codes)
    logger.info(
        f"ETF catalogue: {len(rows):,} funds, {delisted:,} delisted, "
        f"{len(families):,} families, {len(exchanges)} venues, {us_funds:,} US-listed "
        f"(financedatabase {package_version()})")
    return {
        "funds": len(rows),
        "delisted": delisted,
        "families": len(families),
        "exchanges": len(exchanges),
        "us_funds": us_funds,
        "unmapped_exchanges": len(unmapped),
    }


def status(url: str | None = None) -> dict[str, Any]:
    """What is loaded, against what is installed. No source read beyond the version."""
    engine = _engine(url)
    metadata = MetaData()
    metadata.reflect(bind=engine,
                     only=["security", "etf_exchange", "etf_family", "etf_load"])
    t_security = metadata.tables["security"]
    t_load = metadata.tables["etf_load"]

    t_exchange = metadata.tables["etf_exchange"]
    t_family = metadata.tables["etf_family"]

    installed = package_version()
    with engine.connect() as conn:
        loaded = conn.execute(
            select(t_load).where(t_load.c.source == ASSET_CLASS)).mappings().first()
        rows = conn.execute(
            select(func.count()).select_from(t_security)
            .where(t_security.c.asset_class == ASSET_CLASS)).scalar_one()
        venues = conn.execute(select(func.count()).select_from(t_exchange)).scalar_one()
        families = conn.execute(select(func.count()).select_from(t_family)).scalar_one()
        # The count the loader recorded against the rows actually present: they disagree
        # only if something wrote to the table outside build(), which is worth seeing.
        delisted = conn.execute(
            select(func.count()).select_from(t_security)
            .where(t_security.c.asset_class == ASSET_CLASS,
                   t_security.c.delisted.is_(True))).scalar_one()

    return {
        "installed_version": installed,
        "loaded_version": loaded["package_version"] if loaded else None,
        "loaded_at": loaded["loaded_at"] if loaded else None,
        "fund_count_recorded": loaded["fund_count"] if loaded else 0,
        "rows_present": rows,
        "delisted_present": delisted,
        "venues": venues,
        "families": families,
        "loaded": loaded is not None,
        "stale": bool(loaded) and loaded["package_version"] != installed,
        "reconciles": bool(loaded) and loaded["fund_count"] == rows,
    }
