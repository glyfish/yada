#!/usr/bin/env python
"""
Load the ETF catalogue into Postgres from the `financedatabase` package.

The entry point for `apps/agentic/db/etf_catalogue.py`, mirroring
`clients/bin/fred_metadata.py`. It replaces the Chroma path in
`apps/agentic/agents/document/document_loader_agent.py` (`load_etf_data` /
`reload_etf_data`), which builds a 1.3 GB vectorstore for rows that measure 39 MB as
relations.

Unlike the FRED collector there is no `walk` and no `fetch`: the source is one static
table in an installed package, read in full in a single pass, so there is nothing to
resume and nothing to pace. `load` is therefore not idempotent in the FRED sense of
"makes no requests the second time" -- it is *replacing*, in one transaction, and running
it twice leaves the same rows. The version that matters is the package's, which `status`
reports against what is loaded.

**There are deliberately no filter arguments.** Loading a subset would make the catalogue
answer a narrower question than the caller asked, invisibly -- a search returning fewer
funds looks like a smaller universe, not a truncated load.

Examples
--------
    # what is loaded, and does it match the installed package
    python clients/bin/etf.py status

    # rebuild from the package, one transaction
    python clients/bin/etf.py load

    # against a specific database rather than YADA_ENV's
    YADA_ENV=prod python clients/bin/etf.py status
"""

from __future__ import annotations

import argparse
import sys

sys.path.insert(0, ".")

from apps.agentic.db import etf_catalogue                       # noqa: E402
from apps.core.environment import current_environment, verify_database   # noqa: E402


def _status() -> int:
    state = etf_catalogue.status()
    if not state["loaded"]:
        print(f"ETF catalogue: NOT LOADED "
              f"(financedatabase {state['installed_version']} installed)")
        print("  run: python clients/bin/etf.py load")
        return 1

    print(f"ETF catalogue: {state['rows_present']:,} funds, "
          f"{state['delisted_present']:,} delisted, "
          f"{state['families']:,} families, {state['venues']} venues")
    print(f"  loaded   {state['loaded_version']} at {state['loaded_at']}")
    print(f"  installed {state['installed_version']}")

    problems = []
    if state["stale"]:
        problems.append(
            f"loaded from {state['loaded_version']} but {state['installed_version']} is "
            f"installed -- run `load` to pick up the package's changes")
    if not state["reconciles"]:
        problems.append(
            f"etf_load records {state['fund_count_recorded']:,} funds but "
            f"{state['rows_present']:,} rows are present -- something wrote to the table "
            f"outside build()")
    for problem in problems:
        print(f"  ! {problem}")
    return 1 if problems else 0


def _load() -> int:
    print(f"target: {verify_database(current_environment())}")
    result = etf_catalogue.build()
    print(f"loaded {result['funds']:,} funds "
          f"({result['delisted']:,} delisted, {result['us_funds']:,} US-listed) "
          f"across {result['families']:,} families and {result['exchanges']} venues")
    if result["unmapped_exchanges"]:
        print(f"  ! {result['unmapped_exchanges']} exchange code(s) are not in the seed "
              f"and their funds cannot be filtered by region -- see the warning logged above")
        return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("status", "load"))
    args = parser.parse_args()
    return _status() if args.command == "status" else _load()


if __name__ == "__main__":
    raise SystemExit(main())
