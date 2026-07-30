"""Telegram notifications for the bot.

Reads the bot token + chat id from telegram-config.json (or env
TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID). If neither is configured it no-ops
silently, so it can be wired everywhere without ever breaking the pipeline.

Usage:
    from notify import send
    send("⚠️ Austin tracking low")

    python notify.py "test message"        # send a one-off
    python notify.py --setup <BOT_TOKEN>   # auto-detect chat id + save config + test
"""
from __future__ import annotations

import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path

CONFIG = Path(r"C:\Reports\PurpleSalmon\telegram-config.json")


def _creds() -> tuple[str | None, str | None]:
    tok = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat = os.environ.get("TELEGRAM_CHAT_ID")
    if tok and chat:
        return tok, chat
    try:
        c = json.loads(CONFIG.read_text(encoding="utf-8"))
        return c.get("token"), c.get("chat_id")
    except Exception:
        return None, None


def send(text: str) -> bool:
    """Send a Telegram message. Returns False (silently) if unconfigured."""
    tok, chat = _creds()
    if not tok or not chat:
        return False
    try:
        data = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
        req = urllib.request.Request(f"https://api.telegram.org/bot{tok}/sendMessage", data=data)
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status == 200
    except Exception:
        return False


def setup(token: str) -> int:
    """Auto-detect the chat id from the bot's recent messages, save config, test.
    Run AFTER you've messaged your bot at least once."""
    try:
        with urllib.request.urlopen(
                f"https://api.telegram.org/bot{token}/getUpdates", timeout=10) as r:
            data = json.loads(r.read())
    except Exception as e:
        print(f"[error] couldn't reach Telegram: {e}")
        return 1
    updates = data.get("result") or []
    chat_id = None
    for u in reversed(updates):
        msg = u.get("message") or u.get("channel_post") or {}
        chat = msg.get("chat") or {}
        if chat.get("id") is not None:
            chat_id = str(chat["id"])
            break
    if not chat_id:
        print("[error] No messages found. Open your bot in Telegram and send it any message "
              "(e.g. 'hi'), then re-run --setup.")
        return 2
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps({"token": token, "chat_id": chat_id}, indent=2), encoding="utf-8")
    print(f"[ok] Saved config (chat_id={chat_id}).")
    print("sent test" if send("✅ Purple Salmon Bot connected — you'll get alerts here.")
          else "[warn] config saved but test send failed")
    return 0


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--setup":
        raise SystemExit(setup(sys.argv[2]))
    msg = " ".join(sys.argv[1:]) or "Purple Salmon test ping ✅"
    print("sent" if send(msg) else "NOT configured — run: python notify.py --setup <BOT_TOKEN>")
