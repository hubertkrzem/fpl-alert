"""One thing happens: which alert is sent, and for how many points."""
import pytest

from helpers import alerts, match, scan


@pytest.mark.parametrize("stat, value, expected", [
    ("goals_scored", 1, "⚽ Forward goal, +4 pts"),
    ("assists", 1, "🅰️ Forward assist, +3 pts"),
    ("yellow_cards", 1, "🟨 Forward yellow card, -1 pt"),
    ("red_cards", 1, "🟥 Forward red card, -3 pts"),
    ("own_goals", 1, "🤦 Forward own goal, -2 pts"),
    ("penalties_missed", 1, "🙈 Forward penalty missed, -2 pts"),
])
def test_single_events(stat, value, expected):
    """The basic events, each sending one alert with FPL's points."""
    before = match(30, Forward={"minutes": 30})
    after = match(30, Forward={"minutes": 30, stat: value})
    assert alerts(before, after) == [expected]


def test_captain_points_are_doubled():
    """A forward's goal is 4 points, so the captain's alert must say 8."""
    before = match(30, Captain={"minutes": 30})
    after = match(30, Captain={"minutes": 30, "goals_scored": 1})
    assert alerts(before, after) == ["⚽ Captain (C) goal, +8 pts"]


def test_bench_player_sends_nothing(capsys):
    """Your FPL bench is console only: printed and marked [bench], with no phone alert."""
    before = match(30, Benched={"minutes": 30})
    after = match(30, Benched={"minutes": 30, "goals_scored": 1})
    assert alerts(before, after) == []
    line = next(l for l in capsys.readouterr().out.splitlines() if "Goal" in l)
    assert "Benched [bench]" in line and "🔔" not in line


def test_nothing_happens_nothing_is_sent():
    """Minutes tick up at every check, which must not send anything."""
    assert alerts(match(30, Forward={"minutes": 30}), match(31, Forward={"minutes": 31})) == []


def test_starters_share_one_silent_alert():
    """Players starting the same match arrive together, without a sound."""
    playing = {"minutes": 1}
    sent = scan(match(0), match(1, Keeper=playing, Defender=playing, Captain=playing)).sent
    assert [(title, silent) for title, _, silent in sent] == [
        ("▶️ Started: Keeper, Defender, Captain (C), +4 pts", True)]


def test_coming_off_the_bench_is_not_starting():
    """A player whose first minute comes late in the match is a substitute."""
    after = match(70, Midfielder={"minutes": 1, "starts": 0})
    assert alerts(match(69), after) == ["🔄 Midfielder came on, +1 pt"]


def test_starter_is_recognised_when_fpl_fills_in_starts_late():
    """FPL may not mark starters straight away; having played the whole match so far is enough."""
    after = match(2, Midfielder={"minutes": 2, "starts": 0})
    assert alerts(match(0), after) == ["▶️ Started: Midfielder, +1 pt"]


def test_60_minutes_and_clean_sheet_are_separate():
    """Two alerts, because the 60-minute point counts even without a clean sheet."""
    before, after = match(59, Defender={"minutes": 59}), match(60, Defender={"minutes": 60})
    assert alerts(before, after) == ["⏱️ Defender played 60 minutes, +1 pt", "🧱 Defender clean sheet, +4 pts"]


def test_no_clean_sheet_alert_for_a_forward():
    """Forwards get nothing for a clean sheet, so only the 60 minutes count."""
    before, after = match(59, Forward={"minutes": 59}), match(60, Forward={"minutes": 60})
    assert alerts(before, after) == ["⏱️ Forward played 60 minutes, +1 pt"]


@pytest.mark.parametrize("name, minutes, expected", [
    ("Defender", 70, "🥅 Defender goal conceded, clean sheet lost, -4 pts"),
    ("Midfielder", 70, "🥅 Midfielder goal conceded, clean sheet lost, -1 pt"),
    ("Defender", 20, "🥅 Defender goal conceded, clean sheet lost, 0 pts"),
])
def test_first_goal_conceded(name, minutes, expected):
    """One alert for the goal and the lost clean sheet. Before 60 there were no points to lose yet."""
    before = match(minutes, **{name: {"minutes": minutes}})
    after = match(minutes, (0, 1), **{name: {"minutes": minutes, "goals_conceded": 1}})
    assert alerts(before, after) == [expected]


@pytest.mark.parametrize("conceded, expected", [
    (2, "🥅 Defender goal conceded, -1 pt"),
    (3, "🥅 Defender goal conceded, 0 pts"),
    (4, "🥅 Defender goal conceded, -1 pt"),
])
def test_every_second_goal_conceded_costs_a_point(conceded, expected):
    """Every goal is reported, but only the 2nd, 4th and so on cost a point."""
    before = match(70, Defender={"minutes": 70, "goals_conceded": conceded - 1})
    after = match(70, Defender={"minutes": 70, "goals_conceded": conceded})
    assert alerts(before, after) == [expected]


def test_midfielder_is_only_told_about_the_first_goal():
    """After the clean sheet is gone, conceding costs a midfielder nothing."""
    before = match(70, Midfielder={"minutes": 70, "goals_conceded": 1})
    after = match(70, Midfielder={"minutes": 70, "goals_conceded": 2})
    assert alerts(before, after) == []


@pytest.mark.parametrize("name, stat, almost, target, expected", [
    ("Keeper", "saves", 2, 3, "🧤 Keeper 3/3 saves, +1 pt"),
    ("Defender", "defensive_contribution", 9, 10, "🛡️ Defender 10/10 defensive actions, +2 pts"),
    ("Midfielder", "defensive_contribution", 11, 12, "🛡️ Midfielder 12/12 defensive actions, +2 pts"),
])
def test_saves_and_defensive_actions_only_alert_when_they_score(name, stat, almost, target, expected, capsys):
    """No "almost there" alerts: 2/3, 9/10 and 11/12 are console only."""
    steps = [match(30, **{name: {"minutes": 30, stat: count}}) for count in (almost - 1, almost, target)]
    assert alerts(*steps) == [expected]
    assert f"{almost}/{target}, 1 more" in capsys.readouterr().out


def test_defensive_actions_score_only_once(capsys):
    """An 11th action must not send a second alert, or carry on counting in the console."""
    before = match(30, Defender={"minutes": 30, "defensive_contribution": 10})
    after = match(30, Defender={"minutes": 30, "defensive_contribution": 11})
    assert alerts(before, after) == []
    assert "Defensive actions" not in capsys.readouterr().out


def test_goal_ruled_out():
    """FPL removes the goal and its points after a VAR check."""
    before = match(65, (1, 0), Forward={"minutes": 65, "goals_scored": 1})
    after = match(65, Forward={"minutes": 65})
    assert alerts(before, after) == ["❌ Forward goal removed, -4 pts"]


def test_conceded_goal_ruled_out_restores_the_clean_sheet():
    """The clean sheet points come back with it."""
    before = match(70, (0, 1), Defender={"minutes": 70, "goals_conceded": 1})
    after = match(70, Defender={"minutes": 70})
    assert alerts(before, after) == ["✅ Defender goal conceded overturned, clean sheet restored, +4 pts"]


def test_defensive_actions_corrected_below_the_target():
    """FPL sometimes takes an action away, and the points go with it."""
    before = match(60, Forward={"minutes": 60, "defensive_contribution": 12})
    after = match(60, Forward={"minutes": 60, "defensive_contribution": 11})
    assert alerts(before, after) == ["❌ Forward defensive actions reduced, -2 pts"]


def bonus_alerts(*tallies, final=None):
    """[(title without the score, silent)] for each bps tally at full time, then the final bonus."""
    playing = {"Forward": {"minutes": 90}, "Captain": {"minutes": 90}}
    checks = [match(90, **playing)] + [match(90, full_time=True, bps=bps, **playing) for bps in tallies]
    if final:
        checks.append(match(90, confirmed=True, bps=tallies[-1], bonus=final, **playing))
    return [(title.split(":")[0], silent) for title, _, silent in scan(*checks).sent]


def test_bonus_confirmed_unchanged_is_silent():
    """The full-time tally makes a sound. FPL confirming the same points later does not."""
    assert bonus_alerts({"Forward": 40, "Rival": 30, "Keeper": 20},
                        final={"Forward": 3, "Rival": 2, "Keeper": 1}) == [
        ("⭐ Provisional bonus", False), ("⭐ Final bonus", True)]


def test_bonus_change_for_your_player_makes_a_sound():
    """Forward drops from 3 to 2, as Rogers did overnight in gameweek 18."""
    assert bonus_alerts({"Forward": 40, "Rival": 30, "Keeper": 20}, {"Forward": 40, "Rival": 41, "Keeper": 20}) == [
        ("⭐ Provisional bonus", False), ("⭐ Provisional bonus changed", False)]


def test_bonus_change_for_other_players_is_silent():
    """Only Rival and a bench player swap, so your points stay the same."""
    assert bonus_alerts({"Forward": 40, "Rival": 30, "Benched": 20}, {"Forward": 40, "Rival": 30, "Benched": 35}) == [
        ("⭐ Provisional bonus", False), ("⭐ Provisional bonus changed", True)]


def test_final_bonus_that_differs_from_provisional_makes_a_sound():
    """Your player loses their only bonus point when FPL confirms it."""
    assert bonus_alerts({"Rival": 40, "Benched": 30, "Forward": 20}, final={"Rival": 3, "Benched": 2, "Keeper": 1}) == [
        ("⭐ Provisional bonus", False), ("⭐ Final bonus (changed)", False)]


def test_tied_players_share_the_higher_bonus():
    """Two players level on top get 3 each, and the next gets 1."""
    playing = {"Forward": {"minutes": 90}}
    sent = scan(match(90, **playing), match(90, full_time=True, bps={"Forward": 40, "Rival": 40, "Defender": 9},
                                            **playing)).sent
    assert sent[0][1].startswith("3 Forward* (40 bps), 3 Rival (40 bps), 1 Defender* (9 bps)")


def test_autosub():
    """FPL swaps in a bench player when the gameweek is finalised: only the one coming in is sent."""
    played = {"Benched": {"minutes": 90, "goals_scored": 1, "goals_conceded": 1}}
    assert alerts(match(90, confirmed=True, **played), match(90, confirmed=True, benched_in=True, **played)) == [
        "🔁 Benched autosubbed in, +8 pts"]
