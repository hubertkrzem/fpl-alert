"""Live FPL scanner: prints your team, then every points change as it happens.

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
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import requests

from demo import POSITIONS, DemoSource
from notify import TelegramNotifier, load_telegram

BASE_URL = "https://fantasy.premierleague.com/api/"
BOOTSTRAP_MAX_AGE = 600  # seconds; it is a large response that rarely changes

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
        response = self.session.get(BASE_URL + path, timeout=15)
        response.raise_for_status()
        return response.json()

    def now(self):
        return datetime.now(timezone.utc)

    def sleep(self, seconds):
        time.sleep(seconds)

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


class Poller:
    """Builds snapshots of one team from any source."""

    def __init__(self, source, team_id):
        self.source = source
        self.team_id = team_id
        self.bootstrap = None
        self.bootstrap_time = None

    def snapshot(self):
        get, now = self.source.get, self.source.now()
        if self.bootstrap is None or (now - self.bootstrap_time).total_seconds() > BOOTSTRAP_MAX_AGE:
            self.bootstrap = get("bootstrap-static/")
            self.bootstrap_time = now

        gw = next((e["id"] for e in self.bootstrap["events"] if e["is_current"]), None)
        if gw is None:
            raise RuntimeError("The season has not started: there is no current gameweek")

        return Snapshot(
            gw=gw,
            picks=get(f"entry/{self.team_id}/event/{gw}/picks/")["picks"],
            live=by_id(get(f"event/{gw}/live/")["elements"]),
            fixtures=by_id(get(f"fixtures/?event={gw}")),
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
    """Every stat change for the picked players between two snapshots."""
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
                changes.append(Change(pid, fixture_id, label, a["value"], b["value"], points, identifier, kind=kind))
                continue
            if identifier in ("saves", "defensive_contribution"):
                change = progress_change(pid, key, a, b, position, new.scoring)
                if change:
                    changes.append(change)
                continue
            label = LABELS.get(identifier, identifier)
            if b["value"] < a["value"]:
                label += " reduced" if identifier == "bonus" and b["value"] else " removed"

            if fixture_id in conceded_in and identifier == "clean_sheets":
                continue   # reported together with the goal
            if identifier == "goals_conceded" and fixture_id in conceded_in:
                sheet = (fixture_id, "clean_sheets")
                points += after.get(sheet, empty)["points"] - before.get(sheet, empty)["points"]
                if position == "MID" and a["value"] and b["value"]:
                    continue   # only the first goal costs a midfielder anything
                label = conceded_label(a["value"], b["value"], sheet in after)
            changes.append(Change(pid, fixture_id, label, a["value"], b["value"], points, identifier))
    return changes


def started(snap, player_id, fixture_id, minutes):
    """Whether the player was in the starting XI, rather than coming on later."""
    element = snap.live[player_id]
    if len(element["explain"]) == 1 and element["stats"]["starts"]:
        return True
    # In case FPL fills in "starts" late: starters have played as long as the match has
    fixture = snap.fixtures.get(fixture_id)
    return fixture is not None and fixture["minutes"] - minutes <= START_LEEWAY


def progress_change(player_id, key, a, b, position, scoring):
    """A step towards save or defensive points, or None if it no longer matters."""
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
            return None   # already scored, and it only scores once
    if new < old:   # FPL corrected the count
        return Change(player_id, fixture_id, label + " reduced", old, new, points, identifier, notify=bool(points))
    return Change(player_id, fixture_id, label, old, new, points, identifier,
                  notify=bool(points), step=(count, target, reward))


def conceded_label(old, new, has_clean_sheet):
    count = abs(new - old)
    label = "Goal conceded" if count == 1 else f"{count} goals conceded"
    if new < old:
        return label + " overturned" + (", clean sheet restored" if has_clean_sheet else "")
    return label + (", clean sheet lost" if old == 0 else "")


def player_points(snap, player_id):
    return sum(s["points"] for s in player_stats(snap, player_id).values())


def total_points(snap):
    return sum(player_points(snap, p["element"]) * p["multiplier"] for p in snap.picks)


def is_live(fixture):
    # "finished" only becomes true once bonus is confirmed, so late changes are kept
    return fixture["started"] and not fixture["finished"]


def score_line(snap, fixture_id):
    f = snap.fixtures.get(fixture_id)
    if f is None:
        return f"fixture {fixture_id}"
    home, away = snap.teams[f["team_h"]]["short_name"], snap.teams[f["team_a"]]["short_name"]
    if not f["started"]:
        return f"{home} v {away}"
    state = "FT" if f["finished"] or f["finished_provisional"] else f"{f['minutes']}'"
    return f"{home} {f['team_h_score']}-{f['team_a_score']} {away} ({state})"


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
        added = change.new_value - change.old_value
        label = f"{added} {label}s" if added > 1 else f"{ordinal(change.new_value)} {label}"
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
        # Nor is a final tally that only confirms the provisional one
        notify = counts and before != after
        match = score_line(new, fixture_id)
        announce(now, f"{title}, {match}: {names or 'none'}", notify=notify)
        if notify:
            active = [p["element"] for p in new.picks if p["multiplier"]]
            push(notifier, new, f"⭐ {title}: {match}", names or "none",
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


def next_wait(snap, now, live_wait, idle_wait):
    """Poll quickly during matches, slowly otherwise, without sleeping past a kickoff."""
    if any(is_live(f) for f in snap.fixtures.values()):
        return live_wait
    waits = [
        (datetime.fromisoformat(f["kickoff_time"]) - now).total_seconds()
        for f in snap.fixtures.values() if f["kickoff_time"] and not f["started"]
    ]
    return max(live_wait, min([idle_wait, *waits]))


def watch(poller, live_wait, idle_wait, notifier=None):
    source = poller.source
    previous = None
    while not source.finished():
        wait, now = live_wait, source.now()
        try:
            snap = poller.snapshot()
        except requests.RequestException as error:
            # FPL returns errors while it updates; keep the last snapshot and retry
            print(f"{clock_label(now)} API unavailable, retrying: {error}", flush=True)
        else:
            if previous is None or previous.gw != snap.gw:
                print_team(snap)
                print("\nWatching for changes (Ctrl+C to stop)", flush=True)
            else:
                changes = diff(previous, snap)
                print_changes(changes, snap, now, notifier)
                print_bonus(previous, snap, now, notifier)
                print_autosubs(previous, snap, now, notifier)
                if any(c.points for c in changes) or total_points(previous) != total_points(snap):
                    print(f"               Total: {total_points(snap)} points", flush=True)
            previous = snap
            wait = next_wait(snap, now, live_wait, idle_wait)
        if notifier:
            notifier.send_waiting()
        source.sleep(wait)
    if notifier:
        notifier.finish()
    print_team(previous)


def main():
    parser = argparse.ArgumentParser(description="Print live FPL points changes for a team")
    parser.add_argument("--team", type=int, required=True, help="FPL team ID")
    parser.add_argument("--once", action="store_true", help="print the current state and exit")
    parser.add_argument("--interval", type=int, default=30, help="seconds between polls during matches")
    parser.add_argument("--idle-interval", type=int, default=300, help="seconds between polls otherwise")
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
        source.get(f"entry/{args.team}/")
    except requests.HTTPError as error:
        if error.response.status_code == 404:
            parser.error(f"no FPL team has the ID {args.team}")
        raise
    if args.demo:
        try:
            source = DemoSource(source.get, args.team, args.event, args.seed, args.speed)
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
        print_team(poller.snapshot())
        return
    notifier = None
    if args.notify:
        notifier = TelegramNotifier(telegram["token"], telegram["chat_id"], args.team, args.photos)
        print("Sending notifications to Telegram")
        notifier.add("FPL scanner started", "Demo gameweek" if args.demo else "Watching for live changes")
    try:
        watch(poller, args.interval, args.idle_interval, notifier)
    except KeyboardInterrupt:
        print("\nStopped")
        if notifier and notifier.waiting:
            print(f"{len(notifier.waiting)} notifications were not sent")


if __name__ == "__main__":
    main()
