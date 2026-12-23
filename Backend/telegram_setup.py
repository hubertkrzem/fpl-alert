"""Connects the scanner to your Telegram bot. Run once: python3 telegram_setup.py"""
import getpass
import json
import os

import requests

from notify import TELEGRAM_FILE, TELEGRAM_URL, TelegramNotifier


def call(token, method):
    """The API's reply, or exit without showing the token, which is part of the URL."""
    try:
        reply = requests.get(TELEGRAM_URL.format(token=token, method=method), timeout=20).json()
    except requests.RequestException:
        raise SystemExit("Could not reach Telegram. Check your connection and try again.")
    if not reply["ok"]:
        raise SystemExit(f"Telegram refused the request: {reply['description']}. Check the token and try again.")
    return reply["result"]


def private_chats(updates):
    """{chat id: name} for everyone who has messaged the bot directly."""
    chats = [u["message"]["chat"] for u in updates if "message" in u]
    return {c["id"]: c.get("first_name", "unknown") for c in chats if c["type"] == "private"}


def main():
    token = getpass.getpass("Paste the token from BotFather (it stays hidden), then press Enter: ").strip()
    username = call(token, "getMe")["username"]
    input(f"Now open https://t.me/{username} on your phone, tap Start, send 'hi', then press Enter here: ")

    chats = private_chats(call(token, "getUpdates"))
    if not chats:
        raise SystemExit("No message found. Send your bot a message in Telegram, then run this again.")
    # Anyone can message a bot, so make sure the alerts go to the right person
    for chat_id, name in chats.items():
        if input(f"Send alerts to {name}? [y/n] ").strip().lower() == "y":
            break
    else:
        raise SystemExit("Nothing saved.")

    descriptor = os.open(TELEGRAM_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w") as file:
        json.dump({"token": token, "chat_id": chat_id}, file)

    notifier = TelegramNotifier(token, chat_id, team_id=None)
    notifier.add("✅ FPL scanner connected", "Alerts will appear here")
    notifier.send_waiting()
    print("Saved. You should have a test message in Telegram.")


if __name__ == "__main__":
    main()
