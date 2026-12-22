"""Refusals whose text is written for the person who made the request.

Only these messages may reach a browser. Python and its libraries raise
ValueError and PermissionError too, with text about files, queries or code, so
the text of an exception is never sent as it is: use public_message().
"""

import logging

logger = logging.getLogger(__name__)

GENERIC_MESSAGE = "The request has a value that cannot be used."


class PublicError(Exception):
    """A refusal; ``message`` is safe to show."""

    def __init__(self, message):
        super().__init__(message)
        self.message = message


class InputError(PublicError, ValueError):
    """The request holds a value that cannot be used."""


class AccessRefused(PublicError, PermissionError):
    """The account may not do this."""


def public_message(error):
    """The text to answer with. An unplanned error is logged, not shown."""
    if isinstance(error, PublicError):
        return error.message
    logger.warning("A request was refused by an unplanned %s", type(error).__name__, exc_info=error)
    return GENERIC_MESSAGE
