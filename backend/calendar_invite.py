"""iCalendar (RFC 5545) files that let candidates add an assessment to their calendar."""

from datetime import datetime, timedelta, timezone


def _escape(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
    )


def _fold(line: str) -> str:
    """Split a content line into lines of at most 75 octets, as RFC 5545 requires."""
    if len(line.encode("utf-8")) <= 75:
        return line
    lines, current, limit = [], "", 75
    for character in line:
        if len((current + character).encode("utf-8")) > limit:
            lines.append(current)
            # Each continuation line starts with a space, which counts.
            current, limit = "", 74
        current += character
    lines.append(current)
    return "\r\n ".join(lines)


def _utc_stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def assessment_event(
    *,
    uid: str,
    start: datetime,
    duration_minutes: int,
    summary: str,
    description: str,
    now: datetime | None = None,
) -> bytes:
    """One event, published (not an RSVP request), in UTC so every calendar converts it.

    Re-sending with the same uid updates the event: the sequence grows with time.
    """
    now = now or datetime.now(timezone.utc)
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//HireSense//Assessment invitation//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "BEGIN:VEVENT",
        f"UID:{_escape(uid)}",
        f"SEQUENCE:{int(now.timestamp()) // 60}",
        f"DTSTAMP:{_utc_stamp(now)}",
        f"DTSTART:{_utc_stamp(start)}",
        f"DTEND:{_utc_stamp(start + timedelta(minutes=duration_minutes))}",
        f"SUMMARY:{_escape(summary)}",
        f"DESCRIPTION:{_escape(description)}",
        "TRANSP:OPAQUE",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    return ("\r\n".join(_fold(line) for line in lines) + "\r\n").encode("utf-8")
