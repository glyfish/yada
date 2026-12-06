"""Finding the repository before searching it, and saying so when a search fails.

The defect these pin, measured against the live server on 2026-12-06. Asked "where in
my code do I manage AWS EC2 instances and security groups?", `search_code` returned
`no_match` to three phrasings, then to two more after a retry. The model concluded
there was no such code and said it had checked five ways. The code is `aethyr`: 298
files, a README opening "a Rails implementation of an Amazon Web Services (AWS)
management application", and 297 indexed chunks naming EC2 or a security group. Scoped
to `repo='aethyr'`, one call returned the interface classes, the models, the migration
and four controllers.

Three things had to line up.

1. `ChromaRAGAgent` retrieves with a fixed ``fetch_k`` of 40. Against 415,006 chunks
   that is one candidate in 10,375, and 43% of the store is two notebook repositories,
   so the 40 nearest to any query are notebook chunks. `aethyr` is 0.3% of the index
   and never entered the pool. The observed `best_score` was 0.15 -- the grader's floor
   exactly -- on a top candidate the model described as "pure noise from an unrelated
   Bayesian stats notebook".
2. `no_match` offered no next step. `available` is built only from filter values that
   failed to resolve, so a search proposing no filter produced `available={}`: the one
   field meant to turn a dead end into a next step was empty precisely when it was
   needed.
3. With nothing to go on the model guessed repository names from how they sounded --
   `virtadm`, `agent_linux` -- and missed `aethyr`, whose name is an Enochian term with
   no route to AWS. It had done the same once before, reaching `zgomot` by translating
   it from Romanian.

The fix is not a better retriever but a smaller corpus to retrieve from: 103 whole-repo
summaries, one document each, never chunked, so the same `fetch_k` covers 39% of them.
`describe_code(about=...)` searches those and hands back a `repo` for `search_code`.
These tests pin the plumbing and the words, because the words are what make the model
use it -- a route it is not told about is a route it does not take.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from mcp.server.mcpserver import MCPServer

import mcp_server.document_tools as dt
from apps.agentic.core.agents.chroma_rag_agent import SearchOutcome
from apps.agentic.core.constants import GITHUB_DB_NAME, RESEARCH_LIBRARY_DB_NAME
from mcp_server.document_models import CodeHits, GithubMeta


class _Doc:
    """What Chroma's similarity_search_with_score returns, as much as we read."""

    def __init__(self, page_content: str, metadata: dict):
        self.page_content = page_content
        self.metadata = metadata


AETHYR = _Doc(
    "troystribling/aethyr\n\n"
    "aethyr is a Rails implementaion of an Amazon Web Services (AWS) management "
    "application. Discovery and synchronization of a local configuration database "
    "with AWS. This includes storage objects, images, machine instances, IP addresses "
    "and security groups.\n\n"
    "Languages: .rb (119), .erb (90)\n\n"
    "Top level: README, Rakefile, app, config, db, doc, lib\n\n"
    "Paths:\napp/controllers/aws_security_groups_controller.rb",
    {"account": "troystribling", "repo": "aethyr", "files": 298, "has_readme": True},
)


@pytest.fixture
def summaries(monkeypatch):
    """Stand in for the summary store. Returns whatever the test sets on `.docs`."""
    store = SimpleNamespace(docs=[(AETHYR, 0.4221)])
    store.similarity_search_with_score = lambda q, k=8: store.docs[:k]
    monkeypatch.setattr(dt, "_summary_store", lambda: store)
    return store


# ------------------------------------------------------------------ the matches

def test_a_match_is_ready_to_paste_into_search_code(summaries):
    """`repo` must come back qualified and spelled as the filter wants it.

    The whole point of the hand-off is that the next call copies this string. A bare
    `aethyr` would work today but invites an account supplied from memory, which for a
    fork is the upstream owner rather than whoever holds this copy -- the failure
    already recorded in REPORTED_FACETS' comment.
    """
    matches, problem = dt._repo_matches("manages AWS EC2 instances")

    assert problem is None
    assert matches[0].repo == "troystribling/aethyr"
    assert matches[0].files == 298
    assert matches[0].distance == 0.422          # rounded, not the raw 0.4221


def test_the_summary_drops_its_own_name_and_keeps_the_readme(summaries):
    """320 characters is the budget. Spending the first 21 on a string already in the
    `repo` field would cost the sentence that actually identifies the repository."""
    summary = dt._repo_matches("aws")[0][0].summary

    assert not summary.startswith("troystribling/aethyr")
    assert summary.startswith("aethyr is a Rails implementaion")
    assert len(summary) <= dt._SUMMARY_CHARS


def test_an_unbuilt_store_says_what_to_do_instead(summaries):
    """Empty is not an error, but it must not read as 'no repository matches'.

    Those are opposite facts and the reply has to separate them, or a store nobody
    built looks like a definitive answer -- the same confusion this whole feature
    exists to remove.
    """
    summaries.docs = []

    matches, problem = dt._repo_matches("anything")

    assert matches == []
    assert "No repository summaries are stored" in problem
    assert "search_code" in problem


def test_a_broken_store_does_not_break_describe(monkeypatch):
    """`about` is one parameter on a tool that answers other questions. A Chroma or
    embeddings failure must degrade to a note, not take the facets down with it."""
    def explodes():
        raise RuntimeError("chroma is not there")
    monkeypatch.setattr(dt, "_summary_store", explodes)

    matches, problem = dt._repo_matches("anything")

    assert matches == []
    assert "chroma is not there" in problem
    assert "unaffected" in problem


# ------------------------------------------------- the no_match envelope's next step

def _no_match(store: str) -> CodeHits:
    """Drive `_search` to its no_match branch with nothing retrieved as relevant.

    What `_resolve` reports as applied comes from the `empty_search` fixture's dict,
    which a test mutates to make the search scoped.
    """
    return dt._search(store, "ec2 security group", {}, 10, CodeHits, GithubMeta)


@pytest.fixture
def empty_search(monkeypatch):
    """A store that is built, resolves cleanly, and finds nothing relevant."""
    monkeypatch.setattr(dt, "_store_is_built", lambda store: True)
    monkeypatch.setattr(dt, "_staleness_note", lambda store: None)
    monkeypatch.setattr(dt, "_available", lambda store, resolutions: {})

    applied: dict = {}

    def resolve(store, proposed):
        return SimpleNamespace(unresolvable=[], resolved={}, applied=applied,
                               where=None, resolutions=[])

    monkeypatch.setattr(dt, "_resolve", resolve)
    monkeypatch.setattr(dt, "_agent", lambda store: SimpleNamespace(
        search=lambda q, where=None, k=None: SearchOutcome([], 40, 0.15, False, None)))
    return applied


def test_an_unscoped_miss_points_at_the_repository_search(empty_search):
    """The live failure, in one assertion.

    Without this line the envelope said "Retrieved 40 candidates; none scored as
    relevant" and stopped. That is true and useless: it reads as 'your code is not
    here' when it means 'the 40 I looked at are not here'.
    """
    result = _no_match(GITHUB_DB_NAME)

    assert result.status == "no_match"
    assert "describe_code(about=" in result.detail
    assert "NOT evidence that the code does not exist" in result.detail


def test_a_scoped_miss_does_not(empty_search):
    """Scoped, the advice is wrong and would send the model in a circle.

    `repo='aethyr'` puts the retriever over 1,311 chunks instead of 415,006, which is
    the path that works. A miss there is a real miss, and telling the caller to go find
    the repository it already named is noise on the one search it should trust.
    """
    empty_search["repo"] = "troystribling/aethyr"

    result = _no_match(GITHUB_DB_NAME)

    assert result.status == "no_match"
    assert "describe_code(about=" not in result.detail


def test_the_research_library_is_left_alone(empty_search):
    """`about` is a code-store feature; the library has no repositories. The guard is
    on the store, not just on the filter, so this cannot leak across."""
    from mcp_server.document_models import LibraryHits, LibraryMeta

    result = dt._search(RESEARCH_LIBRARY_DB_NAME, "maximum entropy", {}, 10,
                        LibraryHits, LibraryMeta)

    assert result.status == "no_match"
    assert "describe_code" not in result.detail


# --------------------------------------------------------------- the published tool

@pytest.fixture(scope="module")
def registered():
    server = MCPServer("test", version="0")
    dt.register(server)
    return {t.name: t for t in asyncio.run(server.list_tools())}


def test_describe_code_publishes_about(registered):
    """A parameter the client cannot see is a parameter the model cannot send."""
    assert "about" in registered["describe_code"].input_schema["properties"]


def test_describe_code_says_it_searches_repositories(registered):
    """The words are the mechanism.

    `describe_code` was 'what the code repositories contain: counts, no file contents'
    -- nothing in that suggests you can find a repository by what it does, and a model
    reading it would not try. Pinned as a string because the behaviour it produces
    cannot be tested here, and losing the sentence in an edit would silently restore
    the old failure with all the plumbing still in place.
    """
    text = registered["describe_code"].description

    assert "a repository search" in text
    assert "do not already know which repository" in text
    assert "search_code" in text


def test_search_code_sends_the_caller_to_find_the_repository_first(registered):
    """The other half. The miss envelope catches a search that already failed; this
    is what should stop the bare search being the first thing tried."""
    text = registered["search_code"].description

    assert "describe_code(about=" in text
    assert "never evidence that something is absent" in text
