"""Live FPL scanner: prints your team, then every points change as it happens.

Start it at any time: it sleeps between gameweeks and matches, and scans during them.

    python3 scanner.py --team 4176264          # keep watching
    python3 scanner.py --team 4176264 --once   # print the current state and exit
    python3 scanner.py --team 4176264 --demo   # replay a finished gameweek
    python3 scanner.py --team 4176264 --record # also save every API response
    python3 scanner.py --team 4176264 --notify # also send Telegram notifications
"""
import argparse
import gzip
import json
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

import requests

from demo import POSITIONS, DemoSource
from notify import TelegramNotifier, load_telegram
from schedule import FAST, LIVE, OUTSIDE, REMINDER, UPDATING, current_gameweek, make_schedule
from substitutions import PitchTracker

BASE_URL = "https://fantasy.premierleague.com/api/"
BOOTSTRAP_MAX_AGE = 600  # seconds; it is a large response that rarely changes
RETRY_WAIT = 60          # seconds between attempts while FPL is updating
SCHEDULE_CHECK = 3600    # longest sleep, in case FPL moves a deadline or kickoff

SAVES_TARGET = 3   # every 3 saves score, so the count restarts
DEFENSIVE_TARGET = {"DEF": 10, "MID": 12, "FWD": 12}   # scores once per match
START_LEEWAY = 5   # minutes a starter's clock may trail the match clock
BELL = "🔔 "   # marks console lines that should become phone notifications

LABELS = {
    "minutes": "Minutes played",
    "goals_scored": "Goal",
    "assists": "Assist",
    "clean_sheets": "Clean sheet",
    "goals_conceded": "Goals conceded",
    "own_goals": "Own goal",
    "penalties_saved": "Penalty saved",
    "penalties_missed": "Penalty missed",
    "yellow_cards": "Yellow card",
    "red_cards": "Red card",
    "saves": "Saves",
    "bonus": "Bonus",
    "defensive_contribution": "Defensive contribution",
}

EMOJI = {
    "goals_scored": "⚽", "assists": "🅰️", "clean_sheets": "🧱", "goals_conceded": "🥅",
    "own_goals": "🤦", "penalties_saved": "🧤", "penalties_missed": "🙈", "yellow_cards": "🟨",
    "red_cards": "🟥", "saves": "🧤", "defensive_contribution": "🛡️",
}


@dataclass
class Snapshot:
    """Everything the scanner needs from one poll, whatever the data source."""
    gw: int
    picks: list      # picks from entry/{team}/event/{gw}/picks/
    live: dict       # player id -> element from event/{gw}/live/
    fixtures: dict   # fixture id -> fixture
    players: dict    # player id -> element from bootstrap-static
    teams: dict      # team id -> team from bootstrap-static
    scoring: dict    # points per stat from bootstrap-static


@dataclass
class Change:
    player_id: int
    fixture_id: int
    label: str
    old_value: int
    new_value: int
    points: int      # before the captain multiplier
    identifier: str = ""
    notify: bool = True
    kind: str = ""       # "start", "sub" or "sixty" for appearances, which show no counts
    step: tuple = None   # (count so far, target, points at the target) for saves and defensive actions


class LiveSource:
    """The real API and the real clock. DemoSource in demo.py has the same methods."""

    def __init__(self):
        self.session = requests.Session()

    def get(self, path):
        try:
            response = self.session.get(BASE_URL + path, timeout=15)
        except requests.ConnectionError:
            # Usually a kept-open connection that was closed while idle, so try once on a new one
            self.session.close()
            response = self.session.get(BASE_URL + path, timeout=15)
        response.raise_for_status()
        return response.json()

    def now(self):
        return datetime.now(timezone.utc)

    def sleep(self, seconds):
        # Short steps against the real clock, which keeps going while a laptop is asleep
        end = time.time() + seconds
        while (left := end - time.time()) > 0:
            time.sleep(min(60, left))

    def finished(self):
        return False


class RecordingSource:
    """Passes calls through to another source and saves each response that changed.

    The file is gzipped JSON lines: {"time", "path", "data"}, or "error" instead of "data".
    """

    def __init__(self, source, path):
        self.source = source
        self.path = path
        self.last = {}   # API path -> last body written
        self.now, self.sleep, self.finished = source.now, source.sleep, source.finished

    def get(self, path):
        try:
            data = self.source.get(path)
        except requests.RequestException as error:
            self.write(path, "error", str(error))
            raise
        self.write(path, "data", data)
        return data

    def write(self, path, kind, content):
        body = json.dumps({"path": path, kind: content}, separators=(",", ":"))
        if self.last.get(path) == body:
            return
        self.last[path] = body
        line = f'{{"time":"{self.now().isoformat()}",{body[1:]}\n'
        # Reopening per response keeps everything so far readable if the scanner is killed
        with gzip.open(self.path, "at", encoding="utf-8") as file:
            file.write(line)


class TeamNotFound(Exception):
    pass


class Poller:
    """Fetches the schedule, and snapshots of one team, from any source."""

    def __init__(self, source, team_id):
        self.source = source
        self.team_id = team_id
        self.team_checked = False
        self.bootstrap = None
        self.bootstrap_time = None
        self.gw = None
        self.fixtures = []

    def check_team(self):
        """Raises TeamNotFound for a wrong ID. FPL cannot say while it is updating."""
        try:
            self.source.get(f"entry/{self.team_id}/")
        except requests.HTTPError as error:
            if error.response is not None and error.response.status_code == 404:
                raise TeamNotFound(f"no FPL team has the ID {self.team_id}") from None
            raise
        self.team_checked = True

    def schedule(self, fresh=True):
        """The current mode. FPL serves this data even while it is updating."""
        now = self.source.now()
        if fresh or self.bootstrap is None or (now - self.bootstrap_time).total_seconds() > BOOTSTRAP_MAX_AGE:
            self.bootstrap = self.source.get("bootstrap-static/")
            self.bootstrap_time = now
        event = current_gameweek(self.bootstrap["events"], now)
        self.gw = event["id"] if event else None
        self.fixtures = self.source.get(f"fixtures/?event={self.gw}") if event else []
        return make_schedule(self.bootstrap["events"], self.fixtures, now)

    def snapshot(self):
        """The team in the gameweek that schedule() last found."""
        get = self.source.get
        if not self.team_checked:
            self.check_team()
        return Snapshot(
            gw=self.gw,
            picks=get(f"entry/{self.team_id}/event/{self.gw}/picks/")["picks"],
            live=by_id(get(f"event/{self.gw}/live/")["elements"]),
            fixtures=by_id(self.fixtures),
            players=by_id(self.bootstrap["elements"]),
            teams=by_id(self.bootstrap["teams"]),
            scoring=self.bootstrap["game_config"]["scoring"],
        )


def by_id(items):
    return {item["id"]: item for item in items}


def bonus_tally(snap, fixture_id):
    """{player id: bonus} once a match ends: worked out from bps until FPL adds it."""
    fixture = snap.fixtures.get(fixture_id)
    if fixture is None or not (fixture["finished_provisional"] or fixture["finished"]):
        return {}
    stats = {s["identifier"]: s["h"] + s["a"] for s in fixture["stats"]}
    official = {s["element"]: s["value"] for s in stats.get("bonus", [])}
    if official or fixture["finished"]:
        return official
    bps = {s["element"]: s["value"] for s in stats.get("bps", [])}
    tally = {p: 3 - sum(other > value for other in bps.values()) for p, value in bps.items()}
    return {p: bonus for p, bonus in tally.items() if bonus > 0}


def player_stats(snap, player_id):
    """{(fixture id, identifier): {"value", "points"}}, keyed by fixture for double gameweeks.

    Starts from the API's points breakdown and adds what it may leave out or add late:
    goals conceded worth 0 points, progress towards save and defensive points, clean
    sheets from 60 minutes, and provisional bonus.
    """
    element = snap.live.get(player_id)
    if element is None:
        return {}
    position = POSITIONS[snap.players[player_id]["element_type"]]
    totals = element["stats"]
    stats = {}
    for entry in element["explain"]:
        fixture_id = entry["fixture"]
        for s in entry["stats"]:
            stats[fixture_id, s["identifier"]] = {"value": s["value"], "points": s["points"]}

        # Totals cover the whole gameweek, so they only describe one match if there is one
        single_match = len(element["explain"]) == 1
        if single_match and position == "GKP" and totals["saves"]:
            points = totals["saves"] // SAVES_TARGET * snap.scoring["saves"]
            stats.setdefault((fixture_id, "saves"), {"value": totals["saves"], "points": points})
        actions = totals["defensive_contribution"]
        if single_match and position != "GKP" and actions:
            reached = actions >= DEFENSIVE_TARGET[position]
            points = snap.scoring["defensive_contribution"][position] if reached else 0
            stats.setdefault((fixture_id, "defensive_contribution"), {"value": actions, "points": points})
        if single_match and position != "FWD":
            conceded = totals["goals_conceded"]
            if conceded:
                stats.setdefault((fixture_id, "goals_conceded"), {"value": conceded, "points": 0})
            fixture = snap.fixtures.get(fixture_id)
            if fixture and not fixture["finished"]:
                stats.pop((fixture_id, "clean_sheets"), None)
                if totals["minutes"] >= 60 and not conceded:
                    points = snap.scoring["clean_sheets"][position]
                    stats[fixture_id, "clean_sheets"] = {"value": 1, "points": points}

        stats.pop((fixture_id, "bonus"), None)
        bonus = bonus_tally(snap, fixture_id).get(player_id)
        if bonus:
            stats[fixture_id, "bonus"] = {"value": bonus, "points": bonus * snap.scoring["bonus"]}
    return stats


def diff(old, new):
    """Every stat change for the picked players between two snapshots.

    However much happened in between, each goal, card and so on is its own change.
    """
    changes = []
    empty = {"value": 0, "points": 0}
    for pick in new.picks:
        pid = pick["element"]
        before, after = player_stats(old, pid), player_stats(new, pid)
        position = POSITIONS[new.players[pid]["element_type"]]
        # dict.fromkeys = ordered union, so output order is stable
        keys = list(dict.fromkeys([*before, *after]))
        conceded_in = {fixture for fixture, identifier in keys if identifier == "goals_conceded"
                       and before.get((fixture, identifier), empty)["value"]
                       != after.get((fixture, identifier), empty)["value"]}
        for key in keys:
            fixture_id, identifier = key
            a, b = before.get(key, empty), after.get(key, empty)
            points = b["points"] - a["points"]
            if a["value"] == b["value"] and not points:
                continue
            if identifier == "minutes" and not points:
                continue   # minutes tick up constantly, so they only matter when they score
            if identifier == "minutes" and points > 0:
                if not a["points"]:
                    kind = "start" if started(new, pid, fixture_id, b["value"]) else "sub"
                    label = "Started" if kind == "start" else "Came on as a substitute"
                else:
                    kind, label = "sixty", "60 minutes played"
                if kind != "sixty" and b["value"] >= 60:   # both since the last check
                    sixty = new.scoring["long_play"] - new.scoring["short_play"]
                    changes.append(Change(pid, fixture_id, label, a["value"], b["value"], points - sixty,
                                          identifier, kind=kind))
                    kind, label, points = "sixty", "60 minutes played", sixty
                changes.append(Change(pid, fixture_id, label, a["value"], b["value"], points, identifier, kind=kind))
                continue
            if identifier in ("saves", "defensive_contribution"):
                changes += progress_changes(pid, key, a, b, position, new.scoring)
                continue
            label = LABELS.get(identifier, identifier)
            if b["value"] < a["value"]:
                label += " reduced" if identifier == "bonus" and b["value"] else " removed"

            if fixture_id in conceded_in and identifier == "clean_sheets":
                continue   # reported together with the goal
            if identifier == "goals_conceded" and fixture_id in conceded_in:
                sheet = (fixture_id, "clean_sheets")
                lost = after.get(sheet, empty)["points"] - before.get(sheet, empty)["points"]
                changes += conceded_changes(pid, key, a, b, points, lost, sheet in after, position)
                continue
            if identifier == "bonus" or abs(b["value"] - a["value"]) < 2:
                changes.append(Change(pid, fixture_id, label, a["value"], b["value"], points, identifier))
                continue
            steps = one_at_a_time(a["value"], b["value"])
            changes += match_total([Change(pid, fixture_id, label, was, now, int(points / len(steps)), identifier)
                                    for was, now in steps], points)
    return changes


def started(snap, player_id, fixture_id, minutes):
    """Whether the player was in the starting XI, rather than coming on later."""
    element = snap.live[player_id]
    if len(element["explain"]) == 1 and element["stats"]["starts"]:
        return True
    # In case FPL fills in "starts" late: starters have played as long as the match has
    fixture = snap.fixtures.get(fixture_id)
    return fixture is not None and fixture["minutes"] - minutes <= START_LEEWAY


def one_at_a_time(old, new):
    """[(0, 1), (1, 2)] for 0 -> 2, and the same idea going down."""
    step = 1 if new > old else -1
    return [(value, value + step) for value in range(old, new, step)]


def match_total(changes, points):
    """Make the separate changes add up to the points FPL gave for all of them."""
    changes[-1].points += points - sum(c.points for c in changes)
    return changes


def progress_changes(player_id, key, a, b, position, scoring):
    """Steps towards save or defensive points. Empty once they no longer matter."""
    fixture_id, identifier = key
    old, new, points = a["value"], b["value"], b["points"] - a["points"]
    if identifier == "saves":
        target, reward, label = SAVES_TARGET, scoring["saves"], "Saves"
        count = new % target
    else:
        target, label = DEFENSIVE_TARGET[position], "Defensive actions"
        reward = scoring["defensive_contribution"][position]
        count = new
        if min(old, new) >= target:
            return []   # already scored, and it only scores once
    if new < old:   # FPL corrected the count
        return [Change(player_id, fixture_id, label + " reduced", old, new, points, identifier, notify=bool(points))]
    # Several sets of saves since the last check are reported one by one
    times = points // reward if points else 1
    return [Change(player_id, fixture_id, label, old, new, points // times, identifier, notify=bool(points),
                   step=(count if i == times - 1 else 0, target, reward)) for i in range(times)]


def conceded_changes(player_id, key, a, b, points, clean_sheet_points, has_clean_sheet, position):
    """One change per goal conceded. The clean sheet goes with the first goal."""
    fixture_id, identifier = key
    steps = one_at_a_time(a["value"], b["value"])
    if position == "MID":
        steps = [s for s in steps if 0 in s]   # only the first goal costs a midfielder anything
    changes = []
    for old, new in steps:
        cost = old // 2 - new // 2 if position in ("GKP", "DEF") else 0   # -1 for every second goal
        label = "Goal conceded" + (" overturned" if new < old else "")
        if min(old, new) == 0:
            cost += clean_sheet_points
            if new > old:
                label += ", clean sheet lost"
            elif has_clean_sheet:
                label += ", clean sheet restored"
        changes.append(Change(player_id, fixture_id, label, old, new, cost, identifier))
    return match_total(changes, points + clean_sheet_points) if changes else []


def player_points(snap, player_id):
    return sum(s["points"] for s in player_stats(snap, player_id).values())


def total_points(snap):
    return sum(player_points(snap, p["element"]) * p["multiplier"] for p in snap.picks)


def current_score(snap, fixture):
    """(home, away) goals: FPL's score, or the goals its players have if that is higher.

    FPL often credits the scorer a minute or two before it updates the score, and leaves
    the score empty when a match starts.
    """
    home, away = fixture["team_h"], fixture["team_a"]
    goals = {home: 0, away: 0}
    for player_id, element in snap.live.items():
        team = snap.players.get(player_id, {}).get("team")
        if team not in goals:
            continue
        opponent = away if team == home else home
        for match in element["explain"]:
            if match["fixture"] == fixture["id"]:
                for stat in match["stats"]:
                    if stat["identifier"] == "goals_scored":
                        goals[team] += stat["value"]
                    elif stat["identifier"] == "own_goals":
                        goals[opponent] += stat["value"]
    return max(fixture["team_h_score"] or 0, goals[home]), max(fixture["team_a_score"] or 0, goals[away])


def score_line(snap, fixture_id):
    f = snap.fixtures.get(fixture_id)
    if f is None:
        return f"fixture {fixture_id}"
    home, away = snap.teams[f["team_h"]]["short_name"], snap.teams[f["team_a"]]["short_name"]
    if not f["started"]:
        return f"{home} v {away}"
    state = "FT" if f["finished"] or f["finished_provisional"] else f"{f['minutes']}'"
    home_goals, away_goals = current_score(snap, f)
    return f"{home} {home_goals}-{away_goals} {away} ({state})"


def role(pick):
    if pick["multiplier"] == 0:
        return "bench"
    if pick["multiplier"] > 1:
        return f"captain x{pick['multiplier']}"
    return ""


def print_team(snap):
    print(f"\n=== Gameweek {snap.gw} | {total_points(snap)} points ===")
    for pick in snap.picks:
        pid = pick["element"]
        points = player_points(snap, pid)
        print(f"\n{snap.players[pid]['web_name']:<18}{points * (pick['multiplier'] or 1):>4} pts  {role(pick)}")
        shown = None
        for (fixture_id, identifier), stat in player_stats(snap, pid).items():
            if fixture_id != shown:
                print(f"    {score_line(snap, fixture_id)}")
                shown = fixture_id
            print(f"      {LABELS.get(identifier, identifier):<24}{stat['value']:>4}{stat['points']:>+5}")


def clock_label(now):
    return f"[{now.astimezone():%a %H:%M:%S}]"


def change_text(change, multiplier):
    points = change.points * multiplier
    if change.kind:
        return f"{change.label}, {points:+} {plural(points)}"
    if change.step is None:
        return f"{change.label} ({change.old_value} -> {change.new_value}) {points:+} pts"
    count, target, reward = change.step
    reward *= multiplier
    if not points:
        return f"{change.label} {count}/{target}, {target - count} more for {reward:+} {plural(reward)}"
    text = f"{change.label} {target}/{target}, {points:+} {plural(points)}"
    if count < target and count:   # saves that ran past the target between polls
        text += f", now {count}/{target} towards the next"
    return text


def plural(points):
    return "pt" if abs(points) == 1 else "pts"


def announce(now, title, body="", notify=False):
    """Print a line, marked with a bell if it is also sent as a notification."""
    text = f"{title} | {body}" if body else title
    print(f"{clock_label(now)} {BELL if notify else ''}{text}", flush=True)


def push(notifier, snap, title, body="", silent=False, player_id=None):
    """Send a notification with a link to the team's FPL page, and the player's photo if enabled."""
    if notifier is None:
        return
    total = f"Total: {total_points(snap)} pts"
    notifier.add(
        title, f"{body} · {total}" if body else total, silent,
        click=f"https://fantasy.premierleague.com/entry/{notifier.team_id}/event/{snap.gw}",
        player=snap.players[player_id] if player_id else None,
    )


def push_name(snap, pick):
    captain = {2: " (C)", 3: " (TC)"}.get(pick["multiplier"], "")
    return snap.players[pick["element"]]["web_name"] + captain


def push_title(change, name, multiplier):
    """Short wording for the phone, such as "⚽ Haaland (C) goal, +8 pts"."""
    points = change.points * multiplier
    score = f"{points:+} {plural(points)}" if points else "0 pts"
    if change.kind == "sub":
        return f"🔄 {name} came on, {score}"
    if change.kind == "sixty":
        return f"⏱️ {name} played 60 minutes, {score}"
    emoji = EMOJI.get(change.identifier, "ℹ️")
    if change.step:
        target = change.step[1]
        return f"{emoji} {name} {target}/{target} {change.label.lower()}, {score}"
    label = change.label.lower()
    if change.new_value < change.old_value:
        emoji = "✅" if change.identifier == "goals_conceded" else "❌"
    elif change.identifier in ("goals_scored", "assists") and change.new_value > 1:
        label = f"{ordinal(change.new_value)} {label}"
    return f"{emoji} {name} {label}, {score}"


def ordinal(number):
    return {2: "2nd", 3: "3rd"}.get(number, f"{number}th")


def print_change(change, snap, now, notifier=None):
    pick = next(p for p in snap.picks if p["element"] == change.player_id)
    note = f" [{role(pick)}]" if role(pick) else ""
    # The bonus tally line is the notification for bonus, so do not mark both
    bonus = change.label.startswith("Bonus")
    title = (f"{snap.players[change.player_id]['web_name']}{note}: "
             f"{change_text(change, pick['multiplier'] or 1)}")
    notify = bool(change.notify and pick["multiplier"] and not bonus)
    match = score_line(snap, change.fixture_id)
    announce(now, title, match, notify)
    if notify:
        push(notifier, snap, push_title(change, push_name(snap, pick), pick["multiplier"]),
             match, change.kind == "sixty", change.player_id)


def print_changes(changes, snap, now, notifier=None):
    """One line per change, except that a match's starters share one line."""
    picks = {p["element"]: p for p in snap.picks}
    starters = {}   # fixture id -> changes, leaving out the FPL bench
    for change in changes:
        if change.kind == "start" and picks[change.player_id]["multiplier"]:
            starters.setdefault(change.fixture_id, []).append(change)
    for fixture_id, group in starters.items():
        names = []
        for change in group:
            pick = picks[change.player_id]
            note = f" [{role(pick)}]" if role(pick) else ""
            name = snap.players[change.player_id]["web_name"]
            names.append(f"{name}{note} {change.points * pick['multiplier']:+}")
        match = score_line(snap, fixture_id)
        announce(now, f"Started: {', '.join(names)}", match, True)
        points = sum(c.points * picks[c.player_id]["multiplier"] for c in group)
        players = ", ".join(push_name(snap, picks[c.player_id]) for c in group)
        push(notifier, snap, f"▶️ Started: {players}, {points:+} {plural(points)}", match, True,
             group[0].player_id if len(group) == 1 else None)
    grouped = [change for group in starters.values() for change in group]
    for change in changes:
        if change not in grouped:
            print_change(change, snap, now, notifier)


def print_bonus(old, new, now, notifier=None):
    """The bonus tally for each of the team's matches: at full time, if it changes, when final."""
    picked = {p["element"] for p in new.picks}
    matches = dict.fromkeys(e["fixture"] for p in new.picks
                            for e in new.live.get(p["element"], {}).get("explain", []))
    for fixture_id in matches:
        if fixture_id not in old.fixtures or fixture_id not in new.fixtures:
            continue
        before, after = bonus_tally(old, fixture_id), bonus_tally(new, fixture_id)
        final = new.fixtures[fixture_id]["finished"]
        if final and not old.fixtures[fixture_id]["finished"]:
            title = "Final bonus" + (" (changed)" if before and before != after else "")
        elif before != after:
            title = "Provisional bonus" + (" changed" if before else "")
        else:
            continue
        bps = {s["element"]: s["value"] for stat in new.fixtures[fixture_id]["stats"]
               if stat["identifier"] == "bps" for s in stat["h"] + stat["a"]}
        ranked = sorted(after.items(), key=lambda item: (-item[1], -bps.get(item[0], 0)))
        names = ", ".join(
            f"{bonus} {new.players[p]['web_name']}{'*' if p in picked else ''} ({bps.get(p, 0)} bps)"
            for p, bonus in ranked)
        # Matches with only bench players in them are not worth a notification
        counts = any(e["fixture"] == fixture_id for p in new.picks if p["multiplier"]
                     for e in new.live.get(p["element"], {}).get("explain", []))
        match = score_line(new, fixture_id)
        announce(now, f"{title}, {match}: {names or 'none'}", notify=counts)
        if counts:
            active = [p["element"] for p in new.picks if p["multiplier"]]
            # After the first tally, only a change to the team's own points makes a sound
            silent = bool(before) and all(before.get(p) == after.get(p) for p in active)
            push(notifier, new, f"⭐ {title}: {match}", names or "none", silent,
                 player_id=next((p for p, _ in ranked if p in active), None))


def print_autosubs(old, new, now, notifier=None):
    before = {p["element"]: p["multiplier"] for p in old.picks}
    for pick in new.picks:
        was = before.get(pick["element"], 0)
        if bool(was) != bool(pick["multiplier"]):
            action = "comes in from the bench" if pick["multiplier"] else "drops to the bench"
            announce(now, f"Autosub: {new.players[pick['element']]['web_name']} {action}",
                     notify=bool(pick["multiplier"]))
            if pick["multiplier"]:
                points = player_points(new, pick["element"]) * pick["multiplier"]
                push(notifier, new, f"🔁 {push_name(new, pick)} autosubbed in, {points:+} {plural(points)}",
                     player_id=pick["element"])


def off_summary(snap, player_id, fixture_id, minutes, multiplier):
    """What coming off means for a player's points, as a list of short phrases."""
    position = POSITIONS[snap.players[player_id]["element_type"]]
    stats = {identifier: stat for (fixture, identifier), stat in player_stats(snap, player_id).items()
             if fixture == fixture_id}
    # FPL's conceded count covers the whole gameweek, so it is unclear with two matches
    single_match = len(snap.live[player_id]["explain"]) == 1
    conceded = stats.get("goals_conceded", {"value": 0})["value"]
    reward = snap.scoring["clean_sheets"][position] * multiplier
    loses_goals = snap.scoring["goals_conceded"][position] < 0
    clean_sheet = "clean_sheets" in stats
    parts, at_risk = [], False

    if minutes < 60:
        parts.append(f"{60 - minutes} min short of 60")
        if reward and single_match and not conceded:
            parts.append(f"misses the clean sheet ({reward:+})")
    if "red_cards" in stats:
        # Goals conceded still count against a player who was sent off
        at_risk = loses_goals or clean_sheet
        if clean_sheet:
            parts.append(f"clean sheet ({reward:+}) can still be lost")
        elif loses_goals:
            parts.append("can still lose points for goals conceded")
    elif clean_sheet:
        parts.append(f"clean sheet safe ({reward:+})")

    points = sum(stat["points"] for stat in stats.values()) * multiplier
    parts.append(f"on {points} {plural(points)}" if at_risk
                 else f"locked on {points} {plural(points)}, apart from bonus")
    return parts


def print_off(off, snap, now, notifier=None):
    """Players in the squad who have left the pitch."""
    picks = {p["element"]: p for p in snap.picks}
    for player_id, fixture_id, minutes in off:
        pick = picks.get(player_id)
        if pick is None or snap.fixtures[fixture_id]["finished_provisional"]:
            continue
        sent_off = any(s["identifier"] == "red_cards" for e in snap.live[player_id]["explain"]
                       if e["fixture"] == fixture_id for s in e["stats"])
        when = "at half-time" if minutes == 45 and not sent_off else f"after {minutes} min"
        what = f"{'was sent off' if sent_off else 'came off'} {when}"
        summary = ", ".join(off_summary(snap, player_id, fixture_id, minutes, pick["multiplier"] or 1))
        match = score_line(snap, fixture_id)
        note = f" [{role(pick)}]" if role(pick) else ""
        notify = bool(pick["multiplier"])
        announce(now, f"{snap.players[player_id]['web_name']}{note} {what}: {summary}", match, notify)
        if notify:
            push(notifier, snap, f"{'🟥' if sent_off else '🔻'} {push_name(snap, pick)} {what}",
                 f"{summary[0].upper()}{summary[1:]}\n{match}", player_id=player_id)


def before_kickoff(snap):
    """The same team with nothing played yet."""
    fixtures = {i: dict(f, started=False, finished=False, finished_provisional=False)
                for i, f in snap.fixtures.items()}
    return replace(snap, live={}, fixtures=fixtures)


def day_time(when):
    return f"{when.astimezone():%a %d %b, %H:%M}"


def time_left(delta):
    minutes = max(1, round(delta.total_seconds() / 60))
    return "1 hour" if minutes == 60 else f"{minutes} minute{'s' if minutes > 1 else ''}"


class Watcher:
    """Follows the gameweeks. Each step() does whatever is due and returns how long to sleep."""

    def __init__(self, poller, live_wait, idle_wait, notifier=None, label=""):
        self.poller = poller
        self.source = poller.source
        self.live_wait = live_wait
        self.idle_wait = idle_wait
        self.notifier = notifier
        self.label = label           # added to the start message, for the demo
        self.schedule = None
        self.previous = None         # last snapshot of this gameweek
        self.pitch = PitchTracker()  # who has come off
        self.scan_due = False        # one more comparison is owed after scanning stops
        self.saw_kickoff = False     # running since before this gameweek's first match
        self.sent = set()            # status messages already sent, as (kind, gameweek)
        self.unavailable = False
        self.sleeping_until = None

    def run(self):
        while not self.source.finished():
            self.source.sleep(self.step())
        if self.notifier:
            self.notifier.finish()

    def step(self):
        try:
            self.update()
        except requests.RequestException as error:
            if not self.unavailable:   # one line per outage, however long it lasts
                print(f"{clock_label(self.source.now())} FPL is unavailable, will keep trying: {error}", flush=True)
            self.unavailable = True
        else:
            if self.unavailable and self.schedule.mode != UPDATING:   # which has its own message
                print(f"{clock_label(self.source.now())} FPL is available again", flush=True)
            self.unavailable = False
        if self.notifier:
            self.notifier.send_waiting()
        return self.wait()

    def update(self):
        last = self.schedule
        # During matches the cached copy will do; otherwise it says when FPL finalises
        schedule = self.poller.schedule(fresh=last is None or last.scan != FAST)
        self.schedule = schedule
        new_gameweek = last is not None and last.gw != schedule.gw
        if last is None or new_gameweek:
            self.previous, self.scan_due, self.saw_kickoff = None, False, new_gameweek
            self.pitch = PitchTracker()
        if schedule.mode == UPDATING:
            self.saw_kickoff = True
        self.report_mode(first=last is None)
        self.remind()

        if schedule.mode == OUTSIDE:
            if self.previous is not None:
                self.finish_gameweek()
        elif self.previous is None or schedule.scan or self.scan_due:
            self.scan()
            self.scan_due = schedule.scan is not None

    def scan(self):
        now, snap = self.source.now(), self.poller.snapshot()
        off = self.pitch.update(snap)
        if self.previous is None:
            print_team(snap)
            print(flush=True)
            if self.schedule.mode == UPDATING:
                self.status("ready", f"✅ Gameweek {snap.gw}: FPL updated, team loaded",
                            f"Waiting for the first match: {self.first_match(snap)}")
            if self.schedule.mode == UPDATING or not self.saw_kickoff:
                self.previous = snap
                return
            # FPL's update ran past kickoff, so report everything since then
            self.previous = before_kickoff(snap)
        changes = diff(self.previous, snap)
        print_changes(changes, snap, now, self.notifier)
        print_off(off, snap, now, self.notifier)
        print_bonus(self.previous, snap, now, self.notifier)
        print_autosubs(self.previous, snap, now, self.notifier)
        if any(c.points for c in changes) or total_points(self.previous) != total_points(snap):
            print(f"               Total: {total_points(snap)} points", flush=True)
        self.previous = snap

    def finish_gameweek(self):
        """One last comparison, for autosubs and late corrections."""
        self.scan()
        print_team(self.previous)
        print(flush=True)
        self.status("final", f"🏁 Gameweek {self.previous.gw} is final",
                    f"Total: {total_points(self.previous)} pts")
        self.previous, self.scan_due = None, False

    def first_match(self, snap):
        kickoff = self.schedule.first_kickoff
        if kickoff is None:
            return "no kickoff time yet"
        matches = [score_line(snap, i) for i, f in snap.fixtures.items()
                   if f["kickoff_time"] and datetime.fromisoformat(f["kickoff_time"]) == kickoff]
        return f"{', '.join(matches)}, {day_time(kickoff)}"

    def report_mode(self, first):
        gw, mode = self.schedule.gw, self.schedule.mode
        if first:
            self.sent.add((mode, gw))
            if mode == LIVE:
                self.sent.add((UPDATING, gw))
            text = {UPDATING: f"Gameweek {gw} deadline has passed, loading your team",
                    LIVE: f"Gameweek {gw} is under way, scanning for updates",
                    OUTSIDE: self.next_deadline()}[mode]
            self.status("started", "FPL scanner started", self.label + text)
        elif mode == UPDATING:
            self.status(UPDATING, f"🔒 Gameweek {gw} deadline has passed", "FPL is updating")
        elif mode == LIVE:
            self.status(LIVE, f"🟢 Gameweek {gw} is under way", "Scanning for updates")

    def next_deadline(self):
        if self.schedule.deadline is None:
            return "No more deadlines this season"
        return f"Gameweek {self.schedule.next_gw} deadline: {day_time(self.schedule.deadline)}"

    def remind(self):
        deadline = self.schedule.deadline
        if deadline is None:
            return
        left = deadline - self.source.now()
        if left.total_seconds() > 0 and left <= REMINDER:
            gw = self.schedule.next_gw
            self.status("reminder", f"⏰ Gameweek {gw} deadline in {time_left(left)}", day_time(deadline), gw)

    def status(self, kind, title, body, gw=None):
        """Print and send a status message, once per gameweek."""
        key = kind, gw or self.schedule.gw
        if key in self.sent:
            return
        self.sent.add(key)
        announce(self.source.now(), title, body, notify=True)
        if self.notifier:
            self.notifier.add(title, body)

    def wait(self):
        """Seconds until there is something to do."""
        schedule = self.schedule
        if schedule is None:
            return RETRY_WAIT
        if self.unavailable:
            wait = self.live_wait if schedule.scan == FAST else RETRY_WAIT
        elif schedule.scan:
            wait = self.live_wait if schedule.scan == FAST else self.idle_wait
        else:
            wait = SCHEDULE_CHECK
            if schedule.wake and schedule.wake != self.sleeping_until:
                print(f"{clock_label(self.source.now())} Sleeping until {day_time(schedule.wake)}", flush=True)
            self.sleeping_until = schedule.wake
        if self.notifier and self.notifier.waiting:
            wait = min(wait, RETRY_WAIT)
        if schedule.wake:
            wait = min(wait, max(1, (schedule.wake - self.source.now()).total_seconds()))
        return wait


def print_once(poller):
    try:
        schedule = poller.schedule()
        if schedule.gw is None:
            print("The season has not started: there is no gameweek to show yet")
            return
        print_team(poller.snapshot())
    except requests.RequestException as error:
        raise SystemExit(f"FPL is not available right now, probably because it is updating. "
                         f"Try again in a few minutes. ({error})")


def main():
    parser = argparse.ArgumentParser(description="Print live FPL points changes for a team")
    parser.add_argument("--team", type=int, required=True, help="FPL team ID")
    parser.add_argument("--once", action="store_true", help="print the current state and exit")
    parser.add_argument("--interval", type=int, default=30, help="seconds between polls during matches")
    parser.add_argument("--idle-interval", type=int, default=300, help="seconds between polls while FPL confirms bonus and final points")
    parser.add_argument("--demo", action="store_true", help="replay a finished gameweek instead of live data")
    parser.add_argument("--event", type=int, help="demo: gameweek to replay (default: latest finished)")
    parser.add_argument("--seed", type=int, default=1, help="demo: same seed, same timeline")
    parser.add_argument("--speed", type=float, default=300,
                        help="demo: simulated seconds per real second, 0 for no waiting (default: 300)")
    parser.add_argument("--record", action="store_true", help="save every API response to recordings/")
    parser.add_argument("--notify", action="store_true", help="send notifications to your phone through Telegram")
    parser.add_argument("--photos", action="store_true", help="include player headshots in notifications")
    args = parser.parse_args()
    if args.notify and args.once:
        parser.error("--once cannot be used with --notify")
    if args.demo and args.once:
        parser.error("--once cannot be used with --demo")

    telegram = load_telegram()
    if args.notify and telegram is None:
        parser.error("Telegram is not set up yet: run python3 telegram_setup.py first")

    source = LiveSource()
    try:
        Poller(source, args.team).check_team()
    except TeamNotFound as error:
        parser.error(str(error))
    except requests.RequestException:
        pass   # FPL is updating or unreachable, so this is checked again later
    if args.demo:
        try:
            source = DemoSource(source.get, args.team, args.event, args.seed, args.speed)
        except requests.RequestException as error:
            raise SystemExit(f"FPL is not available right now, so the demo cannot load. ({error})")
        except ValueError as error:
            parser.error(str(error))
    if args.record:
        folder = Path(__file__).parent / "recordings"
        folder.mkdir(exist_ok=True)
        path = folder / f"team{args.team}_{datetime.now():%Y-%m-%d_%H%M%S}.jsonl.gz"
        source = RecordingSource(source, path)
        print(f"Recording to {path}")
    poller = Poller(source, args.team)
    if args.once:
        print_once(poller)
        return
    notifier = None
    if args.notify:
        notifier = TelegramNotifier(telegram["token"], telegram["chat_id"], args.team, args.photos)
        print("Sending notifications to Telegram")
    print("Press Ctrl+C to stop")
    label = "Demo. " if args.demo else ""
    try:
        Watcher(poller, args.interval, args.idle_interval, notifier, label).run()
    except TeamNotFound as error:
        raise SystemExit(f"Stopped: {error}")
    except KeyboardInterrupt:
        print("\nStopped")
        if notifier and notifier.waiting:
            print(f"{len(notifier.waiting)} notifications were not sent")


if __name__ == "__main__":
    main()
