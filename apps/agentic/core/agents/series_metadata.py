from __future__ import annotations

import sqlalchemy as sa

from apps.core.environment import db_url
from lib.logger import get_logger

logger = get_logger("YADA")

# The catalogue fields lifted into a cached series' metadata, per source. These are
# the fields `metadata_filter` builds WHERE clauses against, so a cached series can be
# filtered by the same vocabulary a search uses.
#
# BOTH sources now read Postgres. ETF went through `FinanceDatabaseLoader.vectorstore`
# until the `security` table landed -- a 1.3 GB Chroma store answering an exact-ticker
# lookup through a vector index, for rows that measure 39 MB as relations.
_ETF_FIELDS = ("family", "category_group", "category", "exchange")

#: FRED is read from Postgres, not from a document store. It used to go through
#: FREDChromaDocumentLoader, which was built from the YAML dump in clients/fred/ --
#: meida's superseded catalogue, which deliberately skipped States, Federal Reserve
#: Districts and Freddie Mac Regions. Measured over a 120-series sample before this
#: changed: 42% of non-regional series enriched, 0% of regional ones, 15% overall. The
#: other 85% got {}, which is a legal return, so nothing ever reported it.
_FRED_FIELDS = ("category_name", "category_path", "seasonal_adjustment", "frequency")

_engine = None


def _fred_engine():
    global _engine
    if _engine is None:
        _engine = sa.create_engine(db_url(), pool_pre_ping=True)
    return _engine


def _fred_catalog(series_id: str) -> dict:
    """The shallowest category a series belongs to, plus its own frequency and adjustment.

    Shallowest because a series sits in every category it belongs to and the shortest
    path is the most general -- the same tie-break search_fred uses for provenance.
    """
    with _fred_engine().connect() as conn:
        row = conn.execute(sa.text("""
            SELECT c.category_name, c.category_path,
                   s.seasonal_adjustment, s.frequency
              FROM fred_series s
              JOIN fred_series_category sc USING (series_id)
              JOIN fred_category c ON c.category_id = sc.category_id
             WHERE s.series_id = :sid
             ORDER BY length(c.category_path)
             LIMIT 1"""), {"sid": series_id}).fetchone()
    if row is None:
        return {}
    return {f: [str(v)] for f, v in zip(_FRED_FIELDS, row)
            if v not in (None, "", "N/A")}

def _etf_catalog(symbol: str) -> dict:
    """The fund's own row. A primary-key lookup, where this was a vector-store scan."""
    with _fred_engine().connect() as conn:
        row = conn.execute(sa.text("""
            SELECT family, category_group, category, exchange
              FROM security
             WHERE asset_class = 'etf' AND symbol = :sym"""), {"sym": symbol}).fetchone()
    if row is None:
        return {}
    return {f: [str(v)] for f, v in zip(_ETF_FIELDS, row)
            if v not in (None, "", "N/A")}


def catalog_metadata(source: str, native_id: str) -> dict:
    """
    Look up a series' catalog metadata in the ETF/FRED document store and return it as a
    source-keyed dict of field -> [value] lists, e.g.
        {"etf": {"family": ["VanEck"], "category_group": ["Fixed Income"], ...}}

    Single-element lists so it merges uniformly with a report's aggregated metadata
    (see merge_source_metadata). Returns {} when the source is unknown or no catalog row
    matches — enrichment is best-effort.
    """
    source = source.strip().lower()
    if source == "fred":
        try:
            fields = _fred_catalog(native_id)
        except Exception as exc:
            logger.warning(f"catalog_metadata: FRED lookup failed for {native_id}: {exc}")
            return {}
        return {"fred": fields} if fields else {}

    if source != "etf":
        return {}
    try:
        fields = _etf_catalog(native_id)
    except Exception as exc:
        logger.warning(f"catalog_metadata: ETF lookup failed for {native_id}: {exc}")
        return {}
    if not fields:
        # COUNTED, not silent. This function returns {} on every failure by design, so a
        # dead store and a ticker the catalogue has never heard of are indistinguishable
        # to the caller -- the exact shape that hid FRED's 15% enrichment rate for
        # months. A miss is legitimate (the catalogue ships 32,270 funds and the provider
        # prices more than that), but it should be visible when it becomes common.
        logger.info(f"catalog_metadata: no catalogue row for etf:{native_id}")
    return {"etf": fields} if fields else {}


def merge_source_metadata(dicts: list[dict]) -> dict:
    """
    Merge several source-keyed metadata dicts into one, unioning each field's value list
    (deduped, order preserved). Used to aggregate a report's series metadata so the report
    can be filtered by the same source-keyed containment as a single cached series.
    """
    merged: dict = {}
    for d in dicts:
        for source, fields in (d or {}).items():
            dst = merged.setdefault(source, {})
            for field, values in (fields or {}).items():
                bucket = dst.setdefault(field, [])
                for v in values:
                    if v not in bucket:
                        bucket.append(v)
    return merged


#: The one top-level key in a report's `metadata` that is NOT derived from its series.
#: Everything else in that column is rebuilt from the member series on every write, so
#: this is the only thing there that has to be carried forward rather than recomputed.
#: Reserved: no cache source may be called this, and `report_metadata_from_series`
#: refuses one rather than letting the two meanings share a key.
USER_METADATA_KEY = "user"


def user_metadata_of(metadata) -> dict:
    """The authored block of a report's metadata, or {}."""
    block = (metadata or {}).get(USER_METADATA_KEY)
    return dict(block) if isinstance(block, dict) else {}


def user_metadata_block(tags=None, note: str = "") -> dict:
    """Normalize authored report metadata into the stored shape.

    Values are ALWAYS lists, single ones included. `@>` is exact and shape-sensitive --
    a stored `{"tags": "energy"}` is not matched by `{"tags": ["energy"]}` -- so a
    scalar would need a different predicate than a list, per key, decided by whatever
    the caller happened to send. One shape means one predicate, and it matches the
    convention the catalog fields already use.

    Tags are stripped, casefolded and deduped because `@>` is case-sensitive, so
    "Energy" and "energy" would otherwise be two tags that look like one. The note
    keeps its own casing: nothing matches it exactly.

    A tag is also SPLIT on commas, so one can never contain one. Two reasons, and the
    second is why it is enforced here rather than at a caller. A model that means two
    tags reaches for `["oil, gas"]` as readily as `["oil", "gas"]`, and storing the
    first as a single label makes it unfindable under either word. And the report
    manager's form renders tags as one comma-separated field, which can only round-trip
    a list whose members hold no commas: stored `["oil, gas"]` comes back as
    `["oil", "gas"]`, so merely SELECTING that report marked the form dirty and saving
    it silently split the tag. Making the stored shape comma-free is what makes that
    field lossless, so the invariant belongs with the normalizer every writer shares.
    """
    block: dict[str, list[str]] = {}
    tidy: list[str] = []
    for tag in tags or []:
        for part in str(tag).split(","):
            value = part.strip().casefold()
            if value and value not in tidy:
                tidy.append(value)
    if tidy:
        block["tags"] = tidy
    text = str(note or "").strip()
    if text:
        block["note"] = [text]
    return block


def report_metadata_from_series(time_series_info, user: dict | None = None) -> dict:
    """
    Build a report's merged, source-keyed catalog metadata from its series. Each
    time_series_info entry carries the series' cache metadata ({units, observation_count,
    <source>: {catalog fields}}); this lifts each series' source-keyed catalog subset and
    unions them, so a report is filterable by the same containment as a single series.

    `user` is the authored block, which is NOT derived and so cannot be rebuilt here --
    it has to be handed in by a caller that knows what it was. Callers that update an
    existing report do not need to: `ReportCache._update_report_sync` reads the stored
    block and carries it forward, because asking three writers to remember is what made
    adding a series untag a report.
    """
    parts: list[dict] = []
    for entry in time_series_info or []:
        src = str(entry.get("source") or "").strip().lower()
        md = entry.get("metadata")
        if src and isinstance(md, dict) and isinstance(md.get(src), dict):
            parts.append({src: md[src]})
    merged = merge_source_metadata(parts)
    if USER_METADATA_KEY in merged:
        # A source with this name would write derived catalog fields into the authored
        # block's key, and `source_present(col, "user")` would then answer for both.
        # Refused rather than documented, so it cannot happen quietly.
        raise ValueError(
            f"A cache source may not be called {USER_METADATA_KEY!r}: that key is "
            f"reserved for user-supplied report metadata.")
    if user:
        merged[USER_METADATA_KEY] = dict(user)
    return merged
