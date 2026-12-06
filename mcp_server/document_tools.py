"""
The four document-store tools: search and describe, over code and over the research
library.

Two stores, two verbs, one implementation of each. The tools differ only in which
filters they publish and which metadata model they return.

Why four and not two
--------------------
A merged `search(store=...)` would admit `repo="zgomot" AND shelf="jaynes"` -- two
values that are individually real and jointly empty *by category*. Progressive
relaxation would then drop one and return the other store's documents under
`status="filters_relaxed"`, which reads as a successful widening. Split per store, that
failure is unrepresentable: every conjunction a tool can express is within one corpus,
so the worst a dropped term costs is a broader answer from the right place.

Why descriptions are generated
------------------------------
`shelf`'s five values and `authors`' 22 surnames come from the vocabulary at
registration, not from a literal in this file. A hand-maintained list is wrong the
first time a document is added, and wrong silently -- the model proposes a value that
no longer exists and the filter matches nothing. `repo` and `ext` are deliberately NOT
listed: 101 and 190 values are too many for a description that sits in the client's
context on every turn, and `describe_code` answers that question on demand.

See sefer/planning/yada-document-mcp-design.md.
"""

from __future__ import annotations

import logging
from contextvars import ContextVar
from time import perf_counter
from typing import Any, Callable

from apps.agentic.core.agents.chroma_rag_agent import ChromaRAGAgent, SearchOutcome
from apps.agentic.core.constants import GITHUB_DB_NAME, RESEARCH_LIBRARY_DB_NAME
from apps.agentic.db import vocabulary_builder
from apps.agentic.db.vocabulary import NO_EXTENSION, Vocabulary
from lib.logger import get_logger

from mcp_server.document_models import (
    CodeHits,
    CodeVocabulary,
    GithubMeta,
    Hit,
    LibraryHits,
    LibraryMeta,
    LibraryVocabulary,
    RepoMatch,
)

logger = get_logger("YADA")

#: The filters each tool publishes. A subset of what vocabulary_builder indexes:
#: `account` is indexed but
#: not published, because `repo` already accepts an account name and the server decides
#: which it is -- a parameter whose only job is to classify a name the server can
#: classify itself is a parameter the model can get wrong.
PUBLISHED_FILTERS: dict[str, tuple[str, ...]] = {
    GITHUB_DB_NAME: ("repo", "ext"),
    RESEARCH_LIBRARY_DB_NAME: ("authors", "title", "shelf"),
}

#: What a describe REPORTS, which is not the same as what it accepts. `account` is not a
#: filter -- `repo` takes an account name and the server classifies it -- but it is very
#: much a fact about the store, and leaving it out of the output caused a real failure:
#: asked for a table of account, project and size, a model got repo and size from here,
#: had nothing for account, and filled the column from its own knowledge of GitHub --
#: `quantopian` for pyalgotrade, `mementum` for backtrader. Every forked repository was
#: attributed to its upstream owner instead of the account that actually holds it.
REPORTED_FACETS: dict[str, tuple[str, ...]] = {
    GITHUB_DB_NAME: ("account", "repo", "ext"),
    RESEARCH_LIBRARY_DB_NAME: ("authors", "title", "shelf"),
}

#: Pairs reported as one facet, because a flat facet cannot express which values
#: co-occur. Listing accounts and repositories separately says there are two accounts
#: and 101 repositories but not which owns which, and a model asked for a pairing it
#: cannot see will invent one rather than decline. 101 entries, one per repository.
FACET_PAIRS: dict[str, tuple[str, str]] = {GITHUB_DB_NAME: ("account", "repo")}

_agents: dict[str, ChromaRAGAgent] = {}


def _agent(store: str) -> ChromaRAGAgent:
    """
    One agent per store, built on first use and reused.

    Constructing one builds a Chroma client, an embeddings client and two LLM clients,
    so it must not be a cost of merely listing tools -- and with the filter supplied per
    call it no longer needs to be per request either.

    `widen_on_empty=False`: the agent's unfiltered fallback is right for a conversation
    and wrong here. A tool can say which filter matched nothing and offer what exists;
    silently answering from a different set would be the failure this design removes.
    """
    if store not in _agents:
        if store == GITHUB_DB_NAME:
            from apps.agentic.agents.document.code_repo_agent import CodeRepoAgent
            _agents[store] = CodeRepoAgent(None, widen_on_empty=False)
        else:
            from apps.agentic.agents.document.research_library_agent import ResearchLibraryAgent
            _agents[store] = ResearchLibraryAgent(None, widen_on_empty=False)
        logger.info(f"Document tools: built the {store} agent")
    return _agents[store]


# ------------------------------------------------------------------ shared helpers

def _resolve(store: str, proposed: dict[str, str | None]):
    return Vocabulary.resolve_filters(store, proposed)


def _available(store: str, resolutions) -> dict[str, list[str]]:
    """
    What exists for each field that matched nothing -- the next step after a dead end.

    Repositories come back qualified, for the same reason the facets do: a bare name
    has no owner, and a reader handed 40 of them will supply owners from memory. This
    is the error path, where the caller is already wrong about something, so it is the
    worst place to hand back a spelling that invites a second guess.
    """
    out: dict[str, list[str]] = {}
    for r in resolutions:
        if r.matched:
            continue
        if store == GITHUB_DB_NAME and r.field == "repo":
            owners = {fv["repo"]: fv["account"] for fv, _, _ in Vocabulary.rows(store)
                      if fv.get("repo") and fv.get("account")}
            out[r.field] = [f"{owners[v]}/{v}" if v in owners else v
                            for v in Vocabulary.available(store, r.field)]
        else:
            out[r.field] = Vocabulary.available(store, r.field)
    return out


def _facets_of(chunks, fields: tuple[str, ...]) -> dict[str, dict[str, int]]:
    """Values among the returned hits. Free -- the metadata is already in hand."""
    out: dict[str, dict[str, int]] = {}
    for chunk in chunks:
        for field in fields:
            value = chunk.metadata.get(field)
            if value is None:
                continue
            label = NO_EXTENSION if field == "ext" and value == "" else str(value)
            out.setdefault(field, {})
            out[field][label] = out[field].get(label, 0) + 1
    return out


def _store_is_built(store: str) -> bool:
    return Vocabulary.scan_info(store) is not None


# ------------------------------------------------------- repository descriptions

#: The summary store's vectorstore, built on first use. One per process, like the
#: agents, and for the same reason: constructing it opens a Chroma client and an
#: embeddings client.
_summaries: Any = None


def _summary_store():
    global _summaries
    if _summaries is None:
        from apps.agentic.core.document_loaders.repo_summary_document_loader import (
            RepoSummaryChromaDocumentLoader)
        _summaries = RepoSummaryChromaDocumentLoader().vectorstore
        logger.info("Document tools: opened the repo_summaries store")
    return _summaries


#: How much of a summary to return per match. The opening is the README's first
#: sentences where there is one, and the language and layout lines where there is not
#: -- both are the part that says what the repository is. Ten full summaries would be
#: 20,000 characters of file listing in the reply.
_SUMMARY_CHARS = 320


#: How many repositories a match returns. Was 8, which is the right size for "where is
#: X" and the wrong one for "which repositories are Y" -- the second is plural by
#: construction and the question people actually ask of this tool. Measured 2026-12-06
#: on "practice code for programming job interviews": five correct repositories ranked
#: 1-5, and `entropy` -- a sixth the author confirmed -- ranked 9th and was cut. Twelve
#: at 320 characters each is under 4 KB, which is affordable for a tool called once to
#: pick a repository and then not again.
_MATCH_LIMIT = 12


def _repo_matches(about: str, limit: int = _MATCH_LIMIT) -> tuple[list[RepoMatch], str | None]:
    """
    Rank whole repositories against a description of what their code does.

    No grader and no MMR, unlike `_search`. Over 103 documents the retriever is not
    the bottleneck it is over 415,006 chunks, so plain similarity is both sufficient
    and honest: the caller gets the ranking the embedding produced, with the distances
    attached, rather than a subset an LLM kept. It also keeps `describe_code` cheap --
    one embedding call, no completion -- which is the character the tool already has.
    """
    try:
        found = _summary_store().similarity_search_with_score(about, k=limit)
    except Exception as exc:
        logger.warning(f"describe_code: repository search failed for {about!r}: {exc}")
        return [], (f"Could not search repository summaries ({exc}). The rest of this "
                    f"answer is unaffected.")

    if not found:
        return [], ("No repository summaries are stored, so `about` matched nothing. "
                    "Rebuild them with RepoSummaryChromaDocumentLoader, or search "
                    "every repository with search_code and no repo filter.")

    matches = []
    for doc, distance in found:
        meta = doc.metadata or {}
        # Drop the leading "account/repo" line: it is already the `repo` field, and at
        # 320 characters every one spent repeating it is one not spent on the README.
        body = doc.page_content.split("\n\n", 1)[-1].strip()
        matches.append(RepoMatch(
            repo=f"{meta.get('account', '')}/{meta.get('repo', '')}".strip("/"),
            distance=round(float(distance), 3),
            files=int(meta.get("files", 0)),
            summary=body[:_SUMMARY_CHARS]))
    return matches, None


#: Stores whose chunk count has been checked against the vocabulary in this process.
_size_checked: set[str] = set()


def _staleness_note(store: str) -> str | None:
    """
    A line to report when the vocabulary has fallen behind its store, else None.

    The loaders rebuild after every write, so this is a backstop, not the mechanism --
    it catches the store that changed without one: a directory copied between machines,
    a restore from backup, a load run from a build predating the refresh. All three are
    on the path for the December server move, where a store and its vocabulary travel
    separately (`sefer/planning/yada-todo.md` §2).

    Checked once per process per store, at first use rather than at boot, because
    `collection.count()` costs 3.8 s on github and 69 ms on the library; a server that
    stays up for days should not pay the former on every restart, and a check that never
    runs catches nothing. The cost is that a store changed behind the server *after* its
    first check goes unseen until a restart -- acceptable, because the case this cannot
    see is the case the loaders now prevent, and a rebuild from any process is noticed
    through `built_at` instead.

    Never raises. A backstop that can break a working search is worse than the gap.
    """
    if store in _size_checked:
        return None
    _size_checked.add(store)
    try:
        if not vocabulary_builder.is_stale(store):
            return None
    except Exception:
        logger.exception(f"Could not check whether the {store} vocabulary is current.")
        return None
    logger.warning(
        f"The {store} vocabulary is behind the store: the collection has changed size "
        f"since it was built. Filters may deny values that exist. Run a rebuild."
    )
    return (f"Note: the {store} vocabulary is out of date -- the store has changed size "
            f"since it was built, so filter values added since then will not resolve.")


def _with_note(detail: str | None, note: str | None) -> str | None:
    """Join a status detail and a staleness note, keeping whichever exists."""
    return " ".join(part for part in (detail, note) if part) or None


#: The tool currently being served, so every line logged while it runs says which
#: endpoint produced it. A ContextVar rather than a global because the server handles
#: calls concurrently, and "Retrieved 5 documents" with no endpoint is unreadable once
#: two stores are being searched at once.
_current_tool: ContextVar[str | None] = ContextVar("current_tool", default=None)


class _EndpointFilter(logging.Filter):
    """Prefix every record logged during a tool call with the endpoint name.

    Installed on the shared "YADA" logger, so it reaches the lines this module never
    writes -- the retriever's and the ranker's -- which are the ones that previously
    could not be attributed to anything.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        tool = _current_tool.get()
        if tool and not getattr(record, "_endpoint_tagged", False):
            record.msg = f"[{tool}] {record.msg}"
            record._endpoint_tagged = True
        return True


def _tool_call(tool: str, arguments: dict, run: Callable[[], Any]) -> Any:
    """
    Run one tool call, logging what was asked and what came back.

    Nothing recorded a call before this: a describe left no trace at all, and a search
    logged only the retriever's own line, so the tool, its arguments and the status
    were invisible. For a design whose subject is the gap between what was requested
    and what ran, that is the one thing the console has to show -- and it is the only
    record of what a client actually sent, which matters when the client is a model.
    """
    shown = " ".join(f"{k}={v!r}" for k, v in arguments.items() if v is not None)
    logger.info(f"{tool} <- {shown or '(no arguments)'}")

    token = _current_tool.set(tool)
    started = perf_counter()
    try:
        result = run()
    finally:
        # Reset before the outcome line, which names the tool itself and would
        # otherwise be tagged twice.
        _current_tool.reset(token)

    parts = [f"{tool} -> {result.status} in {perf_counter() - started:.2f}s"]
    if result.filters_applied:
        parts.append(f"applied={result.filters_applied}")
    if result.filters_resolved:
        parts.append(f"resolved={result.filters_resolved}")
    if getattr(result, "hits", None) is not None:
        parts.append(f"{len(result.hits)} hits of {result.retrieved} retrieved, "
                     f"best={result.best_score}")
    elif getattr(result, "chunks", None):
        parts.append(f"{result.documents:,} documents / {result.chunks:,} chunks")
    if result.detail:
        parts.append(result.detail)
    logger.info(" | ".join(parts))
    return result


def _search(store: str, query: str, proposed: dict[str, str | None], limit: int,
            hits_model, meta_model) -> Any:
    """
    The shared search. Resolve, then retrieve and rank -- never the other way round.

    The order is the whole point. Chroma's `where` is exact equality, so an unresolved
    value matches zero rows and returns no error, which is indistinguishable from an
    empty corpus. Resolving first means a value that cannot match is answered in
    microseconds with what does exist, instead of after a 3 s search that found the
    wrong thing.
    """
    requested = {k: v for k, v in proposed.items() if v is not None}
    base = dict(status="ok", request=query, filters_requested=requested)

    if not _store_is_built(store):
        return hits_model(**{**base, "status": "store_empty", "query": query,
                             "detail": f"The {store} vocabulary has never been built; "
                                       f"run a rebuild before searching."})

    note = _staleness_note(store)
    resolved = _resolve(store, proposed)
    base["filters_resolved"] = resolved.resolved

    if resolved.unresolvable:
        dead = ", ".join(f"{r.field}={r.proposed!r}" for r in resolved.unresolvable)
        return hits_model(**{**base, "status": "unresolvable_filter", "query": query,
                             "available": _available(store, resolved.resolutions),
                             "detail": _with_note(
                                 f"{dead} matches no stored value, so no search was run. "
                                 f"`available` lists what exists.", note)})

    base["filters_applied"] = resolved.applied
    outcome: SearchOutcome = _agent(store).search(query, where=resolved.where, k=limit)

    if outcome.error is not None:
        return hits_model(**{**base, "status": "retrieval_error", "query": query,
                             "detail": _with_note(outcome.error, note)})

    fields = PUBLISHED_FILTERS[store]
    hits = [
        Hit[meta_model](
            rank=i,
            score=chunk.score if chunk.score is not None else 0.0,
            source=store,
            path=chunk.path,
            snippet=chunk.text[:1200],
            metadata=meta_model(**{f: _meta_value(chunk.metadata, f) for f in fields}),
            uri=_uri_for(store, chunk.metadata, chunk.path),
        )
        for i, chunk in enumerate(outcome.chunks, 1)
    ]

    if not hits:
        # Two different failures, and the caller needs to tell them apart: nothing was
        # retrieved at all (the filter is too narrow), or everything retrieved was
        # irrelevant (the corpus has nothing on this).
        detail = ("The filters matched no chunks to rank."
                  if outcome.retrieved == 0 else
                  f"Retrieved {outcome.retrieved} candidates; none scored as relevant.")
        # The moment the caller most needs a next step, and the moment it has none.
        # Unfiltered, this said only "nothing matched" -- `available` is built from
        # filter values that failed to resolve, and a search that proposed no filter
        # has none, so the one field meant to turn a dead end into a next step came
        # back empty exactly when it mattered. Observed 2026-12-06: five no_match
        # replies in a row led the model to guess repository names from how they
        # sounded, miss the one holding the code, and report it absent.
        if store == GITHUB_DB_NAME and not resolved.applied.get("repo"):
            detail += (
                " This searched every repository at once, which ranks a fixed number "
                "of candidates out of the whole store and so under-reports small "
                "repositories -- it is NOT evidence that the code does not exist. "
                "Find the repository first with describe_code(about='<what the code "
                "does>'), then search again with that repo.")
        return hits_model(**{**base, "status": "no_match", "query": query,
                             "best_score": outcome.best_score, "retrieved": outcome.retrieved,
                             "available": _available(store, resolved.resolutions),
                             "detail": _with_note(detail, note)})

    return hits_model(**{**base, "query": query, "hits": hits,
                         "facets": _facets_of(outcome.chunks, fields),
                         "best_score": outcome.best_score, "retrieved": outcome.retrieved,
                         "detail": note})


def _meta_value(metadata: dict, field: str) -> str:
    value = metadata.get(field)
    return "" if value is None else str(value)


def _uri_for(store: str, metadata: dict, path: str) -> str:
    """
    A stable identifier for the file a chunk came from.

    Store-specific because the stored ``path`` means different things. On github it is
    repo-relative, so `yada://github/<path>` would not identify a file at all -- paths
    like `.document` and `README.md` recur across the 101 repositories. Prefixing the
    account and repo matches the on-disk `.repos` layout and is unique.

    research_library stores a path that already begins with `research_library/`, so the
    segment is dropped rather than repeated.
    """
    if store == GITHUB_DB_NAME:
        account, repo = metadata.get("account"), metadata.get("repo")
        prefix = "/".join(p for p in (account, repo) if p)
        return f"yada://{store}/{prefix}/{path}" if prefix else f"yada://{store}/{path}"
    trimmed = path[len(store) + 1:] if path.startswith(f"{store}/") else path
    return f"yada://{store}/{trimmed}"


def _describe(store: str, proposed: dict[str, str | None], vocab_model) -> Any:
    """
    The shared describe. Counts only, never content.

    Answered from the combination rows, which is why it can be filtered at all: the
    per-field marginals cannot answer a conjunction, and asking Chroma costs 3.8 s for
    a filter matching 384 chunks.
    """
    requested = {k: v for k, v in proposed.items() if v is not None}
    base = dict(status="ok", request="", filters_requested=requested)

    if not _store_is_built(store):
        return vocab_model(**{**base, "status": "store_empty",
                              "detail": f"The {store} vocabulary has never been built."})

    note = _staleness_note(store)
    resolved = _resolve(store, proposed)
    base["filters_resolved"] = resolved.resolved

    if resolved.unresolvable:
        dead = ", ".join(f"{r.field}={r.proposed!r}" for r in resolved.unresolvable)
        return vocab_model(**{**base, "status": "unresolvable_filter",
                              "available": _available(store, resolved.resolutions),
                              "detail": _with_note(
                                  f"{dead} matches no stored value. "
                                  f"`available` lists what exists.", note)})

    base["filters_applied"] = resolved.applied
    documents, chunks = Vocabulary.counts(store, resolved.resolutions)
    facets = Vocabulary.facets(store, resolved.resolutions, fields=REPORTED_FACETS[store])

    pair = FACET_PAIRS.get(store)
    if pair:
        left, right = pair
        combined: dict[str, int] = {}
        for field_values, n, _ in Vocabulary.combinations(store, resolved.resolutions):
            a, b = field_values.get(left), field_values.get(right)
            if a and b:
                combined[f"{a}/{b}"] = combined.get(f"{a}/{b}", 0) + n
        if combined:
            # The pair replaces the two facets it contains rather than joining them.
            # Publishing both put 101 bare repository names next to the same 101
            # qualified ones, and a bare name has no owner -- so the obvious thing for
            # a reader asked to report owners is to supply them from memory, which for
            # a fork means the upstream owner rather than whoever holds this copy.
            # That is exactly the table that came back wrong. One spelling, always
            # qualified, and 875 tokens lighter.
            for subsumed in pair:
                facets.pop(subsumed, None)
            facets[f"{left}/{right}"] = dict(
                sorted(combined.items(), key=lambda kv: (-kv[1], kv[0])))

    if chunks == 0:
        return vocab_model(**{**base, "status": "no_match",
                              "detail": _with_note("Each value exists, but nothing carries "
                                                   "all of them together.", note)})
    return vocab_model(**{**base, "facets": facets, "documents": documents,
                          "chunks": chunks, "detail": note})


# ----------------------------------------------------------- generated descriptions

def _account_values() -> str:
    try:
        return " and ".join(sorted(Vocabulary.values(GITHUB_DB_NAME, "account")))
    except Exception:
        return "troystribling and glyfish"


def _shelf_values() -> str:
    try:
        return ", ".join(sorted(Vocabulary.values(RESEARCH_LIBRARY_DB_NAME, "shelf")))
    except Exception:
        return "notes, posts, publications, jaynes, reading_list"


def _surnames() -> str:
    try:
        names = sorted(a for a, (_, kind) in
                       Vocabulary.aliases(RESEARCH_LIBRARY_DB_NAME, "authors").items()
                       if kind == "surname")
        return ", ".join(names)
    except Exception:
        return ""


def _counts(store: str) -> str:
    try:
        _, chunks = Vocabulary.counts(store)
        documents, _ = Vocabulary.counts(store)
        return f"{documents:,} files, {chunks:,} indexed chunks"
    except Exception:
        return "an indexed corpus"


def register(server) -> None:
    """
    Register the four tools.

    Uses ``add_tool`` rather than the decorator because the descriptions are built from
    the vocabulary at call time and a decorator takes a literal. Registration must come
    after the server exists, which is the opposite of the ``@apps.tool`` rule in
    server.py -- those are collected at construction.
    """
    if not any(isinstance(f, _EndpointFilter) for f in logger.filters):
        logger.addFilter(_EndpointFilter())

    surnames = _surnames()
    surname_line = (f" A surname alone is enough and is preferred -- it reaches every "
                    f"spelling of that name and every co-authored paper: {surnames}."
                    if surnames else "")

    def search_code(query: str, repo: str | None = None, ext: str | None = None,
                    limit: int = 10) -> CodeHits:
        return _tool_call(
            "search_code", {"query": query, "repo": repo, "ext": ext, "limit": limit},
            lambda: _search(GITHUB_DB_NAME, query, {"repo": repo, "ext": ext},
                            limit, CodeHits, GithubMeta))

    def describe_code(repo: str | None = None, ext: str | None = None,
                      about: str | None = None) -> CodeVocabulary:
        def run() -> CodeVocabulary:
            result = _describe(GITHUB_DB_NAME, {"repo": repo, "ext": ext},
                               CodeVocabulary)
            if not about:
                return result
            matches, problem = _repo_matches(about)
            # The facets are dropped when `about` is asked: the question is "which
            # repository", and answering it alongside 101 repo counts and 190
            # extensions buries the eight ranked names in the noise they exist to
            # replace. The counts stay -- they are two integers and they say how much
            # was searched.
            return result.model_copy(update={
                "repos": matches,
                "facets": {} if matches else result.facets,
                "detail": " ".join(x for x in (result.detail, problem) if x) or None,
            })

        return _tool_call("describe_code", {"repo": repo, "ext": ext, "about": about},
                          run)

    def search_research_library(query: str, authors: str | None = None,
                                title: str | None = None, shelf: str | None = None,
                                limit: int = 10) -> LibraryHits:
        return _tool_call(
            "search_research_library",
            {"query": query, "authors": authors, "title": title, "shelf": shelf,
             "limit": limit},
            lambda: _search(RESEARCH_LIBRARY_DB_NAME, query,
                            {"authors": authors, "title": title, "shelf": shelf},
                            limit, LibraryHits, LibraryMeta))

    def describe_research_library(authors: str | None = None, title: str | None = None,
                                  shelf: str | None = None) -> LibraryVocabulary:
        return _tool_call(
            "describe_research_library",
            {"authors": authors, "title": title, "shelf": shelf},
            lambda: _describe(RESEARCH_LIBRARY_DB_NAME,
                              {"authors": authors, "title": title, "shelf": shelf},
                              LibraryVocabulary))

    server.add_tool(
        search_code, name="search_code",
        description=(
            "Search Troy Stribling's indexed code repositories by meaning and return "
            f"ranked excerpts with their file paths ({_counts(GITHUB_DB_NAME)}).\n"
            "- query: what to look for, in natural language.\n"
            "- repo: a repository, written 'account/name' as describe_code reports it, "
            "or just the name when it is unambiguous. A GitHub account name on its own "
            "searches everything under it, and a partial name works. Many repositories "
            "are forks, so the account holding a copy is often not the account that "
            "published it.\n"
            "  **Find the repository first when you do not know it**: "
            "describe_code(about='what the code does') ranks repositories by what they "
            "are for, and you pass its answer back here. An unfiltered search ranks a "
            "fixed number of candidates out of every chunk in the store, which a small "
            "repository loses however well it matches -- so a bare search_code is "
            "evidence about the biggest repositories only, and never evidence that "
            "something is absent.\n"
            "- ext: a file extension such as '.py', or a language name such as 'Python', "
            "which maps to the extensions that language uses. Pass '(no extension)' for "
            "files that have none, such as LICENSE and Makefile. Omit to search all types.\n"
            "A value that matches nothing is reported with what does exist, and no "
            "search is run."),
    )

    server.add_tool(
        describe_code, name="describe_code",
        description=(
            "What the code repositories contain, and WHICH REPOSITORY holds a thing "
            "you can only describe. No file contents.\n"
            "- about: **a repository search.** Describe what the code DOES, in a "
            "phrase -- 'manages AWS EC2 instances', 'composes MIDI music', 'parses "
            "MIME email'. Returns repositories ranked closest first, each with the "
            "opening of its README, NOT code. **Use it whenever you do not already "
            "know which repository holds something**, then pass the `repo` it names "
            "to search_code. Searching every repository at once is weakest for small "
            "ones, so going through this first finds code a direct search_code call "
            "reports as absent.\n"
            "- repo, ext: filters. With neither, this reports the whole store.\n"
            "Read the `distance` gap, not the number: a match well below the rest is "
            "the answer, while a flat band means several candidates worth a look. "
            "`repo` comes back as 'account/name', ready to copy into search_code -- "
            "many repositories are forks, so the account holding a copy is often not "
            f"the one that published it, and the only accounts are {_account_values()}.\n"
            "Facets pair every repository with its account, and are omitted when "
            "`about` is given. describe_code(repo='zgomot') answers 'what is this "
            "repository written in'."),
    )

    server.add_tool(
        search_research_library, name="search_research_library",
        description=(
            "Search Troy Stribling's research library -- papers, research notes and blog "
            f"posts -- by meaning, returning ranked excerpts ({_counts(RESEARCH_LIBRARY_DB_NAME)}).\n"
            "- query: what to look for, in natural language.\n"
            f"- authors: who wrote it.{surname_line}\n"
            "- title: a document title, in full or in part. Call "
            "describe_research_library to list them.\n"
            f"- shelf: one of {_shelf_values()}.\n"
            "A value that matches nothing is reported with what does exist, and no "
            "search is run."),
    )

    server.add_tool(
        describe_research_library, name="describe_research_library",
        description=(
            "What the research library contains: authors, titles, shelves and counts, "
            "under any filters given. No document contents. "
            "describe_research_library(shelf='jaynes') answers 'who wrote the papers on "
            "the Jaynes shelf'. Use it to find exact spellings before searching."),
    )

    logger.info("Document tools registered: search_code, describe_code, "
                "search_research_library, describe_research_library")
