"""A malformed report_id is a miss, not a crash.

`uuid.UUID("GDP Overview")` raises ValueError, and the parse sat inline in three
ReportCache methods, so a title where an id belonged crashed rather than missing.

The two callers that made that reachable are gone. The LangGraph tools raised through
LangGraph's default error handler and ended the chat turn; `GET /api/reports/<title>`
turned the same parse into a 500 instead of a 404. Both were deleted with the legacy
stack, and the tests that pinned their replies went with them -- they asserted a title
is REFUSED with "is not a report_id", which is the opposite of what the MCP tools do:
`resolve_report_or_raise` accepts a title deliberately and resolves it.

The store-level guard still matters and is what remains here. A malformed id must
match no row -- the same answer this store gives for a report owned by someone else --
because every resolver above it depends on a miss being a miss.
"""
import pytest

from apps.agentic.db.report_cache import ReportCache

VALID = "24c23e96-5e97-4c3d-bb4a-c85116839d36"
MALFORMED = ["GDP Overview", "", "not-a-uuid", "24c23e96-5e97", None, 7]


def test_a_real_uuid_parses():
    assert str(ReportCache._as_report_id(VALID)) == VALID


@pytest.mark.parametrize("bad", MALFORMED)
def test_malformed_ids_are_none_not_an_exception(bad):
    assert ReportCache._as_report_id(bad) is None


@pytest.mark.parametrize("bad", MALFORMED)
def test_the_store_never_raises_on_one(bad):
    """No database needed: the guard returns before the engine is touched."""
    assert ReportCache._get_by_report_id_sync(bad) is None
    assert ReportCache._delete_report_sync(bad) is False
