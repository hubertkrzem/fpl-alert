"""Alerts reach Telegram in order, survive problems, and never reveal the bot token.

Nothing here contacts Telegram: requests.post is replaced throughout.
"""
import pytest
import requests

import notify
from notify import TelegramNotifier

TOKEN = "123:SECRET"


class Reply:
    def __init__(self, status, retry_after=None):
        self.status_code, self.ok, self.text = status, status < 400, ""
        self.body = {"parameters": {"retry_after": retry_after}} if retry_after else {}

    def json(self):
        return self.body

    def raise_for_status(self):
        raise requests.HTTPError(f"{self.status_code} for https://api.telegram.org/bot{TOKEN}/sendMessage")


class FakeTelegram:
    """Answers with `replies` in turn, then accepts everything. Also a clock that sleeping moves."""

    def __init__(self):
        self.replies, self.delivered, self.time = [], [], 1000

    def post(self, url, json, timeout):
        reply = self.replies.pop(0) if self.replies else Reply(200)
        if isinstance(reply, Exception):
            raise reply
        if reply.ok:
            self.delivered.append((self.time, json))
        return reply

    def texts(self):
        return [message["text"].split("</b>")[0][3:] for _, message in self.delivered]


@pytest.fixture
def telegram(monkeypatch):
    fake = FakeTelegram()
    monkeypatch.setattr(notify.requests, "post", fake.post)
    monkeypatch.setattr(notify.time, "monotonic", lambda: fake.time)
    monkeypatch.setattr(notify.time, "sleep", lambda seconds: setattr(fake, "time", fake.time + seconds))
    return fake


@pytest.fixture
def notifier(telegram):
    return TelegramNotifier(TOKEN, 7, 1)


def test_sent_in_order_one_per_second(telegram, notifier):
    """Telegram allows about one message a second in a chat."""
    for name in "abc":
        notifier.add(name, "")
    notifier.send_waiting()
    times = [when for when, _ in telegram.delivered]
    assert telegram.texts() == ["a", "b", "c"]
    assert all(later - earlier >= 1 for earlier, later in zip(times, times[1:]))


def test_waits_as_long_as_telegram_asks(telegram, notifier):
    """Ignoring this lost alerts in an early version: nothing is sent, or dropped, until the time is up."""
    telegram.replies = [Reply(429, retry_after=90)]
    notifier.add("goal", "")
    notifier.send_waiting()
    telegram.time += 60
    notifier.send_waiting()
    assert telegram.delivered == [] and len(notifier.waiting) == 1
    telegram.time += 31
    notifier.send_waiting()
    assert telegram.texts() == ["goal"]


@pytest.mark.parametrize("problem", [requests.ConnectionError(f"no route to bot{TOKEN}"), Reply(502)])
def test_kept_and_retried_after_a_failure(telegram, notifier, problem, capsys):
    """A lost connection or a Telegram fault keeps the order, and the token stays out of the console."""
    telegram.replies = [problem]
    notifier.add("first", "")
    notifier.add("second", "")
    notifier.send_waiting()
    assert telegram.delivered == []
    notifier.send_waiting()
    assert telegram.texts() == ["first", "second"]
    output = capsys.readouterr().out
    assert TOKEN not in output and "<token>" in output


def test_one_rejected_message_does_not_block_the_rest(telegram, notifier):
    """Telegram will never accept a bad message, so retrying it forever would stop everything."""
    telegram.replies = [Reply(400)]
    notifier.add("bad", "")
    notifier.add("good", "")
    notifier.send_waiting()
    assert telegram.texts() == ["good"] and notifier.waiting == []


def test_special_characters_are_escaped(telegram, notifier):
    """Messages are HTML, so a stray < or & would get them rejected."""
    notifier.add("A <b> & C", "x < y")
    notifier.send_waiting()
    assert telegram.delivered[0][1]["text"] == "<b>A &lt;b&gt; &amp; C</b>\nx &lt; y"


def test_silent_alerts_make_no_sound(telegram, notifier):
    notifier.add("quiet", "", silent=True)
    notifier.add("loud", "")
    notifier.send_waiting()
    assert [message["disable_notification"] for _, message in telegram.delivered] == [True, False]


def test_unsent_alerts_go_out_before_exiting(telegram, notifier):
    telegram.replies = [Reply(429, retry_after=90)]
    notifier.add("last goal", "")
    notifier.finish()
    assert telegram.texts() == ["last goal"]
