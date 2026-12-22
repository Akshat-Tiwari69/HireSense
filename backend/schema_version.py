"""The database schema version this release needs, for the readiness check.

Merges to main deploy automatically, but migrations are an administrator step
(``backend/scripts/run_migration.py --upgrade``). A release that needs a
migration the database lacks reports not ready, so the deploy script rolls it
back instead of serving errors.
"""

import logging


logger = logging.getLogger(__name__)

# The newest migration in database/migrations. database/validate_schema.py fails
# when they differ, so adding a migration always raises this.
REQUIRED_SCHEMA_VERSION = 11

# A database installed before migrations were tracked has no history table. It
# counts as the baseline; --upgrade refuses it (see database/README.md).
BASELINE_SCHEMA_VERSION = 1


def database_schema_version(cursor):
    """The newest migration recorded in the database."""
    cursor.execute("SELECT to_regclass('schema_migrations') IS NOT NULL")
    if not cursor.fetchone()[0]:
        return BASELINE_SCHEMA_VERSION
    cursor.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations")
    return cursor.fetchone()[0]


def schema_readiness(cursor):
    """Return the schema state (current, ahead, behind or unknown) and whether to serve.

    A database ahead of the release is fine: migrations keep the previous
    release working, so rolling back stays possible.
    """
    try:
        version = database_schema_version(cursor)
    except Exception:
        logger.warning("Readiness could not read the database schema version", exc_info=True)
        return "unknown", REQUIRED_SCHEMA_VERSION <= BASELINE_SCHEMA_VERSION
    if version < REQUIRED_SCHEMA_VERSION:
        logger.warning(
            "The database schema is at version %s but this release needs version %s; "
            "run backend/scripts/run_migration.py --upgrade",
            version,
            REQUIRED_SCHEMA_VERSION,
        )
        return "behind", False
    return ("current" if version == REQUIRED_SCHEMA_VERSION else "ahead"), True
