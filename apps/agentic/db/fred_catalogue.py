"""
The two derived columns of the FRED series catalogue, and the shared engine.

This module used to *build* the catalogue, reading the YAML export under `clients/fred/`
and writing `fred_series` and its companions in one pass. Collection now runs against
the FRED API in `fred_discovery.py` (driven by `clients/bin/fred_metadata.py`), so the
readers and `build()` are gone and what remains is the part that had no other home: the
derivations `fred_discovery` calls on every series it writes, plus `_engine`, which the
collection scripts and `fred_subcategory` share.

Neither column can be reconstructed by a query, which is why they are computed on write:

``frequency_class``
    The source spells 41 variants of about eight frequencies. Filtering on the raw
    string drops the 1,109 series spelled "Quarterly, End of Quarter" or
    "Quarterly, End of Period" from any search for quarterly data -- silently, since a
    narrower result looks like a narrower corpus.

``currently_relevant``
    Two-thirds of the store is discontinued, so this is the most selective filter
    available. It cannot be a flat date. Annual is the largest class (56,170 series) and
    only 176 end in 2025 or later, so `observation_end >= '2025-01-01'` marks 22,200
    current annual series as dead, while keeping a daily series that stopped eleven
    months ago. Currency is measured in **periods**:

        currently_relevant  <=>  observation_end >= p95(observation_end within class)
                                                    - 2 x period_days(class)

    p95 rather than max because projections skew the tail -- annual's max is 2030-01-01
    against a p95 of 2024-01-01, so a max-anchored cutoff would sit in 2028 and match
    nothing. Two periods of slack: one for ordinary publication lag, one for the store's
    own staleness. Self-calibrating, so a fresher load moves every cutoff together.

The derived cutoffs are stored in `fred_frequency_class` so a tool can state the
definition it applied instead of hiding it behind a boolean.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from apps.core.environment import db_url as environment_db_url
from lib.logger import get_logger

logger = get_logger("YADA")

#: Nominal period of each frequency class, in days. The key is matched against the
#: leading word of FRED's frequency string, so "Quarterly, End of Period" is quarterly.
#: Order matters only in that longer keys must be tried first (see _CLASS_KEYS).
PERIOD_DAYS: dict[str, int] = {
    "daily": 1,
    "weekly": 7,
    "biweekly": 14,
    "bimonthly": 61,
    "biennial": 730,
    "monthly": 30,
    "quarterly": 91,
    "semiannual": 182,
    "annual": 365,
    "decadal": 3650,
}

#: Longest first, so "biweekly" is not classified as "weekly" and "biennial" not as
#: "annual" by a prefix test that happens to run in the wrong order.
_CLASS_KEYS = sorted(PERIOD_DAYS, key=len, reverse=True)

OTHER = "other"

#: Slack allowed before a series counts as discontinued, in periods of its own class.
CURRENCY_SLACK_PERIODS = 2

#: Percentile of observation_end used as each class's reference point.
CURRENCY_PERCENTILE = 0.95


def frequency_class(frequency: str | None) -> str:
    """
    The frequency's class, from the leading word of FRED's string.

    "Quarterly", "Quarterly, End of Quarter" and "Quarterly, End of Period" are one
    thing to a caller asking for quarterly data, and three to an equality filter.
    """
    head = re.split(r"[,(]", (frequency or "").strip())[0]
    head = head.strip().lower().replace("-", "").replace(" ", "")
    for key in _CLASS_KEYS:
        if head.startswith(key):
            return key
    return OTHER


def _date(value: Any) -> date | None:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _timestamp(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _percentile(values: list[date], fraction: float) -> date | None:
    """
    Nearest-rank percentile: the smallest value at or above `fraction` of the data.

    `ordered[int(n * fraction)]` is off by one -- for 95 values at 2024 and 5 at 2030 it
    returns the 96th, i.e. 2030, which is precisely the projection tail this percentile
    exists to exclude. On the live data the two agree, so the error is invisible until
    the tail is wide enough to matter.
    """
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(fraction * len(ordered)))
    return ordered[min(len(ordered), rank) - 1]


def currency_cutoffs(series: dict[str, dict]) -> dict[str, dict]:
    """
    Per class: the p95 observation_end, the derived cutoff, and the series count.

    Separated from the write so it can be tested without a database -- the rule is the
    part worth testing, and it is the part that was wrong before it was measured.
    """
    ends: dict[str, list[date]] = defaultdict(list)
    counts: dict[str, int] = defaultdict(int)
    for row in series.values():
        klass = row["frequency_class"]
        counts[klass] += 1
        if row["observation_end"]:
            ends[klass].append(row["observation_end"])

    out: dict[str, dict] = {}
    for klass, count in counts.items():
        period = PERIOD_DAYS.get(klass, 365)
        p95 = _percentile(ends.get(klass, []), CURRENCY_PERCENTILE)
        cutoff = p95 - timedelta(days=CURRENCY_SLACK_PERIODS * period) if p95 else None
        out[klass] = {
            "frequency_class": klass,
            "period_days": period,
            "p95_observation_end": p95,
            "currency_cutoff": cutoff,
            "series_count": count,
        }
    return out


def _engine(url: str | None = None) -> Engine:
    return create_engine(url or environment_db_url(), pool_pre_ping=True)
