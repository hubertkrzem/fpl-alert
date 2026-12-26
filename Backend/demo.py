"""Replays a finished gameweek as if it were live.

The FPL API only keeps final totals, not when things happened. So this takes the real
totals and invents event times that are consistent with them (who was on the pitch, who
conceded, who kept a clean sheet). The replay always ends on the real final data.

DemoSource answers the same get(path) calls as the live API, on a simulated clock.
"""
import copy
import math
import random
import time
from datetime import datetime, timedelta

import requests

POSITIONS = {1: "GKP", 2: "DEF", 3: "MID", 4: "FWD"}

# Counted stats whose times are random while the player is on the pitch
RANDOM_TIMED = ["penalties_saved", "penalties_missed", "yellow_cards", "red_cards",
                "saves", "defensive_contribution"]
# Stats that simply grow in proportion to time played
GRADUAL = ["bps", "influence", "creativity", "threat", "ict_index",
           "clearances_blocks_interceptions", "recoveries", "tackles", "expected_goals",
           "expected_assists", "expected_goal_involvements", "expected_goals_conceded"]

# Assumed timings in minutes: the API does not say, so check these against a real match
HALF_TIME = 15
FIRST_HALF_STOPPAGE = 2
SECOND_HALF_STOPPAGE = 4
BONUS_DELAY = 60
BPS_REVIEW = 20   # when the demo's one bps correction arrives, after full time
FULL_TIME = 90 + SECOND_HALF_STOPPAGE

UPDATE_LENGTH = 40   # how long FPL is unavailable after the deadline

NEVER = math.inf


def stat_points(identifier, value, position, scoring):
    """Weights come from the API; the 60 min, 2, 3 and 10/12 thresholds are not in it."""
    weight = scoring.get(identifier)
    if isinstance(weight, dict):
        weight = weight[position]
    if identifier == "minutes":
        if value == 0:
            return 0
        return scoring["short_play"] if value < 60 else scoring["long_play"]
    if identifier == "goals_conceded":
        return value // 2 * weight
    if identifier == "saves":
        return value // 3 * weight
    if identifier == "defensive_contribution":
        return weight if value >= (10 if position == "DEF" else 12) else 0
    return value * weight


class NoTimeline(Exception):
    """The current guess at who was on the pitch when cannot explain the final totals."""


class FixtureSim:
    def __init__(self, fixture, finals, positions, clubs, stat_order, scoring, rng):
        self.fixture = fixture
        self.finals = finals          # player id -> real final stats
        self.positions = positions
        self.stat_order = stat_order
        self.scoring = scoring
        self.rng = rng
        self.kickoff = datetime.fromisoformat(fixture["kickoff_time"])
        self.full_time = self.kickoff + timedelta(
            minutes=FIRST_HALF_STOPPAGE + HALF_TIME + FULL_TIME)
        self.bonus_time = self.full_time + timedelta(minutes=BONUS_DELAY)

        self.bps_error = {}   # player id -> bps missing until the correction

        # Fixture stats show the side played for; players may have changed club since
        side = {s["element"]: h_or_a for stat in fixture["stats"]
                for h_or_a in "ha" for s in stat[h_or_a]}
        home_away = {fixture["team_h"]: "h", fixture["team_a"]: "a"}
        self.side = {p: side.get(p) or home_away[clubs[p]]
                     for p, stats in finals.items() if stats["minutes"] > 0}

        # Reported minutes are rounded, so later attempts nudge substitution times
        for attempt in range(400):
            self.spells = {p: self.spell(p, attempt) for p in self.side}
            self.events = []   # (minute, player id, stat, +1 or -1)
            self.goals = []    # (minute scored, minute overturned, side)
            try:
                self.place_goals("h")
                self.place_goals("a")
                break
            except NoTimeline:
                continue
        else:
            raise RuntimeError(f"Could not build a timeline for fixture {fixture['id']}")
        self.place_other_events()

    def spell(self, player, attempt):
        """(minute on, minute off, minute they stop conceding)."""
        stats = self.finals[player]
        minutes = stats["minutes"]
        uniform = self.rng.uniform
        opponent_score = "team_a_score" if self.side[player] == "h" else "team_h_score"
        conceded_all = stats["goals_conceded"] == self.fixture[opponent_score]
        if stats["starts"]:
            on = 0
            off = minutes + (uniform(0, 1) if attempt else 0)
            if minutes == 90:
                played_out = attempt == 0 or conceded_all
                off = FULL_TIME if played_out else uniform(90, FULL_TIME - 0.5)
        else:
            on = 90 - minutes + (uniform(-1, 3 if minutes == 1 else 1) if attempt else 0)
            off = FULL_TIME
            came_off = attempt > 200 and not conceded_all and self.rng.random() < 0.3
            if stats["red_cards"] or came_off:
                on = max(0, on - self.rng.randint(0, max(0, 45 - minutes)))
                off = on + minutes
        # Sent-off players keep conceding until full time
        return on, off, FULL_TIME if stats["red_cards"] else off

    def on_pitch(self, player, minute):
        on, off, _ = self.spells[player]
        return on < minute < off

    def place_goals(self, side):
        """Time one side's goals so every opponent's goals_conceded comes out right."""
        goals = self.fixture["team_h_score" if side == "h" else "team_a_score"]
        if not goals:
            return
        own = [p for p in self.side if self.side[p] == side]
        opponents = [p for p in self.side if self.side[p] != side]

        # Split the match wherever someone comes on or off, then find every way of
        # sharing the goals between those segments
        cuts = sorted({0, FULL_TIME} | {t for spell in self.spells.values() for t in spell})
        segments = list(zip(cuts, cuts[1:]))
        conceding = [[p for p in opponents
                      if self.spells[p][0] <= start and end <= self.spells[p][2]]
                     for start, end in segments]
        solutions = []

        def search(i, left, still_to_concede, chosen, weight):
            if i == len(segments):
                if left == 0 and not any(still_to_concede.values()):
                    solutions.append((chosen, weight))
                return
            length = segments[i][1] - segments[i][0]
            for count in range(left + 1):
                if any(still_to_concede[p] < count for p in conceding[i]):
                    break
                remaining = dict(still_to_concede)
                for p in conceding[i]:
                    remaining[p] -= count
                search(i + 1, left - count, remaining, chosen + [i] * count,
                       weight * length ** count / math.factorial(count))

        search(0, goals, {p: self.finals[p]["goals_conceded"] for p in opponents}, [], 1.0)
        if not solutions:
            raise NoTimeline

        scorers = [(p, "goals_scored") for p in own for _ in range(self.finals[p]["goals_scored"])]
        scorers += [(p, "own_goals") for p in opponents for _ in range(self.finals[p]["own_goals"])]
        assists = [p for p in own for _ in range(self.finals[p]["assists"])]
        if len(scorers) != goals:
            raise NoTimeline

        for _ in range(3000):
            chosen = self.rng.choices(solutions, [w for _, w in solutions])[0][0]
            minutes = [self.rng.uniform(segments[i][0] + 0.01, segments[i][1] - 0.01) for i in chosen]
            self.rng.shuffle(scorers)
            if not all(self.on_pitch(p, t) for (p, _), t in zip(scorers, minutes)):
                continue
            paired = self.pair_assists(assists, scorers, minutes)
            if paired is not None:
                break
        else:
            raise NoTimeline

        for (player, stat), minute in zip(scorers, minutes):
            self.events.append((minute, player, stat, 1))
            self.goals.append((minute, NEVER, side))
        self.events += [(minute, player, "assists", 1) for player, minute in paired]

    def pair_assists(self, assists, scorers, minutes):
        """[(player, minute)], or None if an assist fits no remaining goal."""
        free = list(range(len(scorers)))
        paired = []
        for player in self.rng.sample(assists, len(assists)):
            options = [g for g in free
                       if self.on_pitch(player, minutes[g]) and scorers[g][0] != player]
            if not options:
                return None
            goal = self.rng.choice(options)
            free.remove(goal)
            paired.append((player, minutes[goal]))
        return paired

    def place_other_events(self):
        for player in self.side:
            on, off, _ = self.spells[player]
            for stat in RANDOM_TIMED:
                for _ in range(self.finals[player][stat]):
                    # A red card is what ends the player's match
                    minute = off - 0.001 if stat == "red_cards" else self.rng.uniform(on + 0.01, off - 0.01)
                    self.events.append((minute, player, stat, 1))

    def add_overturned_goal(self, scorer, minute, overturned):
        self.events += [(minute, scorer, "goals_scored", 1), (overturned, scorer, "goals_scored", -1)]
        self.goals.append((minute, overturned, self.side[scorer]))

    def match_minute(self, now):
        """Minutes of play so far, or None before kickoff."""
        elapsed = (now - self.kickoff).total_seconds() / 60
        if elapsed < 0:
            return None
        if elapsed <= 45:
            return elapsed
        return min(FULL_TIME, max(45, elapsed - FIRST_HALF_STOPPAGE - HALF_TIME))

    def stats(self, player, now):
        """The player's live stats at this moment, without total_points."""
        final = self.finals[player]
        minute = self.match_minute(now)
        stats = {name: zero_like(value) for name, value in final.items()}
        if player not in self.side or minute is None:
            return stats

        on, off, concedes_until = self.spells[player]
        finished = now >= self.full_time or minute >= off
        if finished:
            stats["minutes"] = final["minutes"]
        else:
            stats["minutes"] = min(max(int(min(minute, 90) - on), 0), final["minutes"])
        for when, who, stat, delta in self.events:
            if who == player and when <= minute:
                stats[stat] += delta
        stats["goals_conceded"] = sum(
            scored <= minute < overturned and on < scored < concedes_until
            for scored, overturned, side in self.goals if side != self.side[player])
        stats["clean_sheets"] = int(stats["minutes"] >= 60 and stats["goals_conceded"] == 0)
        stats["starts"] = final["starts"]
        stats["played"] = stats["minutes"] > 0
        progress = 1 if finished else max(0, (minute - on) / (off - on))
        for name in GRADUAL:
            stats[name] = scale(final[name], progress)
        if now < self.full_time + timedelta(minutes=BPS_REVIEW):
            stats["bps"] -= self.bps_error.get(player, 0) if finished else 0
        if now >= self.bonus_time:
            stats["bonus"] = self.bonus(player)
        return stats

    def bonus(self, player):
        """3, 2 or 1 for the best bps in the match, with ties sharing the higher bonus."""
        bps = self.finals[player]["bps"]
        return max(0, 3 - sum(self.finals[p]["bps"] > bps for p in self.side))

    def explain(self, player, stats):
        """The API's points breakdown, which leaves out zero-point stats except minutes."""
        entries = []
        for name in self.stat_order:
            if name not in stats or name in GRADUAL or name == "starts":
                continue
            points = stat_points(name, stats[name], POSITIONS[self.positions[player]], self.scoring)
            if points or name == "minutes":
                entries.append({"identifier": name, "points": points, "value": stats[name],
                                "points_modification": 0})
        return {"fixture": self.fixture["id"], "stats": entries}

    def fixture_json(self, now):
        if now >= self.bonus_time:
            return self.fixture
        fixture = copy.deepcopy(self.fixture)
        minute = self.match_minute(now)
        started = minute is not None
        fixture.update(started=started, finished=False, finished_provisional=now >= self.full_time,
                       minutes=int(min(minute or 0, 90)))
        for side, key in (("h", "team_h_score"), ("a", "team_a_score")):
            fixture[key] = sum(scored <= minute < overturned for scored, overturned, s in self.goals
                               if s == side) if started else None
        if not started:
            fixture["stats"] = []
            return fixture
        current = {p: self.stats(p, now) for p in self.side}
        for stat in fixture["stats"]:
            for side in "ha":
                values = [{"value": current[p][stat["identifier"]], "element": p}
                          for p in self.side if self.side[p] == side]
                stat[side] = sorted((v for v in values if v["value"]),
                                    key=lambda v: (-v["value"], v["element"]))
        return fixture


def zero_like(value):
    """The API mixes numbers, booleans and decimal strings such as "0.00"."""
    return scale(value, 0) if isinstance(value, str) else type(value)(0)


def scale(value, progress):
    if progress == 1:
        return value
    if isinstance(value, str):
        return f"{float(value) * progress:.{len(value.split('.')[1])}f}"
    return round(value * progress)


class DemoSource:
    """Drop-in replacement for LiveSource. `download` fetches real API paths once."""

    def __init__(self, download, team_id, gw=None, seed=1, speed=300):
        self.speed = speed   # simulated seconds per real second; 0 means no waiting
        self.bootstrap = download("bootstrap-static/")
        finished = [e["id"] for e in self.bootstrap["events"] if e["finished"] and e["data_checked"]]
        if not finished:
            raise ValueError("no gameweek has finished yet, so there is nothing to replay")
        self.gw = gw or finished[-1]
        if self.gw not in finished:
            raise ValueError(f"gameweek {self.gw} has not finished; choose from {finished[0]}-{finished[-1]}")

        self.final_picks = download(f"entry/{team_id}/event/{self.gw}/picks/")
        self.final_live = download(f"event/{self.gw}/live/")
        fixtures = download(f"fixtures/?event={self.gw}")
        if any(len(e["explain"]) > 1 for e in self.final_live["elements"]):
            raise ValueError(f"gameweek {self.gw} is a double gameweek, which the demo cannot replay yet")

        players = self.bootstrap["elements"]
        positions = {p["id"]: p["element_type"] for p in players}
        clubs = {p["id"]: p["team"] for p in players}
        stat_order = [s["name"] for s in self.bootstrap["element_stats"]]
        scoring = self.bootstrap["game_config"]["scoring"]
        self.sims = {}
        for fixture in fixtures:
            finals = {e["id"]: e["stats"] for e in self.final_live["elements"]
                      if e["explain"] and e["explain"][0]["fixture"] == fixture["id"]}
            self.sims[fixture["id"]] = FixtureSim(
                fixture, finals, positions, clubs, stat_order, scoring,
                random.Random(f"{seed}:{fixture['id']}"))
        self.overturn_a_goal(positions, random.Random(f"{seed}:overturned"))

        self.correct_some_bps(random.Random(f"{seed}:bps"))

        self.end = max(s.bonus_time for s in self.sims.values()) + timedelta(minutes=30)
        deadline = next(e["deadline_time"] for e in self.bootstrap["events"] if e["id"] == self.gw)
        self.deadline = datetime.fromisoformat(deadline)
        self.updated = self.deadline + timedelta(minutes=UPDATE_LENGTH)
        self.time = self.deadline - timedelta(minutes=65)   # in time for the one-hour reminder

    def overturn_a_goal(self, positions, rng):
        """Give one of the team's outfield players a goal that VAR then removes."""
        options = [(sim, pick["element"]) for pick in self.final_picks["picks"]
                   for sim in self.sims.values()
                   if pick["multiplier"] and positions[pick["element"]] != 1
                   and pick["element"] in sim.side
                   and sim.on_pitch(pick["element"], 64) and sim.on_pitch(pick["element"], 70)]
        if options:
            sim, player = rng.choice(options)
            sim.add_overturned_goal(player, 65, 68)

    def correct_some_bps(self, rng):
        """Hold back bps from one of the team's bonus earners until after full time."""
        options = [(sim, pick["element"]) for pick in self.final_picks["picks"]
                   for sim in self.sims.values()
                   if pick["multiplier"] and pick["element"] in sim.side and sim.bonus(pick["element"])]
        if options:
            sim, player = rng.choice(options)
            sim.bps_error[player] = 25

    # Clock

    def now(self):
        return self.time

    def sleep(self, seconds):
        # Gaps between matches pass instantly
        playing = any(s.kickoff <= self.time < s.bonus_time for s in self.sims.values())
        if self.speed and playing:
            time.sleep(seconds / self.speed)
        self.time += timedelta(seconds=seconds)

    def finished(self):
        return self.time > self.end + timedelta(minutes=30)

    # API

    def get(self, path):
        if path == "bootstrap-static/":
            return dict(self.bootstrap, events=[self.event(e) for e in self.bootstrap["events"]])
        if path == f"fixtures/?event={self.gw}":
            return [sim.fixture_json(self.time) for sim in self.sims.values()]
        if path.startswith("fixtures/"):
            return []   # other gameweeks are not replayed
        if self.deadline <= self.time < self.updated:
            response = requests.Response()
            response.status_code = 503
            raise requests.HTTPError("503 The game is being updated (demo)", response=response)
        if path.startswith("entry/") and path.count("/") == 2:
            return {}
        if path == f"event/{self.gw}/live/":
            return self.live()
        if path.endswith(f"/event/{self.gw}/picks/"):
            return self.picks()
        raise KeyError(f"The demo has no data for {path}")

    def event(self, event):
        """FPL's own flags as they would have been at this moment."""
        current = self.gw if self.time >= self.updated else self.gw - 1
        final = event["id"] < self.gw or (event["id"] == self.gw and self.time >= self.end)
        return dict(event, is_current=event["id"] == current, finished=final, data_checked=final)

    def live(self):
        if self.time >= self.end:
            return {"elements": [self.element(e, final_flags=True) for e in self.final_live["elements"]]}
        return {"elements": [self.element(e) for e in self.final_live["elements"]]}

    def element(self, final, final_flags=False):
        if not final["explain"]:   # no fixture this gameweek
            return final
        sim = self.sims[final["explain"][0]["fixture"]]
        stats = sim.stats(final["id"], self.time)
        explain = sim.explain(final["id"], stats)
        stats["total_points"] = sum(s["points"] for s in explain["stats"])
        if final_flags:
            for flag in ("in_dreamteam", "can_auto_sub_out", "can_auto_sub_in"):
                stats[flag] = final["stats"][flag]
        return dict(final, stats=stats, explain=[explain])

    def picks(self):
        """Finished picks already include autosubs, so undo them until the gameweek ends."""
        if self.time >= self.end:
            return self.final_picks
        picks = copy.deepcopy(self.final_picks)
        by_player = {p["element"]: p for p in picks["picks"]}
        for sub in picks["automatic_subs"]:
            came_in, went_out = by_player[sub["element_in"]], by_player[sub["element_out"]]
            for key in ("position", "multiplier"):
                came_in[key], went_out[key] = went_out[key], came_in[key]
        picks["picks"].sort(key=lambda p: p["position"])
        picks["automatic_subs"] = []
        return picks
