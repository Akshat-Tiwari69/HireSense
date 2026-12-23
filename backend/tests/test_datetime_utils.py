"""Datetime parsing and display contract tests (issue #62)."""

from datetime import datetime, timedelta, timezone

import pytest

from datetime_utils import (
    NaiveDatetimeError,
    day_bounds,
    format_clock_time,
    format_meeting_time,
    parse_client_datetime,
    resolve_time_zone,
    zone_label,
)

INSTANT = datetime(2026, 12, 15, 5, 0, tzinfo=timezone.utc)


def test_a_browser_time_without_an_offset_is_rejected_not_guessed():
    with pytest.raises(NaiveDatetimeError):
        parse_client_datetime("2026-07-14T10:00:00")


@pytest.mark.parametrize(
    "value",
    [
        "2026-12-15T10:30:00+05:30",  # India
        "2026-12-15T05:00:00Z",  # what Date.toISOString() sends
        "2026-12-15T05:00:00.000Z",
        "2026-12-15T00:00:00-05:00",  # New York
        "2026-12-15T16:00:00+11:00",  # Sydney, in summer time
    ],
)
def test_offset_times_keep_their_instant(value):
    parsed = parse_client_datetime(value)
    assert parsed == INSTANT
    assert parsed.utcoffset() == timedelta(0)


@pytest.mark.parametrize("value", ["", "   ", "not a date", None, 1734238800])
def test_invalid_values_are_rejected(value):
    with pytest.raises(ValueError):
        parse_client_datetime(value)


def test_server_datetimes_are_kept_and_naive_ones_are_utc():
    ist = timezone(timedelta(hours=5, minutes=30))
    assert parse_client_datetime(datetime(2026, 12, 15, 10, 30, tzinfo=ist)) == INSTANT
    assert parse_client_datetime(datetime(2026, 12, 15, 5, 0)) == INSTANT


def test_time_zone_falls_back_to_the_configured_default_then_india(monkeypatch):
    monkeypatch.delenv("DEFAULT_TIME_ZONE", raising=False)
    assert resolve_time_zone("Europe/London").key == "Europe/London"
    assert resolve_time_zone(None).key == "Asia/Kolkata"
    for unusable in ("Mars/Olympus", "../../etc/passwd", "", 42, "A" * 80):
        assert resolve_time_zone(unusable).key == "Asia/Kolkata"

    monkeypatch.setenv("DEFAULT_TIME_ZONE", "America/New_York")
    assert resolve_time_zone(None).key == "America/New_York"
    monkeypatch.setenv("DEFAULT_TIME_ZONE", "Not/AZone")
    assert resolve_time_zone(None).key == "Asia/Kolkata"


@pytest.mark.parametrize(
    ("zone", "expected"),
    [
        ("Asia/Kolkata", "Tue 15 Dec 2026, 10:30 AM IST (05:00 UTC)"),
        ("America/New_York", "Tue 15 Dec 2026, 12:00 AM EST (05:00 UTC)"),
        ("Australia/Sydney", "Tue 15 Dec 2026, 4:00 PM AEDT (05:00 UTC)"),
        ("Asia/Dubai", "Tue 15 Dec 2026, 9:00 AM UTC+04 (05:00 UTC)"),
        ("UTC", "Tue 15 Dec 2026, 5:00 AM UTC"),
    ],
)
def test_meeting_times_name_their_zone_and_utc(zone, expected):
    assert format_meeting_time(INSTANT, resolve_time_zone(zone)) == expected


def test_clock_times_and_labels_use_the_zone():
    london = resolve_time_zone("Europe/London")
    assert format_clock_time(INSTANT, london) == "5:00 AM"
    assert format_clock_time(INSTANT + timedelta(hours=8), london) == "1:00 PM"
    # Summer time changes the label as well as the clock.
    assert zone_label(datetime(2026, 7, 1, 12, tzinfo=timezone.utc).astimezone(london)) == "BST"


def test_a_day_starts_at_local_midnight():
    # 20:00 UTC on 22 December is already the 23rd in India.
    start, end = day_bounds("Asia/Kolkata", now=datetime(2026, 12, 22, 20, 0, tzinfo=timezone.utc))
    assert start.isoformat() == "2026-12-23T00:00:00+05:30"
    assert end.isoformat() == "2026-12-24T00:00:00+05:30"
    # A day with a clock change is not 24 hours long.
    start, end = day_bounds("Europe/London", now=datetime(2026, 10, 25, 12, 0, tzinfo=timezone.utc))
    assert (end.astimezone(timezone.utc) - start.astimezone(timezone.utc)).total_seconds() == 25 * 3600
