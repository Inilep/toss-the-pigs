import threading
import time

import pytest

from dashboard import watcher as module
from dashboard.client import ServiceError
from dashboard.watcher import Watched, Watcher

DOWN = ServiceError("isn't answering", "Nothing is listening.")
SLOW = ServiceError("isn't answering", "No answer in time.", busy=True)
REFUSED = ServiceError("refused the dashboard", "Check the key.", certain=True)


class Fake:
    """A service that gives the listed answers in turn, then repeats the last one."""

    every = 1000
    rest = 10

    def __init__(self, *answers, name="fake", delay=0):
        self.id = self.name = name
        self.answers = list(answers)
        self.delay = delay
        self.asked = 0

    def fetch(self):
        self.asked += 1
        time.sleep(self.delay)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


def watched(*answers):
    return Watched(Fake(*answers), threading.Condition())


def test_starts_out_waiting():
    assert watched("news").report.waiting


def test_one_missed_answer_is_not_an_alarm():
    w = watched("news", DOWN, "more news")
    assert w.check() == 1000
    assert w.check() == module.RECHECK
    assert (w.report.data, w.report.error) == ("news", None)
    assert w.check() == 1000
    assert w.report.data == "more news"


def test_two_missed_answers_are():
    w = watched("news", DOWN)
    for _ in range(4):
        w.check()
    assert w.report.data is None and w.report.error is DOWN
    first_noticed = w.report.since
    w.check()
    assert w.report.since == first_noticed  # "down for" counts from the first miss


def test_a_service_that_took_too_long_is_given_time():
    """Two requests with a token it doesn't know, at a time when plex.tv is down, are enough to stop all of Plex."""
    w = watched("news", SLOW)
    w.service.every = 5
    w.check()
    assert w.check() == 45 and w.report.data == "news"
    assert w.check() == 45 and w.report.error is SLOW


def test_trouble_at_the_start_is_reported_at_once():
    w = watched(DOWN)
    w.check()
    assert w.report.error is DOWN
    assert w.report.since is None  # it may have been down for days already


def test_a_refused_key_is_reported_at_once_and_not_tried_again_soon():
    w = watched("news", REFUSED)
    w.service.every = 5
    w.check()
    assert w.check() == module.AWAY_EVERY
    assert w.report.error is REFUSED


def test_recovery_clears_the_trouble():
    w = watched("news", DOWN, DOWN, "news", DOWN)
    w.check(), w.check(), w.check()
    before = w.report.since
    w.check()
    assert w.report.error is None and w.report.since is None
    w.check(), w.check()
    assert w.report.since > before


def test_a_service_that_takes_its_time_is_asked_less_often():
    w = Watched(Fake("news", delay=0.05), threading.Condition())
    w.service.every = 0.1
    assert 0.5 <= w.check() < 1
    w.service.rest = 100
    assert 5 <= w.check() < 10


def test_but_never_so_rarely_that_trouble_goes_unnoticed(monkeypatch):
    monkeypatch.setattr(module, "MOST", 2)
    w = Watched(Fake("news", DOWN, delay=0.05), threading.Condition())
    w.service.every, w.service.rest = 0.1, 100
    assert w.check() == 2
    w.check()
    assert w.check() == 0.1  # someone waiting for it to come back shouldn't have to wait long


def test_a_surprise_becomes_a_message_and_a_log_entry(caplog):
    w = watched(KeyError("records"))
    w.check()
    assert "didn't understand" in w.report.error.title
    assert "KeyError" in caplog.text


@pytest.fixture
def run():
    def start(*services):
        w = Watcher(list(services))
        w.start()
        return w
    return start


def test_a_returning_viewer_gets_fresh_news(run):
    service = Fake("old", "new")
    w = run(service)
    time.sleep(0.1)
    assert service.asked == 1
    assert w.look()["fake"].data == "new"
    asked = service.asked
    assert w.look()["fake"].data == "new"  # still looking: answered from memory
    assert service.asked == asked


def test_a_slow_service_does_not_hold_up_the_rest(run, monkeypatch):
    monkeypatch.setattr(module, "PATIENCE", 0.3)
    w = run(Fake("quick", name="quick"), Fake("slow", name="slow", delay=5))
    began = time.monotonic()
    reports = w.look()
    assert time.monotonic() - began < 1
    assert reports["quick"].data == "quick" and reports["slow"].waiting


def test_checks_are_rare_when_nobody_is_looking(run, monkeypatch):
    monkeypatch.setattr(module, "AWAY_AFTER", 0.2)
    monkeypatch.setattr(module, "AWAY_EVERY", 60)
    service = Fake("news")
    service.every = 0.03
    w = run(service)
    w.look()
    time.sleep(0.6)
    asked = service.asked
    assert asked > 3
    time.sleep(0.4)
    assert service.asked == asked
