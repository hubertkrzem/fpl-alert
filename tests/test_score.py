"""The score shown in alerts. FPL often updates it a minute or two after crediting the scorer,
so it is worked out from the players' goals when those are ahead."""
import pytest

from helpers import match
from scanner import score_line

GOAL, OWN_GOAL = {"minutes": 30, "goals_scored": 1}, {"minutes": 30, "own_goals": 1}


@pytest.mark.parametrize("fpl_score, players, expected", [
    pytest.param((1, 0), {"Forward": GOAL, "Captain": GOAL}, "2-0", id="second goal for the same team"),
    pytest.param((1, 0), {"Forward": GOAL, "Rival": GOAL}, "1-1", id="goal for the other team"),
    pytest.param((0, 0), {"Defender": OWN_GOAL}, "0-1", id="own goal counts for the other team"),
    pytest.param((1, 0), {}, "1-0", id="score updated before the scorer"),
    pytest.param((1, 1), {"Forward": GOAL, "Rival": GOAL}, "1-1", id="both up to date"),
    pytest.param((None, None), {}, "0-0", id="FPL leaves the score empty at kickoff"),
    pytest.param((None, None), {"Forward": GOAL}, "1-0", id="goal before there is any score"),
])
def test_score(fpl_score, players, expected):
    assert score_line(match(30, fpl_score, **players), 1) == f"HOM {expected} AWY (30')"


def test_goals_in_the_other_match_of_a_double_gameweek_do_not_count():
    """The same player's goal in fixture 2 must not change the score of fixture 1."""
    snap = match(30, (0, 0), double_gameweek=True, Forward={"minutes": 30})
    snap.live[4]["explain"][1]["stats"].append({"identifier": "goals_scored", "value": 1, "points": 4})
    assert score_line(snap, 1) == "HOM 0-0 AWY (30')"


def test_known_limit_ruled_out_goal_stays_until_the_score_updates():
    """The scorer loses the goal first, but a higher score could also mean the scorer is not
    credited yet, so FPL's score is kept until it changes."""
    assert score_line(match(30, (1, 0), Forward={"minutes": 30}), 1) == "HOM 1-0 AWY (30')"
