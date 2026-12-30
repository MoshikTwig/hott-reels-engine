"""Publish the next post of today's queue to the Facebook Page and Instagram.

Two ways, chosen by the repository variable PUBLISH_VIA:
- "make" (the default): hand the post to a Make.com scenario, which posts it with Make's own Meta connection.
  Make needs the image at a public URL: the queue branch of this (public) repo.
- "meta": post directly through the Graph API, with META_PAGE_TOKEN (a Page token from a Meta developer app).
  Each post gets its real link, and one that fails stays in the queue for the next posting time.

python -m engine.publish --queue out    # publish the next unpublished post from out/<today>-news/
python -m engine.publish --queue out --due   # the same, but only when a post is due (see engine/tick.py)
python -m engine.publish --check        # only test the connection, post nothing
python -m engine.publish --check-meta   # the same for Meta, also while Make still does the posting
python -m engine.publish --watch-meta   # the daily look at the Meta token: only speaks up when something is wrong
"""

import argparse
import datetime as dt
import json
import os
from pathlib import Path

import requests

from engine import make, meta, notify, tick


MAX_TRIES = 3  # posting times a failing post gets before it is given up


def _image_url(date_dir, image_name):
    repo = os.environ.get("GITHUB_REPOSITORY", "MoshikTwig/hott-reels-engine")
    return f"https://raw.githubusercontent.com/{repo}/queue/{date_dir}/{image_name}"


def _send_to_make(post, image_url, test=False):
    url = make.webhook_url()
    if not url:
        raise meta.MetaError("No Make webhook yet. Run Actions > Set up Make.")
    response = requests.post(url, timeout=120, json={
        "image_url": image_url, "caption": post["caption"], "headline": post["image_headline"], "test": test,
    })
    if not response.ok:
        raise meta.MetaError(f"Make answered {response.status_code}: {response.text[:300]}")


def check(through_meta=False):
    if not (through_meta or meta.direct()) and make.enabled():
        # A sample with every field, so Make learns the data structure while its webhook is listening.
        # Send it before the scenario is switched on, or it gets posted.
        repo = os.environ.get("GITHUB_REPOSITORY", "MoshikTwig/hott-reels-engine")
        sample = {"caption": "Test from the Head of the Table Talk engine", "image_headline": "TEST"}
        _send_to_make(sample, f"https://raw.githubusercontent.com/{repo}/main/assets/logo.png", test=True)
        print("Sent a sample post to the Make webhook.")
        notify.send_text("Sent a sample to Make. It should now show image_url, caption, headline and test.")
        return
    problems, seen = meta.health()
    print("\n".join([*problems, *seen]))
    notify.send_text("\n".join(["Meta connection needs attention." if problems else "Meta connection checked.",
                                *problems, *seen]))
    if problems:
        raise SystemExit(1)


def watch_meta():
    """Warn on Telegram when the Meta token stopped working or soon will. A failed run also gets GitHub's own email,
    so the warning arrives when Telegram is down too."""
    if not meta.direct():
        print("Make does the posting, so the Meta token isn't watched.")
        return
    problems, seen = meta.health()
    print("\n".join([*problems, *seen]))
    if problems:
        notify.send_text("\n".join(["Warning: posting to Facebook and Instagram is about to stop, or already did.",
                                    *problems, "Fix: make a new token in Meta and save it as META_PAGE_TOKEN on GitHub."]))
        raise SystemExit(1)


def publish_next(queue_dir):
    """Publish the next post. When that was a retry of a failed one, publish the post that is due now as well."""
    today = queue_dir / f"{dt.datetime.now(dt.UTC):%Y-%m-%d}-news"
    posts_file = today / "posts.json"
    if not posts_file.exists():
        print(f"No posts queued for today in {today}.")
        return True
    posts = json.loads(posts_file.read_text())
    waiting = [i for i, post in enumerate(posts) if not post.get("published")]
    if not waiting:
        print("All of today's posts are already published.")
        return True
    retried = bool(posts[waiting[0]].get("tries"))
    ok = _publish_one(posts_file, posts, waiting[0])
    if retried and len(waiting) > 1:
        ok = _publish_one(posts_file, posts, waiting[1]) and ok
    return ok


def publish_due(queue_dir, now=None):
    """Publish the post that is due now, if any. Two wakes close together never send a post before its time."""
    now = now or dt.datetime.now(dt.UTC)
    days = {"today": now, "yesterday": now - dt.timedelta(days=1)}
    files = {name: queue_dir / f"{day:%Y-%m-%d}-news" / "posts.json" for name, day in days.items()}
    batches = {name: json.loads(file.read_text()) if file.exists() else None for name, file in files.items()}
    batch, due = tick.due_posts(now, batches["today"], batches["yesterday"])
    if not due:
        print("No post is due right now.")
        return True
    posts = batches[batch]
    retried = bool(posts[due[0]].get("tries"))
    ok = _publish_one(files[batch], posts, due[0])
    if retried and len(due) > 1:
        ok = _publish_one(files[batch], posts, due[1]) and ok
    return ok


def _publish_one(posts_file, posts, index):
    post = posts[index]
    image = posts_file.parent / Path(post["image"]).name
    post["tries"] = post.get("tries", 0) + 1
    if meta.direct():
        done = meta.deliver(post, post["caption"], image=image, image_url=_image_url(posts_file.parent.name, image.name))
        return _finish(posts_file, posts, index, done)

    post["errors"] = []
    done = True
    try:
        _send_to_make(post, _image_url(posts_file.parent.name, image.name))
        post["sent_to_make"] = True
    except meta.MetaError as error:  # Make said no, so nothing was posted and it can be tried again
        post["errors"].append(f"Make: {error}")
        done = False
    except requests.RequestException as error:  # Make may have taken it, so don't send it twice
        post["errors"].append(f"Make: no answer ({type(error).__name__}), look whether the post is live")
    return _finish(posts_file, posts, index, done)


def _finish(posts_file, posts, index, done):
    """Save the result first, so a post is never sent twice, and then tell Telegram how it went."""
    post = posts[index]
    if done or post["tries"] >= MAX_TRIES:
        post["published"] = dt.datetime.now(dt.UTC).isoformat(timespec="minutes")
    posts_file.write_text(json.dumps(posts, indent=2))

    label = f"Post {index + 1} of {len(posts)} ({post['image_headline']})"
    if post.get("sent_to_make"):
        lines = [f"{label} was sent to Make for Facebook and Instagram.", *post["errors"]]
    else:
        lines = [label, *meta.report(post)]
    if not post.get("published"):
        lines.append("What is missing will be tried again at the next posting time.")
    elif not done:
        lines.append(f"Given up after {post['tries']} tries.")
    print("\n".join(lines))
    notify.send_text("\n".join(lines))
    return not post["errors"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--queue", type=Path, default=Path("out"), help="Folder that holds <date>-news/")
    parser.add_argument("--due", action="store_true", help="Only publish when a post is due at this hour")
    parser.add_argument("--check", action="store_true", help="Only test the connection, post nothing")
    parser.add_argument("--check-meta", action="store_true", help="Only test the Meta connection, post nothing")
    parser.add_argument("--watch-meta", action="store_true", help="Warn when the Meta token stops working soon")
    args = parser.parse_args()
    if args.watch_meta:
        watch_meta()
    elif args.check or args.check_meta:
        check(args.check_meta)
    elif not (publish_due if args.due else publish_next)(args.queue):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
