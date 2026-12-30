"""Work out what is due right now: today's news batch, the next post, or nothing.

Run often (Make's clock wakes it in each posting hour, GitHub's hourly timer is the backup). It is safe to run
any number of times: the batch is made once a day and each slot gets one post.

python -m engine.tick   # prints news, publish or nothing (and writes it to $GITHUB_OUTPUT)

Gemini's free daily quota starts over at midnight Pacific time: 10:00 in Israel, or 9:00 for a few weeks a year. So
the batch is written just after 10:00, first in line for the new quota. Its news posts go out the same day, and its
debate post, which doesn't age overnight, goes out the next morning.
"""

import datetime as dt
import os
from zoneinfo import ZoneInfo

import requests

SLOTS = [11, 15, 19]  # Israel time, for the news posts; matches publish.slots in config.yaml
MORNING = 7  # Israel time, for the debate post written the day before
START = 8  # from this hour the news run may be started; it waits until just after 10:00 by itself
TOKEN_CHECK = 20  # an hour Make's clock wakes Tick, after the last post: leaves the night to fix the token
ZONE = ZoneInfo("Asia/Jerusalem")


def is_debate(post):
    return bool(post.get("kicker"))


def due_posts(now, today, yesterday):
    """What should be live by now and isn't: (whose batch, places in that batch, the first one goes first).

    today, yesterday: the queued posts of that day, or None when there is no such batch.
    """
    hour = now.astimezone(ZONE).hour
    if today is None:
        waiting = [i for i, post in enumerate(yesterday or []) if is_debate(post) and not post.get("published")]
        return "yesterday", waiting if MORNING <= hour < SLOTS[0] else []
    news = [i for i, post in enumerate(today) if not is_debate(post)]
    waiting = [i for i in news if not today[i].get("published")]
    slots = min(sum(1 for slot in SLOTS if hour >= slot), len(news))
    return "today", waiting[:max(0, slots - (len(news) - len(waiting)))]


def decide(now, today, yesterday=None):
    if due_posts(now, today, yesterday)[1]:
        return "publish"
    return "news" if today is None and now.astimezone(ZONE).hour >= START else "nothing"


def _queued_posts(day):
    now = dt.datetime.now(dt.UTC)
    repo = os.environ.get("GITHUB_REPOSITORY", "MoshikTwig/hott-reels-engine")
    url = f"https://raw.githubusercontent.com/{repo}/queue/{day:%Y-%m-%d}-news/posts.json"
    response = requests.get(url, params={"t": int(now.timestamp())}, timeout=30)  # skip the raw cache
    return response.json() if response.ok else None


def decide_reel(now, posts, reel):
    """reel: today's Reel status.json, or None when no Reel was made today.

    The news run starts the Reel itself; this is only the backup. "make" from noon if the news
    was written but no Reel came, "check" while a Reel is still waiting for its tap.
    """
    if reel is None:
        return "make" if posts is not None and 12 <= now.astimezone(ZONE).hour < 15 else "nothing"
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
    posts = _queued_posts(now)
    action = decide(now, posts, _queued_posts(now - dt.timedelta(days=1)))
    reel = decide_reel(now, posts, _todays_reel(now))
    afternoon = decide_afternoon(now, _todays_reel(now, "p"))
    token = now.astimezone(ZONE).hour == TOKEN_CHECK
    print(action, reel, afternoon, "token check" if token else "")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as out:
            out.write(f"action={action}\nreel={reel}\nafternoon={afternoon}\ntoken={str(token).lower()}\n")


if __name__ == "__main__":
    main()
