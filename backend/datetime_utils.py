"""Timezone-safe parsing and display of datetimes."""

import os
import re
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


# Shown in invitations when the interviewer's browser does not say which time
# zone it is in. Override with an IANA name such as Europe/London.
FALLBACK_TIME_ZONE = "Asia/Kolkata"
_TIME_ZONE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_+\-]*(/[A-Za-z0-9_+\-]+){0,2}")


class NaiveDatetimeError(ValueError):
    """An ISO datetime string without a UTC offset, so its instant is unknown."""


def parse_client_datetime(value: str | datetime) -> datetime:
    """Return an aware UTC datetime from an ISO 8601 string that names its offset.

    A browser time without an offset ("2026-12-15T10:30:00") could mean any
    time zone, so it is rejected rather than guessed. Datetime objects come from
    the server, where a naive value is UTC.
    """
    if isinstance(value, datetime):
        parsed = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    elif isinstance(value, str) and value.strip():
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise NaiveDatetimeError("The datetime must include a UTC offset")
    else:
        raise ValueError("An ISO datetime is required")
    return parsed.astimezone(timezone.utc)


def _zone(name):
    if not isinstance(name, str) or len(name) > 64 or not _TIME_ZONE_NAME.fullmatch(name):
        return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None


def resolve_time_zone(name: str | None = None) -> ZoneInfo:
    """The named IANA time zone, else DEFAULT_TIME_ZONE, else Asia/Kolkata."""
    return (
        _zone(name)
        or _zone(os.getenv("DEFAULT_TIME_ZONE", "").strip())
        or ZoneInfo(FALLBACK_TIME_ZONE)
    )


def day_bounds(time_zone: str | None = None, now: datetime | None = None) -> tuple[datetime, datetime]:
    """Where the current day starts and ends in a time zone (see resolve_time_zone)."""
    zone = resolve_time_zone(time_zone)
    today = (now or datetime.now(timezone.utc)).astimezone(zone).date()
    return tuple(
        datetime.combine(day, time.min, tzinfo=zone) for day in (today, today + timedelta(days=1))
    )


def zone_label(moment: datetime) -> str:
    """The abbreviation for an aware time, such as IST or EST, or UTC+04 when it has none."""
    label = moment.tzname() or "UTC"
    return f"UTC{label}" if label[:1] in "+-" else label


def _clock(moment: datetime) -> str:
    return f"{moment.hour % 12 or 12}:{moment:%M} {moment:%p}"


def format_clock_time(moment: datetime, zone: ZoneInfo) -> str:
    """A time of day such as "10:30 AM" in the given zone."""
    return _clock(moment.astimezone(zone))


def format_meeting_time(moment: datetime, zone: ZoneInfo) -> str:
    """A time people can read, such as "Tue 15 Dec 2026, 10:30 AM IST (05:00 UTC)"."""
    utc = moment.astimezone(timezone.utc)
    local = moment.astimezone(zone)
    text = f"{local:%a} {local.day} {local:%b %Y}, {_clock(local)} {zone_label(local)}"
    if local.utcoffset() != utc.utcoffset():
        text += f" ({utc:%H:%M} UTC)"
    return text
