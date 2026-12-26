# FPL Notifs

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

The scanner has to keep running to send alerts. On a Mac, put `caffeinate -i` in front of the command to stop it going to sleep.

| Option | What it does |
| --- | --- |
| `--notify` | Send alerts through Telegram |
| `--photos` | Include player headshots in alerts |
| `--record` | Save every API response to `recordings/` |
| `--interval` | Seconds between polls during matches |
| `--idle-interval` | Seconds between polls the rest of the time |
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
- goals conceded, including when the clean sheet is lost
- saves and defensive actions, once they earn points
- bonus points at full time, and again if they change

Players on your FPL bench don't trigger alerts. Progress towards saves and defensive actions appears only in the console.

## Files

| File | Purpose |
| --- | --- |
| `Backend/scanner.py` | Main program |
| `Backend/demo.py` | Simulates a finished gameweek for `--demo` |
| `Backend/notify.py` | Sends Telegram messages |
| `Backend/telegram_setup.py` | One-time Telegram setup |

## Planned

- iOS app, built with SwiftUI
- Android and web versions
