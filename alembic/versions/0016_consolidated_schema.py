"""The schema as it is, consolidated

This replaces a fifteen-revision chain that no database ever ran with data in it. That
chain built 29 tables, 8 views and 4 schemas, and exactly **two** of those tables
survived to its head: `time_series_cache` and `time_series_reports`. Everything else it
created, a later revision destroyed — `price_series` and the whole trading domain (26
tables, 8 union views, the `trading`/`backtest`/`paper`/`live` schemas) came from the
alef refactor and were never written to; two vocabulary tables added by 0002/0003 were
dropped by 0004; two columns added by 0007 were removed by 0012. A fresh deploy executed
roughly forty relation creations to arrive at thirteen tables.

So this is a snapshot, not a narrative. It is the output of `pg_dump --schema-only` taken
at the old head and verified to reproduce that schema exactly — the comparison was a
dump-to-dump diff against a database built by the old chain, which is the only check that
actually proves a consolidation faithful. The superseded revisions and the reasoning in
their docstrings remain in git history.

Raw DDL rather than `op.create_table` calls, deliberately. Hand-consolidating 13 tables,
25 indexes and 27 constraints across fifteen revisions is precisely where a dropped index
or a wrong `ON DELETE` hides, and such an error stays invisible until something in
production depends on it. Generated `tsvector` columns and GIN indexes make the hand-
written form longer and more fragile still. A squashed baseline is allowed to be a
transcript.

**An existing database does not need rebuilding.** The schema this produces is identical
to the old head's, so a database already at the old `0015` is structurally correct and
only its `alembic_version` row is stale: `alembic stamp` rewrites it and touches no data.
That matters here — `yada_dev` holds 854,318 `fred_series` rows from a paced 1,100-request
crawl and 58,227 LLM-derived subcategories.

**Numbered `0016`, not `0001`, and that is the point.** `yada` still sits on the OLD
`0001`, which created the trading domain. Had this baseline reused `0001`, prod's version
string would have *matched* head and `alembic upgrade head` would have reported success
while doing nothing — leaving prod with the trading domain and missing the ten agentic
tables that 0002-0013 added, with `verify_database` satisfied because the revisions agree.
A half-built schema that passes its own startup check is the worst available outcome.

At `0016` nothing can collide: no database was ever stamped past 0015, so any stale
version string fails to resolve and says so. Prod gets dropped and rebuilt from this
baseline at deploy, which is the agreed plan, not stamped forward. Later revisions
continue at 0017.
"""

from alembic import op

revision = "0016"
down_revision = None
branch_labels = None
depends_on = None

SCHEMA = """
    CREATE TABLE public.app_user (
        user_id uuid DEFAULT gen_random_uuid() NOT NULL,
        name text NOT NULL,
        token_sha256 text NOT NULL,
        created_at timestamp with time zone DEFAULT now() NOT NULL,
        disabled_at timestamp with time zone
    );
    CREATE TABLE public.document_vocabulary_combination (
        store text NOT NULL,
        field_values jsonb NOT NULL,
        chunks integer NOT NULL,
        documents integer NOT NULL,
        CONSTRAINT ck_document_vocabulary_combination_chunks CHECK ((chunks > 0)),
        CONSTRAINT ck_document_vocabulary_combination_documents CHECK ((documents > 0))
    );
    CREATE TABLE public.document_vocabulary_scan (
        store text NOT NULL,
        collection text NOT NULL,
        chunks integer NOT NULL,
        built_at timestamp with time zone DEFAULT now() NOT NULL
    );
    CREATE TABLE public.fred_category (
        category_id integer NOT NULL,
        category_name text NOT NULL,
        category_path text,
        parent_id integer,
        walked_at timestamp with time zone
    );
    CREATE SEQUENCE public.fred_category_category_id_seq
        AS integer
        START WITH 1
        INCREMENT BY 1
        NO MINVALUE
        NO MAXVALUE
        CACHE 1;
    ALTER SEQUENCE public.fred_category_category_id_seq OWNED BY public.fred_category.category_id;
    CREATE TABLE public.fred_category_scan (
        category_id integer NOT NULL,
        api_series_count integer,
        fetched_series_count integer,
        pages integer DEFAULT 0 NOT NULL,
        status text DEFAULT 'pending'::text NOT NULL,
        error text,
        started_at timestamp with time zone,
        finished_at timestamp with time zone,
        CONSTRAINT ck_fred_category_scan_status CHECK ((status = ANY (ARRAY['pending'::text, 'ok'::text, 'incomplete'::text, 'error'::text])))
    );
    CREATE SEQUENCE public.fred_category_scan_category_id_seq
        AS integer
        START WITH 1
        INCREMENT BY 1
        NO MINVALUE
        NO MAXVALUE
        CACHE 1;
    ALTER SEQUENCE public.fred_category_scan_category_id_seq OWNED BY public.fred_category_scan.category_id;
    CREATE TABLE public.fred_frequency_class (
        frequency_class text NOT NULL,
        period_days integer NOT NULL,
        p95_observation_end date,
        currency_cutoff date,
        series_count integer DEFAULT 0 NOT NULL,
        built_at timestamp with time zone DEFAULT now() NOT NULL
    );
    CREATE TABLE public.fred_series (
        series_id text NOT NULL,
        series_title text NOT NULL,
        units text,
        frequency text,
        frequency_class text,
        seasonal_adjustment text,
        observation_start date,
        observation_end date,
        last_updated timestamp with time zone,
        popularity integer,
        currently_relevant boolean DEFAULT false NOT NULL,
        title_tsv tsvector GENERATED ALWAYS AS (to_tsvector('english'::regconfig, series_title)) STORED,
        notes text
    );
    CREATE TABLE public.fred_series_category (
        series_id text NOT NULL,
        category_id integer NOT NULL
    );
    CREATE TABLE public.fred_series_subcategory (
        series_id text NOT NULL,
        subcategory_id bigint NOT NULL
    );
    CREATE TABLE public.fred_subcategory (
        subcategory_id bigint NOT NULL,
        category_id integer NOT NULL,
        parent_subcategory_id bigint,
        depth integer NOT NULL,
        name text NOT NULL,
        concepts text,
        series_count integer DEFAULT 0 NOT NULL,
        is_leaf boolean DEFAULT true NOT NULL,
        centroid real[],
        prompt_version text NOT NULL,
        embed_model text NOT NULL,
        built_at timestamp with time zone DEFAULT now() NOT NULL,
        emptied_at timestamp with time zone,
        name_tsv tsvector GENERATED ALWAYS AS (to_tsvector('english'::regconfig, ((name || ' '::text) || COALESCE(concepts, ''::text)))) STORED,
        split_version text,
        CONSTRAINT ck_fred_subcategory_depth CHECK ((depth >= 1))
    );
    CREATE TABLE public.fred_subcategory_build (
        category_id integer NOT NULL,
        status text DEFAULT 'pending'::text NOT NULL,
        series_count integer,
        leaves integer,
        nodes integer,
        max_leaf_size integer,
        prompt_version text,
        embed_model text,
        llm_calls integer,
        cost_usd numeric(10,5),
        error text,
        started_at timestamp with time zone,
        finished_at timestamp with time zone,
        naming_failures integer DEFAULT 0,
        split_version text,
        CONSTRAINT ck_fred_subcategory_build_status CHECK ((status = ANY (ARRAY['pending'::text, 'ok'::text, 'over_cap'::text, 'error'::text, 'skipped'::text])))
    );
    CREATE SEQUENCE public.fred_subcategory_subcategory_id_seq
        START WITH 1
        INCREMENT BY 1
        NO MINVALUE
        NO MAXVALUE
        CACHE 1;
    ALTER SEQUENCE public.fred_subcategory_subcategory_id_seq OWNED BY public.fred_subcategory.subcategory_id;
    CREATE TABLE public.time_series_cache (
        cache_id uuid DEFAULT gen_random_uuid() NOT NULL,
        source text NOT NULL,
        native_id text NOT NULL,
        title text NOT NULL,
        frequency text NOT NULL,
        metadata jsonb DEFAULT '{}'::jsonb NOT NULL,
        observations jsonb NOT NULL,
        created_at timestamp with time zone DEFAULT now() NOT NULL,
        updated_at timestamp with time zone DEFAULT now() NOT NULL,
        expires_at timestamp with time zone NOT NULL,
        observation_start date,
        observation_end date,
        ttl_days integer
    );
    CREATE TABLE public.time_series_reports (
        report_id uuid DEFAULT gen_random_uuid() NOT NULL,
        report_title text NOT NULL,
        report_description text DEFAULT ''::text NOT NULL,
        time_series_info jsonb DEFAULT '[]'::jsonb NOT NULL,
        metadata jsonb DEFAULT '{}'::jsonb NOT NULL,
        time_range_from date NOT NULL,
        time_range_to date,
        created_at timestamp with time zone DEFAULT now() NOT NULL,
        updated_at timestamp with time zone DEFAULT now() NOT NULL,
        created_by uuid
    );
    ALTER TABLE ONLY public.fred_category ALTER COLUMN category_id SET DEFAULT nextval('public.fred_category_category_id_seq'::regclass);
    ALTER TABLE ONLY public.fred_category_scan ALTER COLUMN category_id SET DEFAULT nextval('public.fred_category_scan_category_id_seq'::regclass);
    ALTER TABLE ONLY public.fred_subcategory ALTER COLUMN subcategory_id SET DEFAULT nextval('public.fred_subcategory_subcategory_id_seq'::regclass);
    ALTER TABLE ONLY public.app_user
        ADD CONSTRAINT app_user_pkey PRIMARY KEY (user_id);
    ALTER TABLE ONLY public.document_vocabulary_combination
        ADD CONSTRAINT document_vocabulary_combination_pkey PRIMARY KEY (store, field_values);
    ALTER TABLE ONLY public.document_vocabulary_scan
        ADD CONSTRAINT document_vocabulary_scan_pkey PRIMARY KEY (store);
    ALTER TABLE ONLY public.fred_category
        ADD CONSTRAINT fred_category_pkey PRIMARY KEY (category_id);
    ALTER TABLE ONLY public.fred_category_scan
        ADD CONSTRAINT fred_category_scan_pkey PRIMARY KEY (category_id);
    ALTER TABLE ONLY public.fred_frequency_class
        ADD CONSTRAINT fred_frequency_class_pkey PRIMARY KEY (frequency_class);
    ALTER TABLE ONLY public.fred_series
        ADD CONSTRAINT fred_series_pkey PRIMARY KEY (series_id);
    ALTER TABLE ONLY public.fred_series_subcategory
        ADD CONSTRAINT fred_series_subcategory_pkey PRIMARY KEY (series_id, subcategory_id);
    ALTER TABLE ONLY public.fred_subcategory_build
        ADD CONSTRAINT fred_subcategory_build_pkey PRIMARY KEY (category_id);
    ALTER TABLE ONLY public.fred_subcategory
        ADD CONSTRAINT fred_subcategory_pkey PRIMARY KEY (subcategory_id);
    ALTER TABLE ONLY public.fred_series_category
        ADD CONSTRAINT pk_fred_series_category PRIMARY KEY (series_id, category_id);
    ALTER TABLE ONLY public.time_series_cache
        ADD CONSTRAINT time_series_cache_pkey PRIMARY KEY (cache_id);
    ALTER TABLE ONLY public.time_series_reports
        ADD CONSTRAINT time_series_reports_pkey PRIMARY KEY (report_id);
    ALTER TABLE ONLY public.app_user
        ADD CONSTRAINT uq_app_user_name UNIQUE (name);
    ALTER TABLE ONLY public.app_user
        ADD CONSTRAINT uq_app_user_token UNIQUE (token_sha256);
    ALTER TABLE ONLY public.time_series_cache
        ADD CONSTRAINT uq_tsc_source_native_frequency UNIQUE (source, native_id, frequency);
    CREATE INDEX idx_fred_series_current ON public.fred_series USING btree (currently_relevant) WHERE currently_relevant;
    CREATE INDEX idx_fred_series_freq_start ON public.fred_series USING btree (frequency_class, observation_start);
    CREATE INDEX idx_fred_series_seasonal ON public.fred_series USING btree (seasonal_adjustment);
    CREATE INDEX idx_fred_series_start ON public.fred_series USING btree (observation_start);
    CREATE INDEX idx_fred_series_title_tsv ON public.fred_series USING gin (title_tsv);
    CREATE INDEX idx_fred_series_units ON public.fred_series USING btree (units);
    CREATE INDEX idx_fsc_category ON public.fred_series_category USING btree (category_id);
    CREATE INDEX idx_tsc_expires_at ON public.time_series_cache USING btree (expires_at);
    CREATE INDEX idx_tsc_frequency ON public.time_series_cache USING btree (frequency);
    CREATE INDEX idx_tsc_metadata_gin ON public.time_series_cache USING gin (metadata);
    CREATE INDEX idx_tsc_native_id ON public.time_series_cache USING btree (native_id);
    CREATE INDEX idx_tsc_source ON public.time_series_cache USING btree (source);
    CREATE INDEX idx_tsr_metadata_gin ON public.time_series_reports USING gin (metadata);
    CREATE INDEX idx_tsr_owner_title ON public.time_series_reports USING btree (created_by, report_title);
    CREATE INDEX idx_tsr_time_series_info_gin ON public.time_series_reports USING gin (time_series_info);
    CREATE INDEX ix_document_vocabulary_combination_values ON public.document_vocabulary_combination USING gin (field_values);
    CREATE INDEX ix_fred_category_parent ON public.fred_category USING btree (parent_id);
    CREATE INDEX ix_fred_category_scan_status ON public.fred_category_scan USING btree (status);
    CREATE INDEX ix_fred_category_unwalked ON public.fred_category USING btree (category_id) WHERE (walked_at IS NULL);
    CREATE INDEX ix_fred_series_subcategory_sub ON public.fred_series_subcategory USING btree (subcategory_id);
    CREATE INDEX ix_fred_subcategory_build_status ON public.fred_subcategory_build USING btree (status);
    CREATE INDEX ix_fred_subcategory_category ON public.fred_subcategory USING btree (category_id);
    CREATE INDEX ix_fred_subcategory_leaf ON public.fred_subcategory USING btree (category_id, series_count) WHERE (is_leaf AND (emptied_at IS NULL));
    CREATE INDEX ix_fred_subcategory_parent ON public.fred_subcategory USING btree (parent_subcategory_id);
    CREATE INDEX ix_fred_subcategory_tsv ON public.fred_subcategory USING gin (name_tsv);
    ALTER TABLE ONLY public.time_series_reports
        ADD CONSTRAINT fk_tsr_created_by FOREIGN KEY (created_by) REFERENCES public.app_user(user_id) ON DELETE RESTRICT;
    ALTER TABLE ONLY public.fred_series_category
        ADD CONSTRAINT fred_series_category_category_id_fkey FOREIGN KEY (category_id) REFERENCES public.fred_category(category_id) ON DELETE CASCADE;
    ALTER TABLE ONLY public.fred_series_category
        ADD CONSTRAINT fred_series_category_series_id_fkey FOREIGN KEY (series_id) REFERENCES public.fred_series(series_id) ON DELETE CASCADE;
    ALTER TABLE ONLY public.fred_series_subcategory
        ADD CONSTRAINT fred_series_subcategory_series_id_fkey FOREIGN KEY (series_id) REFERENCES public.fred_series(series_id) ON DELETE CASCADE;
    ALTER TABLE ONLY public.fred_series_subcategory
        ADD CONSTRAINT fred_series_subcategory_subcategory_id_fkey FOREIGN KEY (subcategory_id) REFERENCES public.fred_subcategory(subcategory_id) ON DELETE CASCADE;
    ALTER TABLE ONLY public.fred_subcategory_build
        ADD CONSTRAINT fred_subcategory_build_category_id_fkey FOREIGN KEY (category_id) REFERENCES public.fred_category(category_id) ON DELETE CASCADE;
    ALTER TABLE ONLY public.fred_subcategory
        ADD CONSTRAINT fred_subcategory_category_id_fkey FOREIGN KEY (category_id) REFERENCES public.fred_category(category_id) ON DELETE CASCADE;
    ALTER TABLE ONLY public.fred_subcategory
        ADD CONSTRAINT fred_subcategory_parent_subcategory_id_fkey FOREIGN KEY (parent_subcategory_id) REFERENCES public.fred_subcategory(subcategory_id) ON DELETE CASCADE;
"""


def upgrade() -> None:
    op.execute(SCHEMA)


#: Every table this revision creates, for the downgrade. Not `DROP SCHEMA public CASCADE`:
#: that also takes `alembic_version`, and alembic writes the new version to it the moment
#: this returns -- which fails with `UndefinedTable` and rolls the whole downgrade back.
#: Measured, not reasoned about: the schema-drop form was written first and did exactly
#: that. Dropping the tables by name leaves alembic's own bookkeeping alone, and CASCADE
#: carries the indexes, constraints and the three table-owned sequences with them.
TABLES = (
    "app_user",
    "document_vocabulary_combination",
    "document_vocabulary_scan",
    "fred_category",
    "fred_category_scan",
    "fred_frequency_class",
    "fred_series",
    "fred_series_category",
    "fred_series_subcategory",
    "fred_subcategory",
    "fred_subcategory_build",
    "time_series_cache",
    "time_series_reports",
)


def downgrade() -> None:
    for table in TABLES:
        op.execute(f"DROP TABLE IF EXISTS public.{table} CASCADE")
