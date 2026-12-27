"""Short clips of real FPL data from gameweek 17, 26 and 27 December 2026.

The other tests check what we think FPL does. These check what it really did.
"""
from helpers import alerts, alerts_with_detail, recording
from substitutions import PitchTracker


def test_calafiori_comes_off_before_60():
    """CRY 0-0 ARS. He went off at 56' and nothing was sent, which is why these alerts exist.
    Konsa, in the same match, is on the bench."""
    assert alerts_with_detail(*recording("calafiori_off")) == [
        ("🔻 Calafiori came off after 56 min",
         "4 min short of 60, misses the clean sheet (+4), locked on 0 pts, apart from bonus")]


def test_haaland_bonus_at_full_time():
    """NEW 1-2 MCI. The alert that was missed because the scanner was restarted at full time."""
    sent = alerts_with_detail(*recording("full_time_bonus"))
    assert sent == [("⭐ Provisional bonus: NEW 1-2 MCI (FT)",
                     "3 Haaland* (48 bps), 2 J.Murphy (39 bps), 1 Doku (37 bps)")]


def test_restarting_at_full_time_still_misses_the_bonus():
    """The same moment as it happened: the first check is already full time, so there is nothing to
    compare with. Saved progress would fix this, and this test should change when it does."""
    assert alerts(recording("full_time_bonus")[-1]) == []


def test_minutes_trimmed_after_coming_off():
    """IPS 0-0 BRE. FPL showed O.Dango on 59 minutes, then changed it to 58. He is reported once."""
    clip = recording("minutes_trimmed")
    dango = next(p["element"] for p in clip[0].picks)
    assert [snap.live[dango]["stats"]["minutes"] for snap in clip][-2:] == [59, 58]
    assert alerts(*clip) == ["🔻 O.Dango came off after 58 min"]


def test_substitute_stuck_on_one_minute():
    """TOT v BOU. Evanilson came on and stayed on 1 minute while the match moved on 2.
    An early version would have said he had come off."""
    clip, tracker = recording("new_sub_stuck_on_1"), PitchTracker()
    names = {clip[0].players[player]["web_name"] for snap in clip for player, _, _ in tracker.update(snap)}
    assert "Evanilson" not in names
    assert "Kluivert" in names   # who did come off
