"""Act on the Post / Skip buttons under the daily Reel in Telegram, and post an approved Reel through Make.

python -m engine.reelpost --queue reel-queue   # read new button taps; post or skip; update status.json

The Reel waits on the reel-queue branch (out/<date>-reel/), which is public, so Make can fetch the video.
"""

import argparse
import datetime as dt
import json
import os
from pathlib import Path

import requests

from engine import make, notify


def _telegram(method, **data):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    response = requests.post(f"https://api.telegram.org/bot{token}/{method}", timeout=60, data=data)
    response.raise_for_status()
    return response.json().get("result")


def taps():
    """New button taps on our Reel messages, as (callback id, action, date, message). Confirms them with Telegram."""
    hook = _telegram("getWebhookInfo") or {}
    if hook.get("url"):
        print("This bot has a webhook set, so button taps go there instead of to getUpdates.")
    updates = _telegram("getUpdates", timeout=0, allowed_updates=json.dumps(["callback_query", "message"]))
    print(f"Telegram updates waiting: {len(updates or [])}, pending on the bot: {hook.get('pending_update_count')}")
    found = []
    for update in updates or []:
        query = update.get("callback_query")
        if not query:
            continue
        # Our buttons only exist on our bot's own messages, so a tap on one is always ours. (Comparing chat ids
        # dropped the first real tap: the secret's format can differ from the id Telegram reports.)
        print(f"  button tap: {query.get('data')!r}")
        if not query.get("message", {}).get("from", {}).get("is_bot", True):
            continue
        parts = (query.get("data") or "").split(":")
        if len(parts) == 3 and parts[0] == "reel":
            found.append((query["id"], parts[1], parts[2], query.get("message", {})))
    if updates:
        _telegram("getUpdates", offset=updates[-1]["update_id"] + 1, timeout=0)
    return found


def video_url(date):
    repo = os.environ.get("GITHUB_REPOSITORY", "MoshikTwig/hott-reels-engine")
    return f"https://raw.githubusercontent.com/{repo}/reel-queue/{date}-reel/reel.mp4"


def post_reel(status):
    """Hand the Reel to Make. Returns an error message, or None when Make took it."""
    if not make.enabled():
        return "Make isn't connected (no MAKE_API_TOKEN)."
    url = make.webhook_url()
    if not url:
        return "No Make webhook found."
    response = requests.post(url, timeout=120, json={
        "type": "reel", "video_url": video_url(status["date"]), "caption": status["caption"],
        "headline": status.get("title", ""), "test": False,
    })
    return None if response.ok else f"Make answered {response.status_code}: {response.text[:200]}"


def _make_result():
    """Wait for Make's run of the Reel and say on Telegram whether Facebook and Instagram took it."""
    import time
    time.sleep(150)  # Facebook and Instagram take a minute or two to fetch and process a video
    try:
        state, error, _ = make.last_run_status()
    except Exception as failure:  # noqa: BLE001  a report problem must never undo the post
        print(f"Could not read Make's run: {failure}")
        return "unknown"
    if state == 1:
        notify.send_text("Make posted the Reel. It should now be on the Facebook Page and on Instagram.")
        return "ok"
    notify.send_text(f"Make could not post the Reel (status {state}). {str(error)[:500]}")
    return f"failed: {str(error)[:300]}"


def handle(queue):
    changed = False
    for callback_id, action, date, message in taps():
        status_file = queue / f"{date}-reel" / "status.json"
        status = json.loads(status_file.read_text()) if status_file.exists() else None
        if not status:
            _telegram("answerCallbackQuery", callback_query_id=callback_id, text="That Reel is no longer available.")
            continue
        if status["state"] != "waiting":
            _telegram("answerCallbackQuery", callback_query_id=callback_id, text=f"Already {status['state']}.")
            continue
        if message.get("message_id"):
            _telegram("editMessageReplyMarkup", chat_id=message["chat"]["id"], message_id=message["message_id"],
                      reply_markup=json.dumps({"inline_keyboard": []}))
        if action == "skip":
            status["state"] = "skipped"
            _telegram("answerCallbackQuery", callback_query_id=callback_id, text="Skipped. Nothing was posted.")
            notify.send_text(f"Skipped today's Reel ({status.get('title', '')}). Nothing was posted.")
        elif action == "post":
            _telegram("answerCallbackQuery", callback_query_id=callback_id, text="Posting it now.")
            error = post_reel(status)
            if error:
                status["state"] = "approved"
                status["error"] = error
                notify.send_text(f"Got your OK for the Reel, but it wasn't posted: {error}")
            else:
                status["state"] = "sent to Make"
                notify.send_text(f"The Reel ({status.get('title', '')}) was sent to Make for Facebook and Instagram.")
                status["make_result"] = _make_result()
        status["decided"] = dt.datetime.now(dt.UTC).isoformat(timespec="minutes")
        status_file.write_text(json.dumps(status, indent=2))
        changed = True
        print(f"{date}: {status['state']}")
    return changed


def post_now(queue, date):
    """Post a waiting Reel without a button tap, when the owner approved it another way."""
    status_file = queue / f"{date}-reel" / "status.json"
    status = json.loads(status_file.read_text())
    if status["state"] not in ("waiting", "approved"):
        print(f"{date} is already {status['state']}.")
        return False
    error = post_reel(status)
    status["state"] = "approved" if error else "sent to Make"
    status["error"] = error
    status["decided"] = dt.datetime.now(dt.UTC).isoformat(timespec="minutes")
    notify.send_text(f"Got your OK for the Reel, but it wasn't posted: {error}" if error else
                     f"The Reel ({status.get('title', '')}) was sent to Make for Facebook and Instagram.")
    if not error:
        status["make_result"] = _make_result()
    status_file.write_text(json.dumps(status, indent=2))
    print(f"{date}: {status['state']} {status.get('make_result', '')}")
    return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--queue", type=Path, default=Path("reel-queue"))
    parser.add_argument("--post", help="Post the waiting Reel of this date (YYYY-MM-DD) without a button tap")
    args = parser.parse_args()
    changed = post_now(args.queue, args.post) if args.post else handle(args.queue)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as out:
            out.write(f"changed={'true' if changed else 'false'}\n")


if __name__ == "__main__":
    main()
