"""Only text written for people reaches a browser when a request is refused."""

import ast
from pathlib import Path

import pytest

from assessment_db import AssessmentStateError
from listing import ListQueryError
from permissions import SectorScopeError
from public_errors import GENERIC_MESSAGE, AccessRefused, InputError, public_message

BACKEND = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize(
    "refusal", [InputError, AccessRefused, AssessmentStateError, ListQueryError, SectorScopeError]
)
def test_a_refusal_shows_its_message(refusal):
    assert public_message(refusal("Pick another time")) == "Pick another time"


def test_refusals_are_still_caught_as_the_built_in_errors():
    assert issubclass(InputError, ValueError)
    assert issubclass(AccessRefused, PermissionError)


@pytest.mark.parametrize(
    "error",
    [
        ValueError("A string literal cannot contain NUL (0x00) characters."),
        PermissionError(13, "Permission denied", "/opt/hiresense/shared/uploads"),
        TypeError("int() argument must be a string"),
    ],
)
def test_a_library_error_is_logged_but_not_shown(error, caplog):
    assert public_message(error) == GENERIC_MESSAGE
    assert type(error).__name__ in caplog.text


def _shown_values(tree):
    """What the code puts under "message" in a dict, or passes to _error()."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) and key.value == "message":
                    yield value
        elif isinstance(node, ast.Call) and getattr(node.func, "id", None) == "_error":
            yield from node.args[:1]


def test_no_route_answers_with_the_text_of_an_exception():
    found = []
    for path in sorted(BACKEND.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        caught = {
            node.name for node in ast.walk(tree) if isinstance(node, ast.ExceptHandler) and node.name
        }
        for value in _shown_values(tree):
            for node in ast.walk(value):
                if (
                    isinstance(node, ast.Call)
                    and getattr(node.func, "id", None) in {"str", "repr"}
                    and getattr(node.args[0], "id", None) in caught
                ):
                    found.append(f"{path.name}:{node.lineno}")
    assert found == []
