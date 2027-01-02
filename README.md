# FPL Alert

Live Fantasy Premier League alerts for your team. The scanner polls the public FPL API, compares each response with the last one, and prints every points change to the console. It can also send the important ones to your phone through Telegram.

## Setup

You need Python 3 (developed on 3.13) and the `requests` package:

```
pip3 install requests
cd Backend
```

Your team ID is the number in the address of your Points page on the FPL website: `fantasy.premierleague.com/entry/<team ID>/event/...`

### Telegram notifications (optional)

1. In Telegram, message **@BotFather**, send `/newbot` and follow the steps to get a token.
2. Run `python3 telegram_setup.py` and follow the prompts.

The token is saved in `Backend/.telegram.json`, which git ignores. Keep it private: anyone who has it can control your bot.

## Usage

Run these from the `Backend` folder.

```
python3 scanner.py --team <team ID> --once              # print the current state and exit
python3 scanner.py --team <team ID>                     # watch live
python3 scanner.py --team <team ID> --record --notify   # watch live, save the data, send alerts
python3 scanner.py --team <team ID> --demo              # replay a finished gameweek
```

You can start the scanner at any time and leave it running. It works out where the gameweek is and does only what is needed:

| Mode | When | What it does |
| --- | --- | --- |
| Outside a gameweek | The last gameweek is final and the next deadline hasn't passed | Sleeps until an hour before the deadline, then until the deadline |
| Updating | The deadline has passed but the first match hasn't started | Tries every minute until FPL has finished updating, loads your team, then sleeps until kickoff |
| During a gameweek | From the first kickoff until FPL marks the gameweek final | Checks every 30 seconds during matches and every 5 minutes while bonus or final points are being confirmed, and sleeps between matches |

While asleep it checks the schedule once an hour, in case a deadline or kickoff moves.

It has to be running to send alerts. On a Mac, keep it plugged in with the lid open, and put `caffeinate -i` in front of the command to stop it going to sleep. Nothing is saved between runs, so if you restart it during a gameweek, you get alerts from then on but not for what it missed.

| Option | What it does |
| --- | --- |
| `--notify` | Send alerts through Telegram |
| `--photos` | Include player headshots in alerts |
| `--record` | Save every API response to `recordings/` |
| `--interval` | Seconds between checks during matches (default 30) |
| `--idle-interval` | Seconds between checks while bonus or final points are being confirmed (default 300) |
| `--demo` | Replay a finished gameweek instead of using live data |
| `--event` | Demo: which gameweek to replay (default: the latest finished one) |
| `--speed` | Demo: simulated seconds per real second (default 300, 0 for no waiting) |
| `--seed` | Demo: the same seed gives the same timeline |

The demo uses the real final stats, but the times of events are made up. When testing Telegram, use `--speed 60`, because Telegram limits how quickly a bot can send messages.

## Alerts

Console lines marked 🔔 are the ones sent to your phone. Alerts cover:

- players starting, or coming on as a substitute
- goals, assists and other points changes
- 60 minutes played, and clean sheets
- players coming off, with what it means: a missed clean sheet, or points locked in
- goals conceded, including when the clean sheet is lost
- saves and defensive actions, once they earn points
- bonus points at full time, when they change, and when FPL confirms them (silent unless your points change)
- players brought in from your bench by an autosub

Each event gets its own alert, even if several happen between two checks. For example, two quick goals are sent as "goal" and "2nd goal".

Alerts can only be as quick as FPL's own data. In the one goal measured so far, FPL showed it about 3 minutes after it was scored. FPL can take another minute or two to update the score, so alerts count the players' goals if those are ahead.

It also sends status messages: an hour before the deadline, when the deadline passes, when FPL has updated and your team is loaded, when the first match starts, and when the gameweek is final.

FPL doesn't say when a player comes off, so the scanner works it out from their minutes stopping. That takes about 2 minutes of play, so it can miss someone who comes off in the last couple of minutes.

Players on your FPL bench don't trigger alerts. Progress towards saves and defensive actions appears only in the console.

## Files

| File | Purpose |
| --- | --- |
| `Backend/scanner.py` | Main program |
| `Backend/schedule.py` | Works out the current mode and when to wake up |
| `Backend/substitutions.py` | Works out when players come off |
| `Backend/demo.py` | Simulates a finished gameweek for `--demo` |
| `Backend/notify.py` | Sends Telegram messages |
| `Backend/telegram_setup.py` | One-time Telegram setup |

## Tests

```
pip3 install pytest
python3 -m pytest        # from the folder this README is in
python3 -m pytest -v     # also list every scenario
```

They take under a second and need no internet or Telegram. Each one covers a single scenario, and its note explains the edge case, so they also describe how the scanner behaves.

| File | Covers |
| --- | --- |
| `tests/test_points.py` | One event at a time: which alert, for how many points |
| `tests/test_coming_off.py` | Players coming off, red cards, and what can't be detected |
| `tests/test_score.py` | The score in alerts when FPL is slow to update it |
| `tests/test_several_events.py` | Several events between two checks |
| `tests/test_timing.py` | The three modes, sleeping, starting at any time, outages |
| `tests/test_telegram.py` | Order, retries, and keeping the bot token private |
| `tests/test_real_matches.py` | Clips of real FPL data from gameweek 17 |

To add one, copy the closest test: `match(...)` describes what FPL says at one moment, and `alerts(before, after)` returns what the scanner sends.

## Planned

1. **Saved progress:** pick up where it left off after a restart, without missing any alerts.
2. **VM hosting:** run on a cloud server, so it doesn't need a laptop left on.
3. **Faster alerts from other sources:** use live data from outside FPL to send alerts sooner, with FPL still confirming the points.
4. **A full app:** develop it from a script with Telegram alerts into a complete app.
