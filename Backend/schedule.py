"""Works out where the gameweek is, and when the scanner next has something to do.

No network, clock or sleeping here: the caller passes in FPL's data and the time.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta

OUTSIDE = "outside"     # the last gameweek is final and the next deadline has not passed
UPDATING = "updating"   # the deadline has passed but the first match has not kicked off
LIVE = "live"           # from the first kickoff until FPL marks the gameweek final

FAST = "fast"   # a match is on
SLOW = "slow"   # only waiting for FPL to confirm bonus points or finalise the gameweek

REMINDER = timedelta(hours=1)   # how long before the deadline to send the reminder
NO_SHOW = timedelta(hours=3)    # a match this late to start has probably been postponed


@dataclass
class Schedule:
    mode: str
    gw: int = None              # the latest gameweek whose deadline has passed
    scan: str = None            # FAST, SLOW, or None when nothing can change
    wake: datetime = None       # the next kickoff, deadline or reminder
    first_kickoff: datetime = None
    next_gw: int = None
    deadline: datetime = None   # of next_gw


def parse(text):
    return datetime.fromisoformat(text)


def current_gameweek(events, now):
    """Goes by the deadline, because FPL's is_current only moves on after its update."""
    passed = [e for e in events if parse(e["deadline_time"]) <= now]
    return max(passed, key=lambda e: e["deadline_time"], default=None)


def make_schedule(events, fixtures, now):
    """`fixtures` are the ones in current_gameweek()."""
    event = current_gameweek(events, now)
    upcoming = min((e for e in events if parse(e["deadline_time"]) > now),
                   key=lambda e: e["deadline_time"], default=None)
    result = Schedule(OUTSIDE, gw=event["id"] if event else None)
    wakes = []
    if upcoming:
        result.next_gw, result.deadline = upcoming["id"], parse(upcoming["deadline_time"])
        wakes += [result.deadline - REMINDER, result.deadline]

    if event and not (event["finished"] and event["data_checked"]):
        kickoffs = [parse(f["kickoff_time"]) for f in fixtures if f["kickoff_time"]]
        wakes += kickoffs
        result.first_kickoff = min(kickoffs, default=None)
        begun = any(f["started"] for f in fixtures) or any(k <= now for k in kickoffs)
        result.mode = LIVE if begun else UPDATING
        if begun:
            result.scan = scan_speed(fixtures, now)
    result.wake = min((w for w in wakes if w > now), default=None)
    return result


def scan_speed(fixtures, now):
    unfinished = [f for f in fixtures if not f["finished"]]
    if not unfinished:
        return SLOW   # the last match is over, but the gameweek is not final yet
    if any(is_on(f, now) for f in unfinished):
        return FAST
    # Full time, but the bonus is not confirmed; or a match that never started
    due = any(f["started"] or (f["kickoff_time"] and parse(f["kickoff_time"]) <= now) for f in unfinished)
    return SLOW if due else None


def is_on(fixture, now):
    if fixture["started"]:
        return not fixture["finished_provisional"]
    if not fixture["kickoff_time"]:
        return False
    return timedelta(0) <= now - parse(fixture["kickoff_time"]) < NO_SHOW
