"""Act on the Post / Skip buttons under the daily Reel in Telegram, and post an approved Reel, straight to
Meta or through Make (see engine/publish.py).

python -m engine.reelpost --queue reel-queue   # read new button taps; post or skip; update status.json
python -m engine.reelpost --queue reel-queue --wait 300   # listen for the tap for 5 hours and act at once

The Reel waits on the reel-queue branch (out/<date>-reel/), which is public, so Make can fetch the video.
"""

import argparse
import datetime as dt
import json
import os
from pathlib import Path

import requests

from engine import make, meta, notify


def _telegram(method, **data):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    response = requests.post(f"https://api.telegram.org/bot{token}/{method}", timeout=60, data=data)
    response.raise_for_status()
    return response.json().get("result")


def _poll(wait):
    """getUpdates, holding the connection open up to `wait` seconds until something arrives."""
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    response = requests.post(f"https://api.telegram.org/bot{token}/getUpdates", timeout=wait + 30, data={
        "timeout": wait, "allowed_updates": json.dumps(["callback_query", "message"])})
    response.raise_for_status()
    return response.json().get("result")


def _quiet(method, **data):
    """A Telegram call whose failure must never stop the post: answering an old tap ("query is too old") or
    removing buttons that are already gone."""
    try:
        return _telegram(method, **data)
    except requests.RequestException as error:
        print(f"Telegram {method} didn't work ({error}); carrying on.")
        return None


def taps(wait=0):
    """New button taps on our Reel messages, as (callback id, action, date, message). Confirms them with Telegram."""
    if not wait:
        hook = _telegram("getWebhookInfo") or {}
        if hook.get("url"):
            print("This bot has a webhook set, so button taps go there instead of to getUpdates.")
    updates = _poll(wait)
    if updates or not wait:
        print(f"Telegram updates waiting: {len(updates or [])}")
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


MAX_TRIES = 3


def _post_approved(status_file, status):
    """Post an approved Reel and save the result before anything else can go wrong."""
    def save():
        status_file.write_text(json.dumps(status, indent=2))

    title = status.get("title", "")
    if meta.direct():
        status["state"] = "approved"
        status["tries"] = status.get("tries", 0) + 1
        save()
        done = meta.deliver(status, status["caption"], video=status_file.parent / "reel.mp4",
                            video_url=video_url(status["date"]))
        if done:
            status["state"] = "posted"
        save()
        lines = [f"Reel: {title}", *meta.report(status)]
        if not done:
            lines.append("What is missing will be tried again at the next check." if status["tries"] < MAX_TRIES
                         else "Given up after 3 tries.")
        notify.send_text("\n".join(lines))
        return
    error = post_reel(status)
    status["state"] = "approved" if error else "sent to Make"
    status["error"] = error
    save()
    if error:
        notify.send_text(f"Got your OK for the Reel, but it wasn't posted: {error}")
    else:
        notify.send_text(f"The Reel ({title}) was sent to Make for Facebook and Instagram.")
        status["make_result"] = _make_result()
        save()


def retry_approved(queue):
    """Try again to post Reels that were approved but didn't reach every place."""
    changed = False
    for status_file in sorted(queue.glob("*-reel/status.json")):
        status = json.loads(status_file.read_text())
        if meta.direct() and status.get("state") == "approved" and 0 < status.get("tries", 0) < MAX_TRIES:
            _post_approved(status_file, status)
            changed = True
    return changed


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


def handle(queue, wait=0):
    changed = False
    for callback_id, action, date, message in taps(wait):
        status_file = queue / f"{date}-reel" / "status.json"
        status = json.loads(status_file.read_text()) if status_file.exists() else None
        if not status:
            _quiet("answerCallbackQuery", callback_query_id=callback_id, text="That Reel is no longer available.")
            continue
        if status["state"] != "waiting":
            _quiet("answerCallbackQuery", callback_query_id=callback_id, text=f"Already {status['state']}.")
            continue
        if message.get("message_id"):
            _quiet("editMessageReplyMarkup", chat_id=message["chat"]["id"], message_id=message["message_id"],
                      reply_markup=json.dumps({"inline_keyboard": []}))
        if action == "skip":
            status["state"] = "skipped"
            _quiet("answerCallbackQuery", callback_query_id=callback_id, text="Skipped. Nothing was posted.")
            notify.send_text(f"Skipped today's Reel ({status.get('title', '')}). Nothing was posted.")
        elif action == "post":
            _quiet("answerCallbackQuery", callback_query_id=callback_id, text="Posting it now.")
            _post_approved(status_file, status)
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
    _post_approved(status_file, status)
    status["decided"] = dt.datetime.now(dt.UTC).isoformat(timespec="minutes")
    status_file.write_text(json.dumps(status, indent=2))
    print(f"{date}: {status['state']} {status.get('make_result', '')}")
    return True


def wait_for_tap(queue, minutes):
    """Stay up to `minutes` and act on the tap the moment it comes, until no Reel is waiting any more."""
    import time
    end = time.time() + minutes * 60
    changed = False
    while time.time() < end:
        waiting = [f for f in queue.glob("*-reel/status.json") if json.loads(f.read_text()).get("state") == "waiting"]
        if not waiting:
            print("No Reel is waiting for a tap.")
            break
        try:
            changed = handle(queue, wait=50) or changed
        except requests.RequestException as error:  # a network hiccup must not end the wait
            print(f"Telegram didn't answer: {error}")
            time.sleep(30)
    return changed


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--queue", type=Path, default=Path("reel-queue"))
    parser.add_argument("--post", help="Post the waiting Reel of this date (YYYY-MM-DD) without a button tap")
    parser.add_argument("--wait", type=int, default=0, help="Keep listening for the tap this many minutes")
    args = parser.parse_args()
    if args.post:
        changed = post_now(args.queue, args.post)
    elif args.wait:
        changed = wait_for_tap(args.queue, args.wait)
    else:
        changed = retry_approved(args.queue)
        changed = handle(args.queue) or changed
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as out:
            out.write(f"changed={'true' if changed else 'false'}\n")


if __name__ == "__main__":
    main()
