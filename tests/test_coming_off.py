"""FPL never says when a player comes off. Their minutes stop while the match carries on,
and the scanner has to notice."""
from helpers import alerts, alerts_with_detail, match


def off(name, minutes, **stats):
    """Checks around a player's minutes stopping: still on, then 2 minutes behind the match."""
    player = {name: {"minutes": minutes, **stats}}
    return match(minutes, **player), match(minutes + 2, **player)


def test_before_60_misses_the_clean_sheet():
    """The case this was built for: off at 56' with nothing conceded."""
    assert alerts_with_detail(*off("Defender", 56)) == [
        ("🔻 Defender came off after 56 min",
         "4 min short of 60, misses the clean sheet (+4), locked on 1 pt, apart from bonus")]


def test_before_60_when_the_clean_sheet_had_already_gone():
    """It must not claim a clean sheet was missed when the team had already conceded."""
    assert alerts_with_detail(*off("Defender", 56, goals_conceded=1)) == [
        ("🔻 Defender came off after 56 min", "4 min short of 60, locked on 1 pt, apart from bonus")]


def test_after_60_clean_sheet_is_safe():
    """Substituted players keep the clean sheet even if the team concedes later."""
    assert alerts_with_detail(*off("Defender", 70)) == [
        ("🔻 Defender came off after 70 min", "Clean sheet safe (+4), locked on 6 pts, apart from bonus")]


def test_off_at_exactly_60():
    """60 minutes is enough: the boundary between a missed and a safe clean sheet."""
    assert alerts_with_detail(*off("Defender", 60)) == [
        ("🔻 Defender came off after 60 min", "Clean sheet safe (+4), locked on 6 pts, apart from bonus")]


def test_goal_after_coming_off_sends_nothing():
    """The team concedes at 80', but FPL's count for the substituted player stays at 0."""
    first, second = off("Defender", 70)
    later = match(80, (0, 1), Defender={"minutes": 70})
    assert alerts(first, second, later) == ["🔻 Defender came off after 70 min"]


def test_forward_has_no_clean_sheet_to_mention():
    assert alerts_with_detail(*off("Forward", 70)) == [
        ("🔻 Forward came off after 70 min", "Locked on 2 pts, apart from bonus")]


def test_half_time():
    """Minutes also stop at 45 for everyone during the break, so nothing is sent until play restarts."""
    on_45 = {"Defender": {"minutes": 45}}
    assert alerts(match(45, **on_45), match(45, **on_45)) == []
    assert alerts(match(45, **on_45), match(47, **on_45)) == ["🔻 Defender came off at half-time"]


def test_captain_values_are_doubled():
    assert alerts_with_detail(*off("Captain", 70)) == [
        ("🔻 Captain (C) came off after 70 min", "Locked on 4 pts, apart from bonus")]


def test_bench_player_is_console_only(capsys):
    assert alerts(*off("Benched", 56)) == []
    assert "Benched [bench] came off after 56 min" in capsys.readouterr().out


def test_one_minute_behind_is_not_off():
    """FPL can update players a moment apart, so a single minute is not enough."""
    assert alerts(match(56, Defender={"minutes": 56}), match(57, Defender={"minutes": 56})) == []


def test_reported_only_once():
    first, second = off("Defender", 56)
    later = [match(clock, Defender={"minutes": 56}) for clock in (60, 70, 80)]
    assert len(alerts(first, second, *later)) == 1


def test_minutes_corrected_after_coming_off():
    """FPL often takes a minute off afterwards. 60 becoming 59 means the clean sheet is missed."""
    checks = [match(60, (0, 1), Midfielder={"minutes": 59, "goals_conceded": 1}),
              match(62, (0, 1), Midfielder={"minutes": 59, "goals_conceded": 1})]
    assert alerts(*checks) == ["🔻 Midfielder came off after 59 min"]


def test_new_substitute_stuck_on_one_minute():
    """FPL leaves new substitutes on 1 minute for a while, which must not look like coming off."""
    sub = lambda minutes: {"Midfielder": {"minutes": minutes, "starts": 0}}
    assert alerts(match(62), match(63, **sub(1)), match(65, **sub(1)), match(66, **sub(4))) == [
        "🔄 Midfielder came on, +1 pt"]


def test_substitute_who_is_taken_off_again():
    """Their minutes never matched the match clock, so it goes by when they stopped rising."""
    sub = lambda minutes: {"Midfielder": {"minutes": minutes, "starts": 0}}
    assert alerts(match(30), match(31, **sub(1)), match(50, **sub(20)), match(52, **sub(20))) == [
        "🔄 Midfielder came on, +1 pt", "🔻 Midfielder came off after 20 min"]


def test_red_card_defender_can_still_lose_points():
    """Goals conceded still count against a sent-off player, so nothing is "locked" or "safe"."""
    before = match(70, Defender={"minutes": 70})
    red = {"Defender": {"minutes": 70, "red_cards": 1}}
    assert alerts_with_detail(before, match(70, **red), match(72, **red)) == [
        ("🟥 Defender red card, -3 pts", "HOM 0-0 AWY (70')"),
        ("🟥 Defender was sent off after 70 min", "Clean sheet (+4) can still be lost, on 3 pts")]


def test_goal_after_a_red_card_loses_the_clean_sheet():
    """The opposite of a substitution: FPL's conceded count keeps rising."""
    red = {"minutes": 70, "red_cards": 1}
    checks = match(72, Defender=red), match(80, (0, 1), Defender={**red, "goals_conceded": 1})
    assert alerts(*checks) == ["🥅 Defender goal conceded, clean sheet lost, -4 pts"]


def test_red_card_forward_is_locked():
    """Forwards lose nothing for goals conceded."""
    red = {"Forward": {"minutes": 70, "red_cards": 1}}
    assert alerts_with_detail(match(70, **red), match(72, **red)) == [
        ("🟥 Forward was sent off after 70 min", "Locked on -1 pt, apart from bonus")]


def test_known_limit_off_at_89_is_missed():
    """FPL's minutes stop at 90, so nobody can fall 2 behind this late. Documents the gap."""
    assert alerts(match(89, Defender={"minutes": 89}), match(90, Defender={"minutes": 89})) == []


def test_starting_the_scanner_after_a_player_came_off():
    """They were already off at the first check, so it is old news."""
    assert alerts(match(70, Defender={"minutes": 56}), match(75, Defender={"minutes": 56})) == []


def test_double_gameweek_substitute_who_started_the_other_match():
    """FPL's "starts" covers both matches, so a substitute here must not be judged as a starter."""
    checks = [match(60, double_gameweek=True)] + [
        match(clock, double_gameweek=True, Midfielder={"minutes": minutes, "starts": 1})
        for clock, minutes in ((61, 1), (63, 3))]
    assert alerts(*checks) == ["🔄 Midfielder came on, +1 pt"]


def test_double_gameweek_does_not_guess_about_the_clean_sheet():
    """FPL's conceded count covers both matches, so it cannot say if this clean sheet was alive."""
    first, second = [match(clock, double_gameweek=True, Defender={"minutes": 56}) for clock in (56, 58)]
    assert alerts_with_detail(first, second) == [
        ("🔻 Defender came off after 56 min", "4 min short of 60, locked on 1 pt, apart from bonus")]
