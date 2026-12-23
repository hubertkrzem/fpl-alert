"""Sends notifications to a phone through a Telegram bot."""
import html
import json
import time
from pathlib import Path

import requests

TELEGRAM_URL = "https://api.telegram.org/bot{token}/{method}"
TELEGRAM_FILE = Path(__file__).parent / ".telegram.json"   # written by telegram_setup.py
TELEGRAM_GAP = 1   # seconds between messages; Telegram allows about one per second in a chat
# The folder the FPL site itself uses; its name has not followed the season so far
HEADSHOT_URL = "https://resources.premierleague.com/premierleague25/photos/players/110x140/{code}.png"


def load_telegram():
    """{"token", "chat_id"}, or None before telegram_setup.py has been run."""
    return json.loads(TELEGRAM_FILE.read_text()) if TELEGRAM_FILE.exists() else None


def retry_after(response):
    try:
        return response.json()["parameters"]["retry_after"]
    except (ValueError, KeyError):
        return 30


class TelegramNotifier:
    def __init__(self, token, chat_id, team_id, photos=False):
        self.token = token
        self.chat_id = chat_id
        self.team_id = team_id
        self.photos = photos  # whether to attach player headshots
        self.waiting = []     # unsent messages, oldest first
        self.headshots = {}   # player code -> image URL, or None if there is no photo
        self.last_sent = 0
        self.paused_until = 0   # set when Telegram asks us to slow down

    def headshot(self, player):
        code = player["code"]
        if player.get("has_temporary_code"):
            return None
        if code not in self.headshots:
            url = HEADSHOT_URL.format(code=code)
            try:
                found = requests.head(url, timeout=5).ok
            except requests.RequestException:
                return None   # send without a photo now, and check again next time
            self.headshots[code] = url if found else None
        return self.headshots[code]

    def add(self, title, body, silent=False, click=None, player=None):
        self.waiting.append({
            "title": title, "body": body, "silent": silent, "click": click,
            "image": self.headshot(player) if player and self.photos else None,
        })

    def send_waiting(self):
        """Send in order. Anything that fails for a temporary reason waits for the next call."""
        while self.waiting and time.monotonic() >= self.paused_until:
            try:
                response = self.post(self.waiting[0])
                if response.status_code == 429:
                    seconds = retry_after(response)
                    self.paused_until = time.monotonic() + seconds
                    print(f"Telegram asked us to wait {seconds}s ({len(self.waiting)} waiting)", flush=True)
                    return
                if response.status_code >= 500:
                    response.raise_for_status()
            except requests.RequestException as error:
                reason = str(error).replace(self.token, "<token>")   # the token is part of every URL
                print(f"Notification not sent, will retry ({len(self.waiting)} waiting): {reason}", flush=True)
                return
            if not response.ok:
                print(f"Notification rejected: {response.status_code} {response.text.strip()}", flush=True)
            self.waiting.pop(0)

    def finish(self, attempts=6, gap=10):
        """Before exiting, send what is still waiting. Pauses Telegram asked for are not failures."""
        self.send_waiting()
        while self.waiting and attempts:
            pause = self.paused_until - time.monotonic()
            if pause <= 0:
                attempts -= 1
                pause = gap
            time.sleep(pause)
            self.send_waiting()
        if self.waiting:
            print(f"Gave up on {len(self.waiting)} unsent notifications", flush=True)

    def call(self, method, data):
        time.sleep(max(0, self.last_sent + TELEGRAM_GAP - time.monotonic()))
        try:
            return requests.post(TELEGRAM_URL.format(token=self.token, method=method), json=data, timeout=20)
        finally:
            self.last_sent = time.monotonic()

    def post(self, message):
        text = f"<b>{html.escape(message['title'])}</b>\n{html.escape(message['body'])}"
        data = {"chat_id": self.chat_id, "parse_mode": "HTML",
                "disable_notification": message["silent"]}
        if message["click"]:
            data["reply_markup"] = {"inline_keyboard": [[{"text": "View team", "url": message["click"]}]]}
        if message["image"]:
            response = self.call("sendPhoto", {**data, "photo": message["image"], "caption": text})
            if response.status_code != 400:
                return response
            # Telegram could not use the photo, so send the text alone
        return self.call("sendMessage", {**data, "text": text})
