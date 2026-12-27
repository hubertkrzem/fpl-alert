"""Several things happen between two checks, such as during an FPL outage: each gets its own alert."""
from helpers import alerts, match


def test_two_goals_an_assist_and_a_card():
    """Four events, four alerts, with the goals numbered in order."""
    before = match(60, Captain={"minutes": 60})
    after = match(66, (3, 0), Captain={"minutes": 66, "goals_scored": 2, "assists": 1, "yellow_cards": 1})
    assert alerts(before, after) == [
        "⚽ Captain (C) goal, +8 pts", "⚽ Captain (C) 2nd goal, +8 pts",
        "🅰️ Captain (C) assist, +6 pts", "🟨 Captain (C) yellow card, -2 pts"]


def test_numbering_carries_on_from_earlier_goals():
    before = match(60, Forward={"minutes": 60, "goals_scored": 1})
    after = match(66, Forward={"minutes": 66, "goals_scored": 3})
    assert alerts(before, after) == ["⚽ Forward 2nd goal, +4 pts", "⚽ Forward 3rd goal, +4 pts"]


def test_three_goals_conceded():
    """The clean sheet goes with the first goal and the extra point with the second."""
    before = match(65, Defender={"minutes": 65})
    after = match(75, (0, 3), Defender={"minutes": 75, "goals_conceded": 3})
    assert alerts(before, after) == [
        "🥅 Defender goal conceded, clean sheet lost, -4 pts",
        "🥅 Defender goal conceded, -1 pt", "🥅 Defender goal conceded, 0 pts"]


def test_points_always_add_up_to_fpls_own():
    """FPL can update the goal count before the points. The alerts must add up to what it has given
    so far, and the missing point is sent when it arrives."""
    before = match(65, Defender={"minutes": 65})
    counted, scored = [match(75, (0, 2), Defender={"minutes": 75, "goals_conceded": 2}) for _ in range(2)]
    breakdown = counted.live[2]["explain"][0]["stats"]
    breakdown[:] = [stat for stat in breakdown if stat["identifier"] != "goals_conceded"]
    assert alerts(before, counted, scored) == [
        "🥅 Defender goal conceded, clean sheet lost, -4 pts", "🥅 Defender goal conceded, 0 pts",
        "🥅 Defender goals conceded, -1 pt"]


def test_two_goals_ruled_out():
    before = match(65, Defender={"minutes": 65, "goals_conceded": 2})
    after = match(66, Defender={"minutes": 66})
    assert alerts(before, after) == [
        "✅ Defender goal conceded overturned, +1 pt",
        "✅ Defender goal conceded overturned, clean sheet restored, +4 pts"]


def test_two_sets_of_saves(capsys):
    """1 save to 7 passes both 3 and 6, with 1 left over towards the next point."""
    before = match(30, Keeper={"minutes": 30, "saves": 1})
    after = match(50, Keeper={"minutes": 50, "saves": 7})
    assert alerts(before, after) == ["🧤 Keeper 3/3 saves, +1 pt"] * 2
    assert "now 1/3 towards the next" in capsys.readouterr().out


def test_start_and_60_minutes_both_missed():
    """Two separate points, so two alerts rather than one "+2"."""
    assert alerts(match(0), match(75, Forward={"minutes": 75})) == [
        "▶️ Started: Forward, +1 pt", "⏱️ Forward played 60 minutes, +1 pt"]


def test_two_players_at_once():
    before = match(30, Forward={"minutes": 30}, Midfielder={"minutes": 30})
    after = match(30, (1, 0), Forward={"minutes": 30, "goals_scored": 1}, Midfielder={"minutes": 30, "assists": 1})
    assert sorted(alerts(before, after)) == ["⚽ Forward goal, +4 pts", "🅰️ Midfielder assist, +3 pts"]


def test_scored_and_ruled_out_between_checks_is_invisible():
    """Known limit: both checks look the same, so there is nothing to report."""
    same = {"Forward": {"minutes": 30}}
    assert alerts(match(30, **same), match(30, **same)) == []
