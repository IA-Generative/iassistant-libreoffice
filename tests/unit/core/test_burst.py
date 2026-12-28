"""Rafales de gestes : un worker confie des milliers de gestes au thread
principal sans réveiller la boucle d'événements pour chacun."""

import threading

import pytest

from src.mirai.core.burst import Burst, BurstClosed, BurstTimeout


class Loop:
    """La boucle d'événements du thread principal : un thread qui exécute les
    tâches postées, l'une après l'autre."""

    def __init__(self, accepts=True):
        self.posted = 0
        self.accepts = accepts
        self._tasks = []
        self._wake = threading.Condition()
        self._stop = False
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def post(self, task):
        if not self.accepts:
            return False
        with self._wake:
            self.posted += 1
            self._tasks.append(task)
            self._wake.notify()
        return True

    def _run(self):
        while True:
            with self._wake:
                while not self._tasks and not self._stop:
                    self._wake.wait()
                if self._stop:
                    return
                task = self._tasks.pop(0)
            task()

    def close(self):
        with self._wake:
            self._stop = True
            self._wake.notify()


@pytest.fixture
def loop():
    loop = Loop()
    yield loop
    loop.close()


def test_a_gesture_runs_on_the_main_thread_and_returns_its_result(loop):
    burst = Burst(loop.post)
    assert burst(threading.current_thread) is loop.thread
    assert burst(lambda: 6 * 7) == 42


def test_a_thousand_gestures_in_a_row_wake_the_loop_only_a_few_times(loop):
    burst = Burst(loop.post, turn=60)
    assert [burst(lambda i=i: i) for i in range(1000)] == list(range(1000))
    assert loop.posted == 1


def test_a_long_burst_gives_the_loop_a_turn_at_regular_intervals(loop):
    ticks = iter(range(10_000))
    burst = Burst(loop.post, turn=10, clock=lambda: next(ticks))
    for _ in range(100):
        burst(lambda: None)
    # L'horloge avance d'un cran par lecture : un tour dure une dizaine de gestes.
    assert 5 <= loop.posted <= 40


def test_between_two_turns_the_loop_is_left_alone_for_a_breath(loop):
    """Sans ce souffle, les tours postés à la suite passeraient avant la souris
    et le clavier jusqu'à la fin de la rafale."""
    ticks = iter(range(10_000))
    breaths = []
    burst = Burst(loop.post, turn=10, breath=0.04, clock=lambda: next(ticks),
                  sleep=breaths.append)
    for _ in range(100):
        burst(lambda: None)
    assert breaths and set(breaths) == {0.04}
    assert len(breaths) >= loop.posted - 1


def test_the_main_thread_never_starts_a_thread(loop, monkeypatch):
    """`Thread.start()` attend le démarrage du nouveau thread ; sur le thread
    principal de LibreOffice, cette attente peut ne jamais finir."""
    starters = []
    start = threading.Thread.start
    monkeypatch.setattr(threading.Thread, "start",
                        lambda thread: starters.append(threading.current_thread()) or start(thread))
    ticks = iter(range(10_000))
    burst = Burst(loop.post, turn=10, breath=0, clock=lambda: next(ticks))
    for _ in range(100):
        burst(lambda: None)
    assert loop.posted > 3 and loop.thread not in starters


def test_the_caller_has_its_say_on_the_main_thread_each_time_the_loop_gets_its_turn(loop):
    ticks = iter(range(10_000))
    said = []
    burst = Burst(loop.post, turn=10, breath=0, idle=0.01, clock=lambda: next(ticks),
                  before_yield=lambda: said.append(threading.current_thread()))
    for _ in range(100):
        burst(lambda: None)
    assert len(said) >= loop.posted - 1 and set(said) == {loop.thread}


def test_after_a_pause_the_next_gesture_wakes_the_loop_again(loop):
    burst = Burst(loop.post, idle=0.01)
    burst(lambda: None)
    served = threading.Event()
    # Le serveur rend la main quand plus rien ne vient.
    for _ in range(200):
        if not burst._serving:
            served.set()
            break
        threading.Event().wait(0.01)
    assert served.is_set()
    assert burst(lambda: "encore") == "encore"
    assert loop.posted == 2


def test_an_error_in_a_gesture_is_raised_in_the_worker(loop):
    burst = Burst(loop.post)
    with pytest.raises(ZeroDivisionError):
        burst(lambda: 1 / 0)
    assert burst(lambda: "la suite passe") == "la suite passe"


def test_a_main_thread_that_takes_no_gesture_is_reported_at_once():
    burst = Burst(lambda _task: False)
    with pytest.raises(BurstClosed):
        burst(lambda: None)


def test_a_held_main_thread_times_out_and_the_gesture_never_runs_afterwards():
    held = []
    ran = []
    burst = Burst(lambda task: held.append(task) or True, timeout=0.05)
    with pytest.raises(BurstTimeout):
        burst(lambda: ran.append("trop tard"))
    held[0]()        # le thread principal se libère après coup
    assert ran == []
