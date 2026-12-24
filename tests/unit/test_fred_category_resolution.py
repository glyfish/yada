"""A category must be reachable by the string the tool itself hands back.

`_resolve_category` walks `_RESOLVERS` and stops at the first rung that matches: one
row resolves, several are reported as candidates and resolve nothing. The ORDER of
those rungs is load-bearing and it was wrong.

A top-level category's `category_path` IS its `category_name`. With "exact name" tried
first, "Money, Banking, & Finance" matched two rows -- the root, and the one filed
under International Data > Indicators -- so the walk stopped at ambiguity and never
reached the "exact path" rung, which matches the root and nothing else. Two consequences,
both observed against the live catalogue on 2026-11-28:

* The root was unreachable by ANY argument. No string resolved it: the bare name was
  ambiguous and the path was the same bare name.
* `available["category"]`, the candidate list the tool offers as the next step, CONTAINS
  that bare name, because the root's path is what gets listed. So the one next step on
  offer looped straight back to the same ambiguity -- and the series picker App renders
  those candidates as buttons, which made it an infinite click.

Path before name fixes both, and only outcomes where a string is exactly one category's
path can change at all.

The rows are real, read out of the catalogue rather than invented. No database: the
stub below answers the three clauses in Python, which is also what pins them -- a rung
whose SQL changes shape stops being recognised here and the test says so.
"""

import pytest

from mcp_server import fred_tools
from mcp_server.fred_tools import _RESOLVERS, _resolve_category

#: (category_id, category_name, category_path), from fred_category on 2026-11-28.
#: Two roots whose name equals their path, each with a namesake deeper in the tree;
#: 'Housing', which is ambiguous four ways and is NOT a root; and 'Commodities', the
#: unambiguous case the open_create_report_view description quotes as measured.
CATEGORIES = [
    (32991, "Money, Banking, & Finance", "Money, Banking, & Finance"),
    (33000, "Money, Banking, & Finance",
     "International Data > Indicators > Money, Banking, & Finance"),
    (32992, "National Accounts", "National Accounts"),
    (32997, "National Accounts", "International Data > Indicators > National Accounts"),
    (33845, "National Accounts",
     "Academic Data > A Millennium of Macroeconomic Data for the UK > National Accounts"),
    (97, "Housing", "Production & Business Activity > Housing"),
    (32416, "Housing", "Prices > Consumer Price Indexes (CPI and PCE) > Housing"),
    (33008, "Housing",
     "International Data > Indicators > Prices > Consumer Price Indexes > Housing"),
    (33222, "Housing",
     "International Data > Indicators > Production & Business Activity > Housing"),
    (32217, "Commodities", "Prices > Commodities"),
]


class _Rows(list):
    def all(self):
        return list(self)


class _StubConn:
    """Answers the resolver's three clauses over CATEGORIES, in Python.

    Matching on the clause text is deliberate: it is what makes an edit to a rung's SQL
    visible here rather than silently untested.
    """

    def execute(self, statement, params=None):
        sql = str(statement)
        value = (params or {}).get("v", "")
        if "category_id = :i" in sql:
            cid = (params or {}).get("i")
            return _Rows([(cid,)] if any(c[0] == cid for c in CATEGORIES) else [])
        if "lower(category_path) = lower(:v)" in sql:
            hit = lambda c: c[2].lower() == value.lower()
        elif "lower(category_name) = lower(:v)" in sql:
            hit = lambda c: c[1].lower() == value.lower()
        elif "category_path ILIKE" in sql:
            hit = lambda c: value.lower() in c[2].lower()
        else:
            raise AssertionError(f"the resolver ran a clause this stub does not model: {sql}")
        return _Rows([(c[0],) for c in CATEGORIES if hit(c)])


@pytest.fixture
def conn(monkeypatch):
    # The ambiguity branch describes its candidates with a second query this stub does
    # not model; the identities are all these tests need.
    monkeypatch.setattr(fred_tools, "_categories_for",
                        lambda conn, ids, limit=None: list(ids))
    return _StubConn()


def test_path_is_tried_before_name():
    """The invariant, stated where a reorder has to argue with it."""
    rungs = [how for how, _ in _RESOLVERS]
    assert rungs.index("exact path") < rungs.index("exact name"), (
        "a root's path IS its name, so name-first makes every root that has a namesake "
        "elsewhere unreachable -- see this module's docstring")


@pytest.mark.parametrize("root,expected_id", [
    ("Money, Banking, & Finance", 32991),
    ("National Accounts", 32992),
])
def test_a_root_resolves_to_itself_not_to_its_namesakes(root, expected_id, conn):
    """The defect: these resolved to nothing at all, by either name or path."""
    ids, how, candidates = _resolve_category(conn, root)
    assert ids == [expected_id], f"{root!r} resolved {ids} via {how}"
    assert not candidates
    assert how == "exact path"


@pytest.mark.parametrize("root", ["Money, Banking, & Finance", "National Accounts"])
def test_the_candidate_the_tool_offers_is_not_a_loop(root, conn):
    """What the App page actually does: click a candidate, search it, repeat.

    Every value in `available["category"]` is a category_path, so each must resolve on
    its own. Before the reorder the root's own path was among them and re-running it
    reproduced the identical candidate list.
    """
    paths = [c[2] for c in CATEGORIES if c[1] == root]
    for path in paths:
        ids, how, candidates = _resolve_category(conn, path)
        assert len(ids) == 1 and not candidates, (
            f"offering {path!r} as the next step leads back to {len(candidates)} "
            f"candidates via {how}, which is a dead end the user can only click again")


def test_a_genuine_ambiguity_is_still_reported(conn):
    """Housing is four categories and none of them is a root, so nothing changes.

    One is housing inflation under Prices > CPI and another is housing activity with
    53,441 series in its subtree; picking either would be wrong half the time, which is
    why this case must keep handing the choice back.
    """
    ids, how, candidates = _resolve_category(conn, "housing")
    assert ids == []
    assert len(candidates) == 4
    assert how == "exact name, 4 matches"


def test_the_measured_case_in_the_tool_description_still_resolves(conn):
    """open_create_report_view's description quotes this as measured, so it is pinned.

    'commodities' must reach 'Prices > Commodities' by name -- there is no root of that
    name for the path rung to catch, which is exactly why the reorder is safe.
    """
    ids, how, candidates = _resolve_category(conn, "commodities")
    assert ids == [32217]
    assert how == "exact name"
    assert not candidates


def test_an_exact_path_still_beats_a_substring(conn):
    """The third rung must stay unreachable when the second one matched."""
    ids, how, _ = _resolve_category(conn, "Prices > Commodities")
    assert ids == [32217]
    assert how == "exact path"
