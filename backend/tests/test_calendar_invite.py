"""The calendar file attached to assessment invitations (issue #62)."""

from datetime import datetime, timedelta, timezone

from calendar_invite import assessment_event

NOW = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)
IST = timezone(timedelta(hours=5, minutes=30))


def _event(**overrides):
    details = {
        "uid": "assessment-11@hiresense.example.test",
        "start": datetime(2026, 12, 15, 10, 30, tzinfo=IST),
        "duration_minutes": 60,
        "summary": "HireSense assessment",
        "description": "Start any time from 30 minutes before to 30 minutes after this time.",
        "now": NOW,
    }
    details.update(overrides)
    return assessment_event(**details).decode("utf-8")


def _unfold(calendar):
    return calendar.replace("\r\n ", "")


def test_event_is_a_published_utc_event_of_the_assessment_length():
    calendar = _event()

    assert calendar.startswith("BEGIN:VCALENDAR\r\nVERSION:2.0\r\n")
    assert calendar.endswith("END:VCALENDAR\r\n")
    lines = _unfold(calendar).split("\r\n")
    assert "METHOD:PUBLISH" in lines
    assert "DTSTART:20261215T050000Z" in lines
    assert "DTEND:20261215T060000Z" in lines
    assert "DTSTAMP:20261214T090000Z" in lines
    assert "UID:assessment-11@hiresense.example.test" in lines
    # Only CRLF line breaks, as RFC 5545 requires.
    assert "\n" not in calendar.replace("\r\n", "")


def test_a_later_reissue_of_the_same_event_has_a_higher_sequence():
    def sequence(calendar):
        line = next(line for line in calendar.split("\r\n") if line.startswith("SEQUENCE:"))
        return int(line.split(":", 1)[1])

    first = _event()
    rescheduled = _event(
        start=datetime(2026, 12, 16, 5, 0, tzinfo=timezone.utc),
        now=NOW + timedelta(minutes=5),
    )
    assert sequence(rescheduled) > sequence(first)


def test_text_is_escaped_and_long_lines_are_folded_at_75_octets():
    description = "Line one; with, commas\nLine two \\ done. " + "Zeitüberschreitung " * 12
    calendar = _event(summary="Assessment, Data; Analyst", description=description)

    for line in calendar.split("\r\n"):
        assert len(line.encode("utf-8")) <= 75
    lines = _unfold(calendar).split("\r\n")
    assert "SUMMARY:Assessment\\, Data\\; Analyst" in lines
    unfolded_description = next(line for line in lines if line.startswith("DESCRIPTION:"))
    assert unfolded_description == "DESCRIPTION:" + (
        "Line one\\; with\\, commas\\nLine two \\\\ done. " + "Zeitüberschreitung " * 12
    )
