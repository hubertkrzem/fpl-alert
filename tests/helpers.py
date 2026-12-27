"""A small invented match for the tests, and a way to see which alerts the scanner sends.

HOM play AWY. Your team is Keeper, Defender, Midfielder, Forward and Captain, who all play
for HOM, with Benched (a HOM defender) on your FPL bench. Rival plays for AWY and is not in
your team; he is always on the pitch, so his minutes are the match clock.
"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from demo import stat_points
from scanner import FAST, LIVE, Snapshot, Watcher, by_id
from schedule import Schedule

DATA = Path(__file__).parent / "data"
KICKOFF = datetime(2026, 12, 26, 15, tzinfo=timezone.utc)
NAMES = ["Keeper", "Defender", "Midfielder", "Forward", "Captain", "Benched", "Rival"]
POSITION = {"Keeper": "GKP", "Defender": "DEF", "Midfielder": "MID", "Forward": "FWD",
            "Captain": "FWD", "Benched": "DEF", "Rival": "MID"}
MULTIPLIER = {"Captain": 2, "Benched": 0}
SCORING = {
    "short_play": 1, "long_play": 2, "assists": 3, "saves": 1, "penalties_saved": 5,
    "penalties_missed": -2, "yellow_cards": -1, "red_cards": -3, "own_goals": -2, "bonus": 1,
    "goals_scored": {"GKP": 10, "DEF": 6, "MID": 5, "FWD": 4},
    "clean_sheets": {"GKP": 4, "DEF": 4, "MID": 1, "FWD": 0},
    "goals_conceded": {"GKP": -1, "DEF": -1, "MID": 0, "FWD": 0},
    "defensive_contribution": {"GKP": 0, "DEF": 2, "MID": 2, "FWD": 2},
}
STATS = ["minutes", "goals_scored", "assists", "clean_sheets", "goals_conceded", "own_goals",
         "penalties_saved", "penalties_missed", "yellow_cards", "red_cards", "saves",
         "defensive_contribution"]


def match(clock, score=(0, 0), full_time=False, confirmed=False, bps=None, bonus=None,
          benched_in=False, double_gameweek=False, **players):
    """What FPL's data says at one moment.

    `players` gives the stats that matter, such as Defender={"minutes": 56}. Anyone not
    mentioned has not played, so they send no alerts of their own.
    """
    players = {"Rival": {"minutes": clock}, **players}
    live = {}
    for player_id, name in enumerate(NAMES, start=1):
        given = players.get(name, {})
        stats = {**dict.fromkeys(STATS, 0), "starts": 1 if given.get("minutes") else 0, "bps": 0, **given}
        breakdown = []
        for stat in STATS:
            points = stat_points(stat, stats[stat], POSITION[name], SCORING)
            if points or stat == "minutes":   # FPL leaves out anything worth no points
                breakdown.append({"identifier": stat, "value": stats[stat], "points": points})
        explain = [{"fixture": 1, "stats": breakdown}]
        if double_gameweek:
            explain.append({"fixture": 2, "stats": [{"identifier": "minutes", "value": 0, "points": 0}]})
        live[player_id] = {"id": player_id, "stats": stats, "explain": explain}

    def fixture_stat(identifier, values):
        return {"identifier": identifier, "a": [], "h": [
            {"element": NAMES.index(name) + 1, "value": value} for name, value in (values or {}).items()]}

    fixture = {"id": 1, "team_h": 1, "team_a": 2, "team_h_score": score[0], "team_a_score": score[1],
               "started": True, "finished_provisional": full_time or confirmed, "finished": confirmed,
               "minutes": clock, "kickoff_time": KICKOFF.isoformat(),
               "stats": [fixture_stat("bps", bps), fixture_stat("bonus", bonus)]}
    picks = [{"element": i, "position": i, "multiplier": MULTIPLIER.get(name, 1),
              "is_captain": name == "Captain", "is_vice_captain": False}
             for i, name in enumerate(NAMES[:-1], start=1)]
    if benched_in:
        picks[5]["multiplier"], picks[3]["multiplier"] = 1, 0
    return Snapshot(
        gw=1, picks=picks, live=live, fixtures={1: fixture},
        players={i: {"id": i, "web_name": name, "code": i, "team": 2 if name == "Rival" else 1,
                     "element_type": ["GKP", "DEF", "MID", "FWD"].index(POSITION[name]) + 1}
                 for i, name in enumerate(NAMES, start=1)},
        teams={1: {"short_name": "HOM"}, 2: {"short_name": "AWY"}}, scoring=SCORING)


class FakeNotifier:
    """Keeps the alerts instead of sending them to Telegram."""
    team_id = 1

    def __init__(self):
        self.sent = []      # (title, body, silent)
        self.waiting = []

    def add(self, title, body="", silent=False, click=None, player=None):
        self.sent.append((title, body, silent))

    def send_waiting(self):
        pass

    def finish(self):
        pass


class FakePoller:
    """Hands the scanner a list of prepared snapshots, one per check."""

    def __init__(self, snapshots):
        self.source = self
        self.snapshot = iter(snapshots).__next__

    def now(self):
        return KICKOFF


def scan(*snapshots):
    """Run the real scanner over the snapshots and return its notifier.

    The first snapshot is the starting point, as when the scanner starts mid-match.
    """
    notifier = FakeNotifier()
    watcher = Watcher(FakePoller(snapshots), 30, 300, notifier)
    watcher.schedule = Schedule(LIVE, gw=1, scan=FAST)
    for _ in snapshots:
        watcher.scan()
    return notifier


def alerts(*snapshots):
    """The titles of the alerts sent, in order."""
    return [title for title, _, _ in scan(*snapshots).sent]


def alerts_with_detail(*snapshots):
    """The titles, each with the first line of its message."""
    return [(title, body.split("\n")[0].split(" · ")[0]) for title, body, _ in scan(*snapshots).sent]


def recording(name):
    """Snapshots from a real match, cut from a --record file."""
    data = json.loads((DATA / f"{name}.json").read_text())
    return [Snapshot(17, data["picks"], by_id(poll["elements"]), by_id(poll["fixtures"]),
                     by_id(data["players"]), by_id(data["teams"]), data["scoring"])
            for poll in data["polls"]]
