"""Time utilities.

Every timestamp in OMEN Jobs is timezone-aware UTC. Storing naive local
times in SQLite makes "applications today" counting ambiguous across DST
and travel, so the rule is: store UTC, render local only at the edges.
"""

from __future__ import annotations

from datetime import date, datetime, timezone


def utcnow() -> datetime:
    """Return the current time as a timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def to_utc(value: datetime) -> datetime:
    """Normalise a datetime to UTC.

    Args:
        value: Aware or naive datetime. Naive values are assumed to already
            be UTC, matching what is read back out of SQLite.

    Returns:
        An aware UTC datetime.
    """
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def isoformat(value: datetime) -> str:
    """Serialise a datetime to a sortable UTC ISO-8601 string for SQLite."""
    return to_utc(value).isoformat(timespec="seconds")


def parse_datetime(raw: str | None) -> datetime | None:
    """Parse an ISO-8601 string from SQLite back into an aware datetime.

    Args:
        raw: Stored string, or ``None``.

    Returns:
        An aware UTC datetime, or ``None`` if ``raw`` was ``None``/empty.
    """
    if not raw:
        return None
    return to_utc(datetime.fromisoformat(raw))


def utctoday() -> date:
    """Return today's date in UTC, used for daily application quotas."""
    return utcnow().date()


__all__ = ["isoformat", "parse_datetime", "to_utc", "utcnow", "utctoday"]
