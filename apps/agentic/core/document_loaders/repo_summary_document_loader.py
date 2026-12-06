"""
One document per repository: what it is, what it is written in, what is in it.

Why this store exists
---------------------
`search_code` retrieves with MMR over 415,006 chunks at a fixed ``fetch_k`` of 40 --
one chunk in every 10,375. A small repository cannot win that lottery no matter how
well it matches. Measured on 2026-12-06: the question "where in my code do I manage
AWS EC2 instances and security groups?" returned `no_match` five times across three
phrasings, and the model concluded, reasonably, that the code did not exist. It does.
`aethyr` holds 297 chunks naming EC2 or a security group, and its README opens "a
Rails implementation of an Amazon Web Services (AWS) management application". Scoped
to `repo='aethyr'` -- 1,311 chunks, so one candidate in 33 -- a single call returned
the interface classes, the ActiveRecord models, the migration and four controllers.

The failure was never the query or the grader. It was the size of the candidate pool.
This store fixes the pool rather than the retriever: 103 documents, one per
repository, **never chunked**, so ``fetch_k=40`` covers 39% of the corpus and the unit
being ranked is a whole repository rather than a fragment of one.

What a summary is made of, and why there is no LLM in it
--------------------------------------------------------
The README when there is one (68 of 103), the language profile, the top-level entries
and a spread sample of paths. Generated prose was considered and is not needed: the
three queries that have actually failed are all answered by material already on disk.
`aethyr`'s README names AWS in its first sentence. `zgomot`'s says "a DSL for
composing MIDI music", which is the whole of the Romanian-translation detour the model
made to find it. `Studium` has no README at all, and its top level is
`BinarySearch.playground`, `BinarySerachTree.playground`, `LinkedList.playground`,
`MergeSort-Excersise.playground`, `Queue`, `Stack`, `UnionFind` -- for "do I have a
binary search tree anywhere?" the file tree *is* the summary. An LLM pass can be added
later over the same text; it is an enhancement to a store that already routes, not a
prerequisite, and keeping it out means a rebuild costs one embedding call per
repository and no judgement that can drift.

Paths are sampled with a stride rather than truncated. A deep repository sorted
alphabetically gives 60 files from `app/assets` and nothing else, which describes the
framework rather than the project.
"""

from __future__ import annotations

import subprocess
from collections import Counter
from pathlib import Path

from langchain_core.documents import Document

from apps.agentic.core.constants import (
    CHROMA_DB_MAX_BATCH_SIZE,
    DB_PATH,
    GITHUB_LOCAL_PATH,
    REPO_SUMMARY_COLLECTION_NAME,
    REPO_SUMMARY_DB_NAME,
)
from apps.agentic.core.constants import GITHUB_DB_NAME
from apps.agentic.core.document_loaders.chroma_document_loader import ChromaDocumentLoader
from apps.agentic.db.vocabulary import Vocabulary
from lib.logger import get_logger

logger = get_logger("YADA")

#: Directories that say nothing about what a repository is for. `vendor`, `Pods` and
#: `node_modules` are somebody else's code; the rest are build and editor debris.
SKIP_DIRS = frozenset({
    ".git", ".github", "node_modules", "vendor", "Pods", "build", "dist",
    "__pycache__", ".ipynb_checkpoints", ".idea", ".vscode", "xcuserdata",
    "Carthage", ".bundle", "tmp", "log", "coverage", ".pytest_cache", ".eggs",
})

#: Files every repository has, which therefore distinguish none of them. Including
#: them costs sample slots that a distinctive path would otherwise take.
SKIP_NAMES = frozenset({
    ".gitignore", ".gitmodules", ".gitattributes", "LICENSE", "MIT-LICENSE",
    "COPYING", "Gemfile.lock", "package-lock.json", "yarn.lock", "Podfile.lock",
    ".DS_Store", "contents.xcplayground", "timeline.xctimeline",
})

#: Counted in the language profile, never mined for distinctive names: the CONTENT is
#: data or serialization. `.pbxproj` and `.plist` are the Xcode equivalents of a lock
#: file -- every iOS repository has them and none is described by them.
NOISE_EXT = frozenset({
    ".csv", ".json", ".plist", ".pbxproj", ".xcworkspacedata", ".xcscheme", ".lock",
    ".png", ".jpg", ".jpeg", ".gif", ".pdf", ".zip", ".so", ".dylib", ".xcsettings",
})

README_NAMES = ("readme", "readme.md", "readme.txt", "readme.rdoc", "readme.markdown",
                "readme.rst", "readme.textile")

#: The README is the best signal in the document, so it gets the most room -- but a
#: 40 KB one would crowd out the file tree and push the whole document towards
#: ada-002's 8,191-token limit. The longest summary at this cap is 6,653 characters.
README_CHARS = 2500

#: Enough paths to characterise a repository, few enough to stay a summary.
MAX_PATHS = 60

#: Top-level entries are the cheapest structural signal there is -- for a repository
#: with no README it is most of what the document says.
MAX_TOP_LEVEL = 30


class RepoSummaryChromaDocumentLoader(ChromaDocumentLoader):
    """
    Metadata on each document
    -------------------------
    - account: the GitHub account holding this copy, which for a fork is not the
      account that published it
    - repo: repository name, spelled as `search_code`'s `repo` filter wants it
    - files: how many files the summary was built from, after the skip lists
    - has_readme: whether a README contributed, which is the difference between a
      summary of what the author said and a summary of what the tree shows
    """

    def __init__(self, db_path: str = DB_PATH):
        super().__init__(REPO_SUMMARY_DB_NAME, REPO_SUMMARY_COLLECTION_NAME, db_path)

    # ------------------------------------------------------------------ building

    @staticmethod
    def _files(root: Path) -> list[Path]:
        return [p for p in root.rglob("*")
                if p.is_file()
                and p.name not in SKIP_NAMES
                and not any(part in SKIP_DIRS for part in p.parts)]

    @staticmethod
    def _readme(root: Path) -> str:
        for child in sorted(root.iterdir()):
            if child.is_file() and child.name.lower() in README_NAMES:
                try:
                    return child.read_text(errors="replace").strip()[:README_CHARS]
                except OSError as exc:
                    logger.warning(f"repo summaries: could not read {child}: {exc}")
                    return ""
        return ""

    @staticmethod
    def _active(root: Path) -> tuple[str, str]:
        """First and last commit dates, as ISO days, or ("", "") when unavailable.

        The axis the author actually sorts these by. Five repositories here are
        interview preparation from separate job searches -- `enstrophy` in Scala,
        `entropy` and `Studium` in Swift, `Studium-ObjC`, `PracticeSessions` -- with
        names (an enstrophy is a fluid-dynamics quantity) that say nothing about
        either their contents or their order. Asked "do I have a binary search tree
        anywhere?" the honest answer is all five, and what makes that list usable is
        which period each belongs to. Without this the reply can only list names the
        reader has to recognise.

        One `git log` per repository, min and max over ISO days, which sort lexically.
        Taken from the whole history rather than HEAD's date because a clone's last
        commit is the end of the work and its first is the start, and the span is what
        distinguishes a weekend from a job search.
        """
        try:
            out = subprocess.run(
                ["git", "-C", str(root), "log", "--format=%cs"],
                capture_output=True, text=True, timeout=20, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning(f"repo summaries: no history for {root.name}: {exc}")
            return "", ""
        days = sorted(d for d in out.stdout.split() if len(d) == 10)
        return (days[0], days[-1]) if days else ("", "")

    @staticmethod
    def _languages(files: list[Path]) -> str:
        counts = Counter(f.suffix.lower() for f in files if f.suffix)
        return ", ".join(f"{ext} ({n})" for ext, n in counts.most_common(8))

    @staticmethod
    def _paths(files: list[Path], root: Path) -> list[str]:
        """A spread sample, sorted so related files sit together.

        The stride is the point. Alphabetical truncation on a Rails or Xcode tree
        returns 60 paths from the first directory, which describes the framework.
        """
        rels = sorted(str(f.relative_to(root)) for f in files
                      if f.suffix.lower() not in NOISE_EXT)
        if len(rels) <= MAX_PATHS:
            return rels
        step = len(rels) / MAX_PATHS
        return [rels[int(i * step)] for i in range(MAX_PATHS)]

    def summarize(self, account: str, root: Path) -> Document | None:
        """One repository as one Document, or None when there is nothing to say."""
        files = self._files(root)
        if not files:
            logger.warning(f"repo summaries: {account}/{root.name} has no indexable "
                           f"files; skipped.")
            return None

        readme = self._readme(root)
        tops = sorted({p.relative_to(root).parts[0] for p in files})
        first, last = self._active(root)

        body = [f"{account}/{root.name}"]
        # Before the README, so it survives into the 320-character extract a match
        # returns: "which of my five algorithm repositories is this" is answered by
        # the date and the language, and both have to be in what the caller sees.
        if first:
            body.append(f"Active {first}" + (f" to {last}" if last != first else ""))
        if readme:
            body.append(readme)
        body.append(f"Languages: {self._languages(files) or 'none'}")
        body.append(f"Top level: {', '.join(tops[:MAX_TOP_LEVEL])}")
        body.append("Paths:\n" + "\n".join(self._paths(files, root)))

        return Document(
            page_content="\n\n".join(body),
            metadata={"account": account, "repo": root.name,
                      "files": len(files), "has_readme": bool(readme),
                      "first_commit": first, "last_commit": last},
        )

    @staticmethod
    def _searchable_repos() -> set[str] | None:
        """The repositories `search_code` can actually search, or None if unknown.

        A summary is a hand-off: its whole purpose is that the caller passes the
        `repo` it names to `search_code`. Naming one that store does not hold ends in
        `unresolvable_filter` and teaches the caller that the route does not work.

        Two clones on disk are in exactly that position and neither announces itself
        from the filesystem: `3dmodels`, excluded by GITHUB_EXCLUDED_REPOS, and `yada`,
        which indexed 0 chunks by self-matching its own .gitignore (the failure
        recorded against GITHUB_LOCAL_PATH in constants.py). Reading the directory
        tree finds both and a list of exclusions finds only the first, so the source of
        truth is the vocabulary -- the same snapshot `search_code`'s filter resolves
        against, which is the agreement that matters.

        Returns None rather than an empty set when the vocabulary cannot be read, so a
        store that has never been built summarizes everything instead of nothing. An
        over-broad summary store is recoverable; an empty one looks like a feature that
        does not work.
        """
        try:
            Vocabulary.ensure_initialized()
            values = set(Vocabulary.values(GITHUB_DB_NAME, "repo"))
        except Exception as exc:
            logger.warning(f"repo summaries: could not read the github vocabulary "
                           f"({exc}); summarizing every clone on disk.")
            return None
        return values or None

    # ------------------------------------------------------------------ loading

    async def load_all_documents(self, base_path: str = GITHUB_LOCAL_PATH, **kwargs):
        """
        Rebuild every summary from the clones under ``base_path``.

        A full replace rather than an update: 103 embeddings is a few cents and a few
        seconds, and the alternative -- diffing summaries against what is stored -- is
        a second correctness problem for no saving worth having. Deleting first means
        a renamed or removed repository leaves nothing behind, which an upsert keyed on
        repo name would not manage.
        """
        root = Path(base_path)
        if not root.is_dir():
            raise FileNotFoundError(f"No repository clones at {base_path}.")

        searchable = self._searchable_repos()

        docs: list[Document] = []
        skipped: list[str] = []
        for account_dir in sorted(root.iterdir()):
            if not account_dir.is_dir() or account_dir.name.startswith("."):
                continue
            for repo_dir in sorted(account_dir.iterdir()):
                if not repo_dir.is_dir() or repo_dir.name.startswith("."):
                    continue
                if searchable is not None and repo_dir.name not in searchable:
                    skipped.append(repo_dir.name)
                    continue
                doc = self.summarize(account_dir.name, repo_dir)
                if doc is not None:
                    docs.append(doc)

        if skipped:
            logger.info(f"repo summaries: skipped {len(skipped)} clone(s) the code "
                        f"index does not hold: {', '.join(sorted(skipped))}.")

        if not docs:
            logger.warning(f"repo summaries: nothing to load from {base_path}.")
            return

        existing = self.vectorstore.get(include=[])
        if existing and existing.get("ids"):
            self.vectorstore.delete(ids=existing["ids"])
            logger.info(f"repo summaries: cleared {len(existing['ids'])} old summaries.")

        sizes = sorted(len(d.page_content) for d in docs)
        tokens = sum(self.num_tokens(d.page_content) for d in docs)
        no_readme = sum(1 for d in docs if not d.metadata["has_readme"])
        logger.info(
            f"repo summaries: loading {len(docs)} repositories, {tokens:,} tokens, "
            f"chars min {sizes[0]} median {sizes[len(sizes) // 2]} max {sizes[-1]}, "
            f"{no_readme} without a README.")

        for start in range(0, len(docs), CHROMA_DB_MAX_BATCH_SIZE):
            self.vectorstore.add_documents(docs[start:start + CHROMA_DB_MAX_BATCH_SIZE])

        self.refresh_vocabulary()
        logger.info(f"repo summaries: {len(docs)} summaries in "
                    f"{self.collection_name}.")

    async def load_document(self, path: str, **kwargs):
        """
        Rebuild one repository's summary, given its clone directory.

        ``path`` is the repository directory, not a file: the unit of this store is a
        repository, so there is no smaller thing to load.
        """
        root = Path(path)
        if not root.is_dir():
            raise FileNotFoundError(f"Not a repository directory: {path}")

        doc = self.summarize(root.parent.name, root)
        if doc is None:
            return

        stale = self.vectorstore.get(
            where={"$and": [{"account": {"$eq": root.parent.name}},
                            {"repo": {"$eq": root.name}}]},
            include=[])
        if stale and stale.get("ids"):
            self.vectorstore.delete(ids=stale["ids"])

        self.vectorstore.add_documents([doc])
        self.refresh_vocabulary()
        logger.info(f"repo summaries: refreshed {root.parent.name}/{root.name}.")
