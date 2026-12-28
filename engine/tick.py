"""Work out what is due right now: today's news batch, the next post, or nothing.

Run often (Make's clock wakes it in each posting hour, GitHub's hourly timer is the backup). It is safe to run
any number of times: the batch is made once a day and each slot gets one post.

python -m engine.tick   # prints news, publish or nothing (and writes it to $GITHUB_OUTPUT)
"""

import datetime as dt
import os
from zoneinfo import ZoneInfo

import requests

SLOTS = [7, 11, 15, 19]  # Israel time; matches publish.slots in config.yaml
ZONE = ZoneInfo("Asia/Jerusalem")


def decide(now, posts):
    """posts: today's queued posts, or None when today's batch hasn't been made yet."""
    due = sum(1 for hour in SLOTS if now.astimezone(ZONE).hour >= hour)
    if posts is None:
        return "news" if due else "nothing"
    published = sum(1 for post in posts if post.get("published"))
    return "publish" if published < min(due, len(posts)) else "nothing"


def _todays_posts(now):
    repo = os.environ.get("GITHUB_REPOSITORY", "MoshikTwig/hott-reels-engine")
    url = f"https://raw.githubusercontent.com/{repo}/queue/{now:%Y-%m-%d}-news/posts.json"
    response = requests.get(url, params={"t": int(now.timestamp())}, timeout=30)  # skip the raw cache
    return response.json() if response.ok else None


def decide_reel(now, posts, reel):
    """reel: today's Reel status.json, or None when no Reel was made today.

    The news run starts the Reel itself; this is only the backup. "make" once in the late morning if the news
    went out but no Reel came, "check" while a Reel is still waiting for its tap.
    """
    if reel is None:
        return "make" if posts is not None and 9 <= now.astimezone(ZONE).hour < 13 else "nothing"
    return "check" if _open(reel) else "nothing"


def _open(reel):
    """Still waiting for its tap, or approved but not yet posted everywhere (engine/reelpost.py tries 3 times)."""
    return reel.get("state") == "waiting" or (reel.get("state") == "approved" and 0 < reel.get("tries", 0) < 3)


AFTERNOON = (15, 20)  # Israel hours in which the afternoon Reel may be started; it goes out at 16:00


def decide_afternoon(now, reel):
    """reel: today's afternoon Reel status.json, or None when it wasn't made yet.

    Make's clock wakes Tick at 15:00 and 16:00 Israel time (and GitHub's timer now and then). The first wake from
    15:00 on starts the afternoon Reel, which waits until 15:50 to look for the hottest story and arrives at 16:00.
    A later wake is the backup when that run didn't happen. Starting it twice is harmless: the second run stops
    when it sees the Reel is already there.
    """
    if reel is None:
        return "make" if AFTERNOON[0] <= now.astimezone(ZONE).hour < AFTERNOON[1] else "nothing"
    return "check" if _open(reel) else "nothing"


def _todays_reel(now, suffix=""):
    repo = os.environ.get("GITHUB_REPOSITORY", "MoshikTwig/hott-reels-engine")
    url = f"https://raw.githubusercontent.com/{repo}/reel-queue/{now:%Y-%m-%d}{suffix}-reel/status.json"
    response = requests.get(url, params={"t": int(now.timestamp())}, timeout=30)
    return response.json() if response.ok else None


def main():
    now = dt.datetime.now(dt.UTC)
    posts = _todays_posts(now)
    action = decide(now, posts)
    reel = decide_reel(now, posts, _todays_reel(now))
    afternoon = decide_afternoon(now, _todays_reel(now, "p"))
    print(action, reel, afternoon)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as out:
            out.write(f"action={action}\nreel={reel}\nafternoon={afternoon}\n")


if __name__ == "__main__":
    main()
