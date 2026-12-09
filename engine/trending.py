"""Which wrestling stories are the most talked about right now, for the afternoon Reel.

Our news feeds give the stories with their facts. To rank them by heat, each one is scored by how many other
outlets ran it in the last hours (Google News) and how much it is being upvoted and discussed by fans on Reddit.
All free, no keys. If those sources can't be reached, the newest stories come first.

python -m engine.trending   # print today's stories, hottest first
"""

import calendar
import time
from xml.etree import ElementTree

import feedparser
import requests
import yaml

from engine import feeds

HEADERS = {"User-Agent": "Mozilla/5.0 (HeadOfTheTableTalk Reels engine)"}
MAX_AGE_HOURS = 18
GOOGLE_NEWS = "https://news.google.com/rss/search"
GOOGLE_QUERIES = ["WWE when:12h", "AEW wrestling when:12h"]
REDDIT = "https://www.reddit.com/r/SquaredCircle/hot.json"


def _words(title):
    return feeds._words(title)


def related(a, b):
    """Two headlines about the same thing: they share at least two meaningful words, a third of the shorter one."""
    wa, wb = _words(a), _words(b)
    shared = wa & wb
    return len(shared) >= 2 and len(shared) / max(1, min(len(wa), len(wb))) >= 0.34


def google_headlines():
    """(headline, outlet) pairs from Google News for the last 12 hours."""
    found = []
    for query in GOOGLE_QUERIES:
        try:
            for pause in (3, 30):  # Google News answers 429 to quick repeat requests: pause, then once more
                time.sleep(pause)
                page = requests.get(GOOGLE_NEWS, params={"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"},
                                    headers=HEADERS, timeout=30)
                if page.status_code != 429:
                    break
            page.raise_for_status()
            root = ElementTree.fromstring(page.content)
        except (requests.RequestException, ElementTree.ParseError) as error:
            print(f"Google News didn't answer for {query!r}: {error}")
            continue
        for item in root.iter("item"):
            title = item.findtext("title") or ""
            outlet = item.findtext("source") or ""
            if outlet and title.endswith(f" - {outlet}"):
                title = title[: -len(outlet) - 3]
            found.append((title, outlet or title))
    print(f"Google News: {len(found)} headlines")
    return found


def reddit_posts():
    """(title, heat) for the fans' hottest posts right now; heat = upvotes plus comments."""
    try:
        page = requests.get(REDDIT, params={"limit": 60}, headers=HEADERS, timeout=30)
        page.raise_for_status()
        posts = [child["data"] for child in page.json()["data"]["children"]]
    except (requests.RequestException, ValueError, KeyError) as error:
        print(f"Reddit didn't answer: {error}")
        return []
    found = [(p.get("title", ""), int(p.get("score", 0)) + 2 * int(p.get("num_comments", 0)))
             for p in posts if not p.get("stickied")]
    print(f"Reddit: {len(found)} hot posts")
    return found


def recent_stories(feed_urls):
    """Every story from our feeds in the last hours, with its facts (already-posted ones included)."""
    cutoff = time.time() - MAX_AGE_HOURS * 3600
    stories = []
    for url in feed_urls:
        try:
            page = requests.get(url, headers=HEADERS, timeout=30)
            page.raise_for_status()
        except requests.RequestException as error:
            print(f"Could not read feed {url}: {error}")
            continue
        parsed = feedparser.parse(page.content)
        for entry in parsed.entries:
            published = entry.get("published_parsed") or entry.get("updated_parsed")
            stamp = calendar.timegm(published) if published else time.time()
            title = feeds._clean(entry.get("title"))
            if not entry.get("link") or stamp < cutoff:
                continue
            if any(feeds.same_story(title, s["title"]) for s in stories):
                continue
            stories.append({"title": title, "summary": feeds._clean(entry.get("summary"))[:600],
                            "link": entry["link"], "source": feeds._clean(parsed.feed.get("title", url)),
                            "published": stamp, "image": feeds._feed_image(entry)})
    return stories


def rank(stories, headlines, posts, now=None):
    """Score each story: outlets that ran it, fans' heat on Reddit, and a little for being new. Hottest first."""
    now = now or time.time()
    for story in stories:
        outlets = {outlet for title, outlet in headlines if related(story["title"], title)}
        fans = sum(heat for title, heat in posts if related(story["title"], title))
        hours = max(0.0, (now - story["published"]) / 3600)
        story["heat"] = round(3 * len(outlets) + min(fans, 6000) / 300 + max(0.0, 6 - hours) / 2, 1)
    return sorted(stories, key=lambda s: s["heat"], reverse=True)


def hot_stories(config, skip=(), limit=8):
    """Today's stories, hottest first, leaving out anything close to `skip` (titles or links of today's Reels)."""
    stories = [s for s in recent_stories(config["feeds"])
               if not any(used and (used == s["link"] or related(used, s["title"])) for used in skip)]
    ranked = rank(stories, google_headlines(), reddit_posts())
    for story in ranked[:limit]:
        print(f"  heat {story['heat']:>5}  {story['title']}")
    return ranked[:limit]


if __name__ == "__main__":
    from pathlib import Path
    hot_stories(yaml.safe_load((Path(__file__).resolve().parent.parent / "config.yaml").read_text()))
