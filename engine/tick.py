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
    return "check" if reel.get("state") == "waiting" else "nothing"


def _todays_reel(now):
    repo = os.environ.get("GITHUB_REPOSITORY", "MoshikTwig/hott-reels-engine")
    url = f"https://raw.githubusercontent.com/{repo}/reel-queue/{now:%Y-%m-%d}-reel/status.json"
    response = requests.get(url, params={"t": int(now.timestamp())}, timeout=30)
    return response.json() if response.ok else None


def main():
    now = dt.datetime.now(dt.UTC)
    posts = _todays_posts(now)
    action = decide(now, posts)
    reel = decide_reel(now, posts, _todays_reel(now))
    print(action, reel)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as out:
            out.write(f"action={action}\nreel={reel}\n")


if __name__ == "__main__":
    main()
