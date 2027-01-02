"""When the scanner scans, sleeps and sends its status messages."""
from datetime import datetime, timedelta, timezone

import pytest
import requests

import scanner
from helpers import FakeNotifier
from scanner import LiveSource, Poller, TeamNotFound, Watcher
from schedule import FAST, LIVE, OUTSIDE, SLOW, UPDATING, make_schedule

DEADLINE = datetime(2026, 12, 26, 11, tzinfo=timezone.utc)
MINUTE, HOUR = timedelta(minutes=1), timedelta(hours=1)
KICKOFFS = [DEADLINE + 1.5 * HOUR, DEADLINE + 27 * HOUR]   # one match each day


def events(final=False):
    """GW16 is over, GW17 is this one, GW18 is next. is_current is stale, as during FPL's update."""
    rows = [(16, DEADLINE - timedelta(days=7), True), (17, DEADLINE, final), (18, DEADLINE + timedelta(days=3), False)]
    return [{"id": i, "deadline_time": when.isoformat(), "finished": done, "data_checked": done,
             "is_current": i == 16} for i, when, done in rows]


def fixture(kickoff, state="to play"):
    """`state` is "to play", "on", "full time" (bonus not confirmed) or "confirmed"."""
    return {"kickoff_time": kickoff and kickoff.isoformat(), "started": state != "to play",
            "finished_provisional": state in ("full time", "confirmed"), "finished": state == "confirmed"}


def plan(now, first="to play", second="to play", final=False):
    return make_schedule(events(final), [fixture(KICKOFFS[0], first), fixture(KICKOFFS[1], second)], now)


def test_before_the_deadline_wakes_for_the_reminder():
    result = plan(DEADLINE - 24 * HOUR)
    assert (result.mode, result.scan, result.wake) == (OUTSIDE, None, DEADLINE - HOUR)


def test_deadline_passed_while_fpl_still_says_last_gameweek():
    """On 26 Dec FPL's is_current still said GW16 after GW17's deadline, so the clock decides."""
    result = plan(DEADLINE)
    assert (result.mode, result.gw, result.wake) == (UPDATING, 17, KICKOFFS[0])


def test_scans_fast_during_a_match():
    result = plan(KICKOFFS[0] + 30 * MINUTE, "on")
    assert (result.mode, result.scan) == (LIVE, FAST)


def test_scans_fast_from_kickoff_even_if_fpl_has_not_marked_it_started():
    assert plan(KICKOFFS[0]).scan == FAST


def test_slows_down_while_waiting_for_bonus():
    assert plan(KICKOFFS[0] + 2 * HOUR, "full time").scan == SLOW


def test_sleeps_overnight():
    """Nothing can change until tomorrow's match."""
    result = plan(KICKOFFS[0] + 5 * HOUR, "confirmed")
    assert (result.mode, result.scan, result.wake) == (LIVE, None, KICKOFFS[1])


def test_keeps_checking_after_the_last_match_until_final():
    """Autosubs and corrections arrive later: FPL finalises at 09:00 UK time the next day."""
    now = KICKOFFS[1] + 5 * HOUR
    assert plan(now, "confirmed", "confirmed").scan == SLOW
    assert plan(now, "confirmed", "confirmed", final=True).mode == OUTSIDE


def test_postponed_match_does_not_keep_it_scanning_fast():
    """A match 3 hours late to start has probably been called off."""
    assert plan(KICKOFFS[0] + 4 * HOUR).scan == SLOW


def test_postponed_match_without_a_new_date():
    fixtures = [fixture(KICKOFFS[0], "confirmed"), fixture(None), fixture(KICKOFFS[1])]
    result = make_schedule(events(), fixtures, KICKOFFS[0] + 5 * HOUR)
    assert (result.scan, result.wake) == (None, KICKOFFS[1])


def test_end_of_season():
    """No next deadline to wait for."""
    result = make_schedule(events()[:1], [], DEADLINE + timedelta(days=100))
    assert (result.mode, result.wake) == (OUTSIDE, None)


class FakeFPL:
    """An empty gameweek on a simulated clock, which can go down. Counts the checks it gets."""

    def __init__(self, start, down=lambda path, now: None):
        self.time, self.down = start, down
        self.final_at = KICKOFFS[1] + 16 * HOUR
        self.checks = []   # times the team's live data was fetched

    def now(self):
        return self.time

    def sleep(self, seconds):
        self.time += timedelta(seconds=seconds)

    def finished(self):
        return self.time > self.final_at + HOUR

    def get(self, path):
        status = self.down(path, self.time)
        if status is None and not path.startswith(("bootstrap", "fixtures")) and DEADLINE <= self.time < DEADLINE + 40 * MINUTE:
            status = 503   # FPL's own update
        if status:
            response = requests.Response()
            response.status_code = status
            raise requests.HTTPError(str(status), response=response)
        if path.startswith("bootstrap"):
            return {"events": events(self.time >= self.final_at), "elements": [], "game_config": {"scoring": {}},
                    "teams": [{"id": 1, "short_name": "HOM"}, {"id": 2, "short_name": "AWY"}]}
        if path.startswith("fixtures"):
            return [self.fixture(i, k) for i, k in enumerate(KICKOFFS)] if path.endswith("=17") else []
        if path.endswith("picks/"):
            return {"picks": []}
        if path.endswith("live/"):
            self.checks.append(self.time)
            return {"elements": []}
        return {}

    def fixture(self, number, kickoff):
        played = self.time - kickoff
        state = ("to play" if played < timedelta(0) else "on" if played < 2 * HOUR
                 else "full time" if played < 3 * HOUR else "confirmed")
        return {**fixture(kickoff, state), "id": number, "team_h": 1, "team_a": 2, "minutes": 0,
                "team_h_score": 0, "team_a_score": 0, "stats": []}


def run(start, **options):
    """Run the whole scanner from `start` to the end of the gameweek."""
    fpl, notifier = FakeFPL(start, **options), FakeNotifier()
    Watcher(Poller(fpl, 1), 30, 300, notifier).run()
    return fpl, [title for title, _, _ in notifier.sent]


REMINDER = "⏰ Gameweek 17 deadline in 1 hour"
PASSED = "🔒 Gameweek 17 deadline has passed"
LOADED = "✅ Gameweek 17: FPL updated, team loaded"
UNDER_WAY = "🟢 Gameweek 17 is under way"
FINAL = "🏁 Gameweek 17 is final"
STARTED = "FPL scanner started"


@pytest.mark.parametrize("start, expected", [
    pytest.param(DEADLINE - 48 * HOUR, [STARTED, REMINDER, PASSED, LOADED, UNDER_WAY, FINAL], id="two days early"),
    pytest.param(DEADLINE + 5 * MINUTE, [STARTED, LOADED, UNDER_WAY, FINAL], id="during FPL's update"),
    pytest.param(KICKOFFS[0] + 30 * MINUTE, [STARTED, FINAL], id="mid-match"),
    pytest.param(KICKOFFS[0] + 8 * HOUR, [STARTED, FINAL], id="overnight"),
])
def test_start_at_any_time(start, expected):
    """Each status message is sent once, and never for something that had already happened."""
    assert run(start)[1] == expected


def test_late_start_shows_the_real_time_left():
    """Started 20 minutes before the deadline, the reminder must not say an hour."""
    assert "⏰ Gameweek 17 deadline in 20 minutes" in run(DEADLINE - 20 * MINUTE)[1]


def test_no_comparisons_overnight():
    """Player data is not fetched between one day's bonus and the next day's kickoff."""
    fpl, _ = run(DEADLINE - HOUR)
    night = [t for t in fpl.checks if KICKOFFS[0] + 3.2 * HOUR < t < KICKOFFS[1]]
    assert fpl.checks and night == []


def test_outage_prints_one_line_however_long_it_lasts(capsys):
    down = lambda path, now: 503 if KICKOFFS[0] + 20 * MINUTE < now < KICKOFFS[0] + 50 * MINUTE else None
    run(KICKOFFS[0] + 5 * MINUTE, down=down)
    output = capsys.readouterr().out
    assert (output.count("FPL is unavailable"), output.count("FPL is available again")) == (1, 1)


def test_fpl_down_when_the_scanner_starts():
    """This crashed on 26 Dec. It should wait, then carry on as normal."""
    start = DEADLINE - 3 * HOUR
    _, sent = run(start, down=lambda path, now: 503 if now < start + 10 * MINUTE else None)
    assert sent[:2] == [STARTED, REMINDER]


def test_wrong_team_id_stops_the_scanner():
    """Only a 404 means the ID is wrong; a 503 just means FPL is busy."""
    with pytest.raises(TeamNotFound):
        run(KICKOFFS[0], down=lambda path, now: 404 if path == "entry/1/" else None)


class FakeSession:
    """Answers with `replies` in turn, and counts the requests."""

    def __init__(self, *replies):
        self.replies, self.requests = list(replies), 0

    def get(self, url, timeout):
        self.requests += 1
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def close(self):
        pass


def reply(status):
    response = requests.Response()
    response.status_code, response._content = status, b'{"ok": true}'
    return response


RESET = requests.ConnectionError("Connection reset by peer")


def test_reconnects_straight_away_after_a_reset():
    """A connection left open between checks can be closed while idle. This printed "FPL is
    unavailable" dozens of times in gameweek 18, and cost a minute at kickoff."""
    source = LiveSource()
    source.session = FakeSession(RESET, reply(200))
    assert source.get("fixtures/") == {"ok": True}


@pytest.mark.parametrize("replies, error, attempts", [
    ((RESET, RESET), requests.ConnectionError, 2),
    ((reply(503),), requests.HTTPError, 1),
    ((requests.ReadTimeout(),), requests.ReadTimeout, 1),
])
def test_real_problems_are_still_reported(replies, error, attempts):
    """It tries again only once, and only when the connection failed: not when FPL answers
    that it is unavailable, or takes too long."""
    source = LiveSource()
    source.session = FakeSession(*replies)
    with pytest.raises(error):
        source.get("fixtures/")
    assert source.session.requests == attempts


def test_sleep_notices_when_the_laptop_was_asleep(monkeypatch):
    """The clock jumps ahead during a long sleep: it must wake within a minute, not sleep the rest."""
    clock, naps = [0], []

    def nap(seconds):
        naps.append(seconds)
        clock[0] += 5000 if len(naps) == 2 else seconds

    monkeypatch.setattr(scanner.time, "time", lambda: clock[0])
    monkeypatch.setattr(scanner.time, "sleep", nap)
    LiveSource().sleep(3600)
    assert naps == [60, 60]
