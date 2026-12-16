"""One code-runner call at a time per candidate."""

import threading
import time

import pytest

from code_runner_turns import RunnerTurnBusy, active_turns, runner_turn


def test_a_turn_is_exclusive_per_key():
    with runner_turn([("assessment", 1)]):
        with pytest.raises(RunnerTurnBusy):
            with runner_turn([("assessment", 1)]):
                pass
        # Another candidate is not affected.
        with runner_turn([("assessment", 2)]):
            pass

    assert active_turns() == 0


def test_a_waiting_request_gets_the_turn_when_it_is_released():
    holding = threading.Event()
    release = threading.Event()

    def hold():
        with runner_turn([("assessment", 1)]):
            holding.set()
            release.wait(5)

    holder = threading.Thread(target=hold)
    holder.start()
    assert holding.wait(5)
    threading.Timer(0.1, release.set).start()

    started = time.monotonic()
    with runner_turn([("assessment", 1)], wait_seconds=5):
        waited = time.monotonic() - started
    holder.join(5)

    assert 0.05 < waited < 5
    assert active_turns() == 0


def test_waiting_gives_up_after_the_limit():
    with runner_turn([("assessment", 1)]):
        started = time.monotonic()
        with pytest.raises(RunnerTurnBusy):
            with runner_turn([("assessment", 1)], wait_seconds=0.1):
                pass
        assert time.monotonic() - started >= 0.09

    assert active_turns() == 0


def test_every_key_must_be_free_and_a_partial_claim_is_released():
    with runner_turn([("client", "203.0.113.9")]):
        with pytest.raises(RunnerTurnBusy):
            with runner_turn([("assessment", 1), ("client", "203.0.113.9")]):
                pass
        # The assessment key taken before the failure was given back.
        with runner_turn([("assessment", 1)]):
            pass

    assert active_turns() == 0


def test_an_error_inside_the_turn_releases_it():
    with pytest.raises(ValueError):
        with runner_turn([("assessment", 1)]):
            raise ValueError("runner failed")

    with runner_turn([("assessment", 1)]):
        pass
    assert active_turns() == 0
