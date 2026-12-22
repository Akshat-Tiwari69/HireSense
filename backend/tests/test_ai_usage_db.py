"""AI requests are recorded and the monthly budget reads them, on a real PostgreSQL (#86).

Skipped unless HIRESENSE_TEST_DATABASE_URL and HIRESENSE_TEST_APP_DATABASE_URL
name a database with the current schema whose name ends in _ci or _test.
"""

import os
import re
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import psycopg2
import pytest

import ai_provider

OWNER_URL = os.environ.get("HIRESENSE_TEST_DATABASE_URL", "")
APP_URL = os.environ.get("HIRESENSE_TEST_APP_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not (OWNER_URL and APP_URL),
    reason="set HIRESENSE_TEST_DATABASE_URL and HIRESENSE_TEST_APP_DATABASE_URL to run these tests",
)


def _sql(query, params=()):
    connection = psycopg2.connect(OWNER_URL)
    try:
        with connection, connection.cursor() as cursor:
            cursor.execute(query, params)
            return cursor.fetchall() if cursor.description else None
    finally:
        connection.close()


@pytest.fixture(autouse=True)
def usage_table(monkeypatch):
    name = _sql("SELECT current_database()")[0][0]
    if not re.search(r"_(ci|test)$", name):
        pytest.fail(f"Refusing to write test rows to {name!r}; use a *_ci or *_test database")
    monkeypatch.setenv("DATABASE_URL", APP_URL)
    monkeypatch.delenv("OPENAI_PRICES", raising=False)
    import db_config

    monkeypatch.setattr(db_config, "_connection_pool", None)
    monkeypatch.setattr(db_config, "_pool_slots", None)
    _sql("DELETE FROM ai_usage")
    yield
    if db_config._connection_pool is not None:
        db_config._connection_pool.closeall()
    _sql("DELETE FROM ai_usage")


def _usage(tokens):
    return SimpleNamespace(prompt_tokens=tokens, completion_tokens=tokens)


def test_requests_add_up_to_this_months_spending(monkeypatch):
    ai_provider._record("resume_facts", "gpt-6-luna", "ok", time.monotonic(), _usage(1_000_000))
    ai_provider._record("resume_facts", "gpt-9-unknown", "failed", time.monotonic())
    _sql("INSERT INTO ai_usage (task, model, outcome, cost_usd, created_at) VALUES "
         "('resume_facts', 'gpt-6-luna', 'ok', 50, date_trunc('month', now()) - interval '2 days')")

    assert _sql("SELECT outcome, input_tokens, output_tokens, cost_usd FROM ai_usage ORDER BY id") == [
        ("ok", 1_000_000, 1_000_000, Decimal("0.600000")), ("failed", 0, 0, None),
        ("ok", 0, 0, Decimal("50.000000")),
    ]
    assert ai_provider.spent_this_month() == Decimal("0.6")

    monkeypatch.setenv("AI_MONTHLY_BUDGET_USD", "0.61")
    ai_provider._require_budget("gpt-6-luna")
    monkeypatch.setenv("AI_MONTHLY_BUDGET_USD", "0.6")
    with pytest.raises(ai_provider.AIUnavailable):
        ai_provider._require_budget("gpt-6-luna")


def test_rows_older_than_13_months_are_removed():
    from data_retention import run_retention

    now = datetime.now(timezone.utc)
    for days in (390, 400):
        _sql("INSERT INTO ai_usage (task, model, outcome, created_at) VALUES (%s, 'm', 'ok', %s)",
             (str(days), now - timedelta(days=days)))
    run_retention(now=now, environ={"RETENTION_EVIDENCE_DAYS": "0", "RETENTION_RESUME_DAYS": "0"})
    assert _sql("SELECT task FROM ai_usage") == [("390",)]
