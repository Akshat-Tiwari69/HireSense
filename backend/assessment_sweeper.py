"""Close assessments that candidates abandoned mid-way.

The time limit is otherwise enforced only when the candidate's browser calls
back. Without this sweep, an assessment whose tab was closed stays
``in_progress`` forever and its candidate can never move on (issue #59).

The sweep runs as a background task in the gunicorn worker, so it ships with
ordinary application deploys. Do not start gunicorn with ``--preload``: the app
would then be imported in the arbiter. ``finalize_assessment`` locks the assessment row
and is idempotent, so a sweep racing the candidate's own completion, or a
second worker, is safe. Answer writes after the deadline are already refused.
"""

from __future__ import annotations

import logging
import os
from typing import Callable

from assessment_db import (
    AssessmentStateError,
    finalize_assessment,
    find_overdue_assessment_ids,
    void_unanswered_assessment,
)
from websocket_server import announce_assessment_ended

logger = logging.getLogger(__name__)

SWEEP_INTERVAL_SECONDS = 60
# Let the candidate's own submit-on-timeout finish first.
GRACE_SECONDS = 60

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}

# Assessments whose data cannot be scored; retrying them every minute only
# repeats the same error, so they are skipped until the worker restarts.
_unscorable: set[int] = set()


def _close(assessment_id: int) -> None:
    """Score an abandoned assessment, or void it if it never got questions."""
    try:
        finalize_assessment(assessment_id)
    except AssessmentStateError:
        if not void_unanswered_assessment(assessment_id):
            raise
        logger.warning(
            "[SWEEP] Assessment %s never received questions; it was voided and "
            "shows as expired so the candidate can be rescheduled",
            assessment_id,
        )


def sweep_overdue_assessments() -> int:
    """Close every assessment past its time limit; return how many closed."""
    closed = 0
    for assessment_id in find_overdue_assessment_ids(grace_seconds=GRACE_SECONDS):
        if assessment_id in _unscorable:
            continue
        try:
            _close(assessment_id)
        except AssessmentStateError as error:
            _unscorable.add(assessment_id)
            logger.warning(
                "[SWEEP] Assessment %s could not be finalized: %s", assessment_id, error
            )
        except Exception:
            logger.exception("[SWEEP] Failed to finalize assessment %s", assessment_id)
        else:
            announce_assessment_ended(assessment_id)
            closed += 1
    if closed:
        logger.info("[SWEEP] Closed %s abandoned assessment(s)", closed)
    return closed


def run_forever(sleep: Callable[[float], object]) -> None:
    """Sweep, then wait; never let one failure stop the loop."""
    while True:
        try:
            sweep_overdue_assessments()
        except Exception:
            logger.exception("[SWEEP] Assessment sweep failed")
        sleep(SWEEP_INTERVAL_SECONDS)


def sweeper_should_run(environ=os.environ) -> bool:
    """Run inside the gunicorn worker unless ASSESSMENT_SWEEPER_ENABLED says otherwise.

    Tests, maintenance scripts and the demo seeder import the app without
    gunicorn, so they never start a sweep unless they opt in.
    """
    flag = str(environ.get("ASSESSMENT_SWEEPER_ENABLED", "")).strip().lower()
    if flag in _FALSE:
        return False
    if flag in _TRUE:
        return True
    return str(environ.get("SERVER_SOFTWARE", "")).startswith("gunicorn/")


def start_sweeper(sio, environ=os.environ) -> bool:
    """Start the sweep as a Socket.IO background task when it should run."""
    if not sweeper_should_run(environ):
        return False
    sio.start_background_task(run_forever, sio.sleep)
    logger.info("[SWEEP] Abandoned-assessment sweep every %ss", SWEEP_INTERVAL_SECONDS)
    return True
