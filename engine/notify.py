"""Send the finished Reel to Telegram for review before posting."""

import os
import time
from pathlib import Path

import requests


def send_for_review(video_path, caption, label):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("Telegram secrets not set, skipping review message.")
        return
    base = f"https://api.telegram.org/bot{token}"
    with open(video_path, "rb") as video:
        response = requests.post(
            f"{base}/sendVideo",
            data={"chat_id": chat_id, "caption": f"New Reel to review: {label}"[:1024],
                  "supports_streaming": "true"},
            files={"video": video},
            timeout=300,
        )
    response.raise_for_status()
    requests.post(f"{base}/sendMessage", data={"chat_id": chat_id, "text": caption[:4096]},
                  timeout=60).raise_for_status()


def send_text(text):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("Telegram secrets not set, skipping message.")
        return
    # A message is only a report: when Telegram drops the connection it must not fail the run that did the work.
    _deliver(token, "sendMessage", {"chat_id": chat_id, "text": text[:4096], "disable_web_page_preview": "true"})


def _deliver(token, method, data, photo=None):
    """Send one message, trying three times. True when Telegram took it."""
    for wait in (5, 20, None):
        try:
            requests.post(f"https://api.telegram.org/bot{token}/{method}", timeout=120 if photo else 60, data=data,
                          files={"photo": photo} if photo else None).raise_for_status()
            return True
        except requests.RequestException as error:  # only its type: the message holds the address with the bot token
            print(f"Telegram message not sent ({type(error).__name__}).")
            if wait:
                time.sleep(wait)
    return False


def send_posts(posts, schedule=None):
    """Send each finished post: the image, then its caption on its own so it copies cleanly.
    With a schedule, the posts publish themselves and this is only so the owner sees them, so Telegram being down
    doesn't stop them. Without one, these messages are how the posts get out, and a failure fails the run."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("Telegram secrets not set, skipping review messages.")
        return
    if schedule:
        intro = (f"Today's {len(posts)} posts. They go live on Facebook and Instagram by themselves at "
                 f"{', '.join(schedule[:len(posts)])} (Israel time). Nothing to do, this is so you see them first.")
    else:
        intro = (f"Today's {len(posts)} posts are ready. For each one: save the image and copy the text under it. "
                 "The same text works on Facebook and Instagram.")

    def text(words):
        return _deliver(token, "sendMessage",
                        {"chat_id": chat_id, "text": words[:4096], "disable_web_page_preview": "true"})

    def photo(number, post):
        return _deliver(token, "sendPhoto", {"chat_id": chat_id, "caption": f"Post {number} of {len(posts)}"},
                        ("post.jpg", Path(post["image"]).read_bytes()))

    # Stops at the first one Telegram won't take, so a long outage doesn't hold the posts up.
    if text(intro) and all(photo(i, post) and text(post["caption"]) for i, post in enumerate(posts, 1)):
        return
    if not schedule:
        raise SystemExit("Telegram did not take today's posts.")
    print("Telegram did not take all of today's posts. They still go live on schedule.")
