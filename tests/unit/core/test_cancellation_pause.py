"""Pause and cancel abort the unit in flight, and still release waiters."""

import threading
import time

from akin_video_finder.core.models import CancellationToken


def test_wait_if_paused_blocks_until_resume():
    token = CancellationToken()
    reached = threading.Event()
    released = threading.Event()

    def worker() -> None:
        reached.set()
        token.wait_if_paused()
        released.set()

    token.pause()
    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    assert reached.wait(1.0)
    time.sleep(0.05)
    assert not released.is_set()

    token.resume()
    assert released.wait(1.0)
    thread.join(1.0)
    assert not thread.is_alive()


def test_cancel_wakes_a_paused_worker():
    token = CancellationToken()
    released = threading.Event()

    def worker() -> None:
        token.wait_if_paused()
        released.set()

    token.pause()
    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    time.sleep(0.05)
    assert not released.is_set()

    token.cancel()
    assert released.wait(1.0)
    thread.join(1.0)
    assert not thread.is_alive()
    assert token.is_cancelled()
    assert not token.is_paused()


def test_is_paused_is_false_after_cancel():
    token = CancellationToken()
    token.pause()
    assert token.is_paused()
    token.cancel()
    assert not token.is_paused()


def test_pause_fires_the_watch_of_the_unit_in_flight():
    token = CancellationToken()
    fired = []

    with token.watch_interrupt(lambda: fired.append(True)) as watch:
        assert not watch.interrupted
        token.pause()
        assert watch.interrupted
        assert fired == [True]

    token.resume()


def test_cancel_fires_the_watch_of_the_unit_in_flight():
    token = CancellationToken()
    fired = []

    with token.watch_interrupt(lambda: fired.append(True)) as watch:
        token.cancel()
        assert watch.interrupted
        assert fired == [True]


def test_a_watch_started_while_paused_fires_at_once():
    # The pause can land between a worker's boundary check and the child
    # spawning; the watch itself must close that window
    token = CancellationToken()
    token.pause()
    fired = []

    with token.watch_interrupt(lambda: fired.append(True)) as watch:
        assert watch.interrupted
        assert fired == [True]

    token.resume()


def test_a_finished_watch_is_not_fired_later():
    token = CancellationToken()
    fired = []

    with token.watch_interrupt(lambda: fired.append(True)):
        pass
    token.pause()

    assert fired == []


def test_is_interrupted_covers_pause_and_cancel():
    token = CancellationToken()
    assert not token.is_interrupted()
    token.pause()
    assert token.is_interrupted()
    token.resume()
    assert not token.is_interrupted()
    token.cancel()
    assert token.is_interrupted()
