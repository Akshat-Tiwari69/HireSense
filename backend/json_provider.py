"""JSON responses that write dates as ISO 8601, which every browser parses the same way."""

from datetime import date, datetime, timezone

from flask.json.provider import DefaultJSONProvider


class IsoJSONProvider(DefaultJSONProvider):
    """Flask's JSON provider, except that dates and datetimes are ISO 8601.

    Flask's default writes them as HTTP dates ("Tue, 15 Dec 2026 05:00:00 GMT").
    A datetime without a time zone is UTC, as it was for those HTTP dates.
    """

    @staticmethod
    def default(o):
        if isinstance(o, datetime):
            return (o if o.tzinfo is not None else o.replace(tzinfo=timezone.utc)).isoformat()
        if isinstance(o, date):
            return o.isoformat()
        return DefaultJSONProvider.default(o)
