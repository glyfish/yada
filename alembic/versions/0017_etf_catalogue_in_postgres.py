"""The ETF catalogue in Postgres, replacing a 1.3 GB Chroma store

`financedatabase` 2.4.0 ships 32,270 ETF rows on ten columns. They have lived in a Chroma
collection, which costs 1.3 GB on disk, answers an exact-ticker lookup through a
vectorstore `get()`, and returns up to 100 semantically-ranked funds for a search with no
grading step. The same rows measured **39 MB** as Postgres relations, and full-text search
over four weighted fields answers the queries anyone actually asks.

**`security`, not `etf_fund`** (O2, §5.3 of the plan). The seven `financedatabase`
collections do *not* share one shape -- Equities carries fourteen columns no other
collection has, and Cryptos and Currencies two each -- so one table over all seven would
be ~28 columns, mostly NULL. But four of them fit inside ETF's ten exactly: ETFs 32,270,
Funds 57,761, Indices 82,411 and Moneymarkets 1,225, 173,667 rows between them. An
ETF-only table would not avoid a future migration, since Equities needs its own either
way; it would only guarantee an extra one for the three that fit. So this is one table
with an `asset_class` discriminator, loaded with ETFs alone for now.

`delisted` is **nullable** for the same reason: ETFs carry it and the other three do not,
and `NOT NULL DEFAULT false` would assert of 141,000 future rows that they are listed when
the source says nothing. NULL means unknown, so the live predicate is
`delisted IS NOT TRUE`, never `NOT delisted`.

**The hyphen normalisation is not optional.** `to_tsvector('english', 'NASDAQ-100 Index')`
yields `'nasdaq'`, **`'-100'`**, `'index'` -- Postgres lexes `NASDAQ-100` as a word
followed by the *signed integer* `-100`, so a query for `100` can never match it. QQQ was
therefore absent from the candidate set for "nasdaq 100" despite its summary reading
"NASDAQ-100 Index(R)". `_etf_dehyphen` splits letter-digit hyphens before tokenising, and
the same function must be applied to the query string. It is `IMMUTABLE` so a generated
column may call it -- `unaccent()` is not, and fails as "generation expression is not
immutable", which is why non-ASCII names are left alone (3% of rows, all with ASCII
tickers).

The vector weights name > family > category > summary. Measured against name-only search,
the four-field vector roughly doubles recall -- `inverse treasury` 7 -> 33,
`dividend growth` 98 -> 315, `emerging markets small cap` 15 -> 83 -- while `setweight`
keeps an exact name match on top.

`etf_exchange` exists because `exchange` alone cannot answer "US funds". The 63-row seed
the loader writes replaces `exchange_metadata.py`, which held 50 entries, left 1,481 rows
with no country, and labelled `BTS` Slovakia and `NGM` Sweden -- both are US venues (Cboe
BZX and Nasdaq), which filed 3,020 US funds offshore including QQQ, TLT and ARKK.

`etf_family.funds`/`us_funds` are derived counts, rebuilt inside the loader's transaction
so they cannot go stale. `brand` is hand-seeded and deliberately not derived: `iShares`
appears zero times in `family` and thousands of times in fund names, and the obvious rule
-- dominant leading token at a 70% floor -- gets iShares and SPDR right then mangles
`Global X Funds` into `Global`. A wrong alias resolves a filter to the wrong issuer
silently, which is worse than no alias at all.

`etf_load` holds one row: the package version and the counts the loader reconciled, so
`status` can compare what is loaded against what is installed without re-reading 32,270
rows.
"""

from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

TABLES = ("security", "etf_exchange", "etf_family", "etf_load")

SCHEMA = r"""
-- Splits a letter-digit hyphen so `NASDAQ-100` tokenises as two searchable words rather
-- than a word and a negative integer. IMMUTABLE is what lets a generated column call it.
CREATE FUNCTION _etf_dehyphen(txt text) RETURNS text
    LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
    AS $$ SELECT regexp_replace(coalesce(txt, ''), '([A-Za-z])-([0-9])', '\1 \2', 'g') $$;

CREATE TABLE security (
    symbol          text PRIMARY KEY,
    asset_class     text NOT NULL,
    name            text,
    family          text,
    category_group  text,
    category        text,
    exchange        text,
    mic             text,
    currency        text,
    isin            text,
    summary         text,
    delisted        boolean,
    search_tsv      tsvector GENERATED ALWAYS AS (
        setweight(to_tsvector('english', _etf_dehyphen(name)),   'A') ||
        setweight(to_tsvector('english', _etf_dehyphen(family)), 'B') ||
        setweight(to_tsvector('english', coalesce(category_group, '') || ' ' ||
                                         coalesce(category, '')),  'C') ||
        setweight(to_tsvector('english', _etf_dehyphen(summary)), 'D')) STORED,
    CONSTRAINT ck_security_asset_class
        CHECK (asset_class IN ('etf', 'fund', 'index', 'moneymarket'))
);

-- asset_class leads every index: every query search_etf serves is scoped to one class.
CREATE INDEX idx_security_tsv      ON security USING gin (search_tsv);
CREATE INDEX idx_security_class    ON security (asset_class);
CREATE INDEX idx_security_family   ON security (asset_class, family);
CREATE INDEX idx_security_category ON security (asset_class, category_group, category);
CREATE INDEX idx_security_exchange ON security (asset_class, exchange);
CREATE INDEX idx_security_live     ON security (asset_class, symbol) WHERE delisted IS NOT TRUE;

CREATE TABLE etf_exchange (
    exchange text PRIMARY KEY,
    mic      text NOT NULL,
    name     text NOT NULL,
    country  text NOT NULL,
    region   text NOT NULL
);

CREATE INDEX idx_etf_exchange_region  ON etf_exchange (region);
CREATE INDEX idx_etf_exchange_country ON etf_exchange (country);

CREATE TABLE etf_family (
    family   text PRIMARY KEY,
    brand    text,
    funds    int NOT NULL,
    us_funds int NOT NULL
);

CREATE INDEX idx_etf_family_funds ON etf_family (funds DESC);
CREATE INDEX idx_etf_family_brand ON etf_family (brand) WHERE brand IS NOT NULL;

CREATE TABLE etf_load (
    source          text PRIMARY KEY,
    package_version text NOT NULL,
    fund_count      int NOT NULL,
    delisted_count  int NOT NULL,
    loaded_at       timestamptz NOT NULL DEFAULT now()
);
"""


def upgrade() -> None:
    op.execute(SCHEMA)


def downgrade() -> None:
    for table in TABLES:
        op.execute(f"DROP TABLE IF EXISTS public.{table} CASCADE")
    # After the table, because the generated column depends on it.
    op.execute("DROP FUNCTION IF EXISTS _etf_dehyphen(text)")
