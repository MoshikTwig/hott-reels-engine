"""The daily Reel: today's biggest story, explained in 30 seconds, sent to Telegram for a yes.

python -m engine.reel                # pick today's story, write, render, send to Telegram with Post / Skip buttons
python -m engine.reel --no-notify    # only make it, in out/<date>-reel/
"""

import argparse
import datetime as dt
import json
import os
import re
from pathlib import Path

import requests
import yaml

from engine import articles, factcheck, feeds, news, notify, run, trending, webphotos, writer

ROOT = Path(__file__).resolve().parent.parent
NOT_PEOPLE = {"wwe", "aew", "tna", "roh", "nxt", "raw", "smackdown", "monday night raw", "friday night smackdown",
              "dynamite", "collision", "netflix", "wrestlemania", "summerslam", "royal rumble", "survivor series",
              "wwe universe", "wwe officials", "fans", "the fans", "crowd"}

PROMPT = """You write short vertical videos for Head of the Table Talk, a wrestling news page on Facebook and Instagram.
Format: a 30-second explainer of today's story: what happened, what is known about it, and why, when the story says why.
Pick the ONE story below that fans will care about most. Prefer a story whose text really gives the reason for what
happened: a plain signing, result or announcement is weaker. Prefer stories about well-known wrestlers: the video needs many real photos of them.
Every photo must be of the person the line is about (never a parent standing in for their child).

Rules:
- English only. Punchy, easy to follow when heard once. A narrator reads every "voice" line.
- Only use facts from the story given. Never invent names, dates, quotes, numbers or reasons. Summaries often stop
  mid-sentence with [...]: ignore that last cut-off sentence completely, never guess how it continues.
{rules}
- The report "headline" says exactly what was reported, with the same certainty (a "possible" reason stays
  "possible"), and it must not take sides in a dispute. Unconfirmed claims say "reportedly" or name who reported it.
- Never name a website or a news outlet. A reporter's name is fine.
- Never pick a story about the death of a child, a crime investigation or someone's family tragedy: this format
  asks "why", and those are not stories to explain in a punchy video. Prefer stories about decisions, returns,
  contracts, booking, absences, title changes and backstage reports.
- If the story involves a wrestler's death or an injury, stay respectful and serious.
- 5 or 6 segments, 70 to 90 words in total.
- Segment 1 is the hook. It has "pointer": true, names the main person, and never promises more than the story gives:
  - Only when the story itself states the reason: the voice may start with "Here's the real reason", the "screen" is
    the same in 4 to 8 words, in capitals, starting with THE REAL REASON, and a later segment tells that reason.
    Copy the sentence of the story that states it, word for word, into "reason_quote" (the only
    place where a sentence is copied; nobody sees it).
  - Otherwise "reason_quote" is "" and the hook is the news itself, its most surprising true fact, in
    a full sentence with the main person's name. Its "screen" is that fact in 4 to 8 words, in capitals, saying what
    happened and not only the subject ("CONTRACT STATUS" says nothing). Then never say "real reason",
    "here's why" or "the truth about" anywhere, also not in the title or the caption.
  "It hasn't happened because it hasn't happened yet" or "because talks continue" is not a reason.
- Exactly one segment (usually 2 or 3) is the key report, with "style": "report", a "headline" of 5 to 10 words
  that states the key fact, "highlight" (the 1 to 3 words to color gold, usually a name) and "tag"
  (REPORT, CONFIRMED or RUMOR).
- Every voice line tells something new. Never say the hook again in other words in a later segment.
- Other middle segments have no "screen". Use "stamp": "REPORTEDLY" on one that is only reported, else null. What the
  person said themselves, in an interview or a post, is not "REPORTEDLY".
- Every segment except the last has "image": the photo it needs, written "Ring Name | a few words of context",
  for example "Roman Reigns | entrance" or "CM Punk | promo". The name must be the real person the line is
  about, exactly as fans know them. Also give "shots": 1 or 2 more photos in the same format, so the picture changes
  every 2 seconds. Always a real person named in the story, never a show, a company, a logo or an arena.
  Mostly the main person of the story; other people only when the line is about them.
- The last segment is a question to the viewer with two sides. Its "screen" is that question in capitals
  (3 to 7 words), and "vote" is two short answers of 1 or 2 words each, without numbers. Its voice is at most
  12 words: the question, then "Comment one or two." No "image".
- "caption": a capitals headline as certain as the story ("could" stays "could", never "set to"), 1 or 2 short
  sentences of facts, the question of the last segment, "Comment 1 or 2" with what each means, then 4 or
  5 hashtags; the first is exactly #HeadOfTheTableTalk. No links, no website names.
- "main_person": the ring name of the one wrestler the video is about.
Return only JSON:
{{"story_index": 0, "main_person": "...", "title": "...", "reason_quote": "...", "segments": [{{"voice": "...", "screen": "...", "pointer": true, "image": "...",
"shots": ["..."]}}, ...], "caption": "..."}}

{stories}"""


def todays_stories(config):
    """The stories behind today's news posts (already checked for duplicates), else fresh ones from the feeds."""
    repo = os.environ.get("GITHUB_REPOSITORY", "MoshikTwig/hott-reels-engine")
    today = dt.datetime.now(dt.UTC)
    url = f"https://raw.githubusercontent.com/{repo}/queue/{today:%Y-%m-%d}-news/posts.json"
    try:
        response = requests.get(url, params={"t": int(today.timestamp())}, timeout=30)
        if response.ok:
            stories = [post["story"] for post in response.json() if post.get("story")]
            unique = []
            for story in stories:
                if not any(feeds.same_story(story["title"], s["title"]) for s in unique):
                    unique.append(story)
            if unique:
                return unique
    except (requests.RequestException, ValueError) as error:
        print(f"Could not read today's posts: {error}")
    return feeds.fresh_stories(config["feeds"], full_text=True)


HOT_NOTE = ("These stories are ordered from the most talked about right now to the least. Strongly prefer the first "
            "ones: pick a later one only when the first ones have no real question to answer.\n\n")


REJECTED_NOTE = ("Your last script, about \"{title}\", was rejected by the fact check: {wrong}\nWrite a new one without that "
                 "mistake, or pick another story.\n\n")


def write_script(stories, model, hot=False, rejected=""):
    """`rejected` is a REJECTED_NOTE about the script before this one. The story in the script never holds the
    article: the script is saved on public branches."""
    material = rejected + (HOT_NOTE if hot else "") + writer.story_material(stories)
    script = writer.ask_json(PROMPT.format(rules=news.SOURCE_RULES, stories=material), model)
    if isinstance(script, list):  # the backup model sometimes wraps the answer in a list
        script = next((item for item in script if isinstance(item, dict)), {})
    if not isinstance(script, dict):
        raise writer.BadScript("the answer is not a script")
    try:
        index = int(script.get("story_index") or 0)
    except (TypeError, ValueError):
        index = 0
    story = stories[index if 0 <= index < len(stories) else 0]
    segments = script["segments"] = script.get("segments") or []
    if len(segments) < 3:
        raise writer.BadScript(f"only {len(segments)} segments")
    if not all(isinstance(segment, dict) and segment.get("voice") for segment in segments):
        raise writer.BadScript("a segment has nothing to say")
    factcheck.fix_script_names(script, story)  # before the photos: a misspelled name finds none
    for segment in segments[1:]:
        segment["pointer"] = False
    last = segments[-1]
    last.pop("image", None)
    last.pop("shots", None)
    if isinstance(last.get("vote"), list) and len(last["vote"]) == 2:
        last["vote"] = [re.sub(r"^\s*\d+[.):]?\s*", "", str(v)) for v in last["vote"]]
    else:
        last.pop("vote", None)
    # Photos only of people the story names; anything else (a show, a logo, a guess) becomes the main person.
    story_text = f"{story['title']} {story.get('summary', '')} {story.get('article', '')}"
    main = next((n for n in (str(seg.get("image") or "").partition("|")[0].strip() for seg in segments)
                 if n and webphotos.names_person(story_text, n)), None)

    def checked(wanted):
        name, _, extra = str(wanted or "").partition("|")
        if main and (name.strip().lower() in NOT_PEOPLE or not webphotos.names_person(story_text, name.strip())):
            return f"{main} | {extra.strip()}"
        return wanted

    for segment in segments[:-1]:
        segment["image"] = checked(segment.get("image"))
        segment["shots"] = [checked(s) for s in (segment.get("shots") or []) if isinstance(s, str)]
        if segment.get("style") == "report":
            segment["headline"] = segment.get("headline") or segment.get("screen") or story["title"]
        elif segment is not segments[0]:
            segment["screen"] = ""
        segment["shots"] = [s for s in (segment.get("shots") or []) if isinstance(s, str)][:2]
    script = writer.enforce_rules(script)
    script["story"] = {key: value for key, value in story.items() if key != "article"}
    body = script["caption"].replace("#HeadOfTheTableTalk", "").strip()
    if len(body) < 40:  # the model sometimes leaves the caption out: build one from the script itself
        vote = last.get("vote") or ["Yes", "No"]
        person = script.get("main_person") or ""
        tag = "#" + re.sub(r"[^A-Za-z0-9]", "", person) if person else "#WWE"
        lines = [s["voice"] for s in segments[1:-1] if s.get("voice")]
        script["caption"] = (f"{(script.get('title') or story['title']).upper()}\n\n" + " ".join(lines)
                             + f"\n\n{last.get('screen', '').capitalize()} Comment 1 for {vote[0]}, 2 for {vote[1]}."
                             + f"\n\n#HeadOfTheTableTalk {tag} #WWE #WrestlingNews")
    return script


SUFFIXES = {"": "Today's Reel", "x": "Extra Reel", "p": "Afternoon Reel"}  # <date><suffix>-reel on reel-queue


def morning_story(date, suffix=""):
    """The story of one of today's Reels (from the reel-queue branch), so a later Reel can pick a different one."""
    repo = os.environ.get("GITHUB_REPOSITORY", "MoshikTwig/hott-reels-engine")
    url = f"https://raw.githubusercontent.com/{repo}/reel-queue/{date}{suffix}-reel/status.json"
    try:
        response = requests.get(url, params={"t": int(dt.datetime.now(dt.UTC).timestamp())}, timeout=30)
        if response.ok:
            status = response.json()
            # Reels made before the story was recorded only have their own title and caption headline.
            headline = (status.get("caption") or "").split("\n")[0]
            return {"link": status.get("story_link", ""),
                    "title": status.get("story_title") or headline or status.get("title", ""),
                    "reel_title": status.get("title", ""), "person": status.get("main_person", "")}
    except (requests.RequestException, ValueError) as error:
        print(f"Could not read today's Reel: {error}")
    return None


def todays_reel_stories(date, but=None):
    """Links and titles of every Reel already made today, except the one with suffix `but`."""
    used = []
    for suffix in SUFFIXES:
        if suffix != but:
            story = morning_story(date, suffix)
            if story:
                print(f"Already a Reel today about: {story['title'] or story['link']}")
                used += [story["link"], story["title"], story["reel_title"].replace("The Real Reason", ""),
                         story["person"]]
    return [u for u in used if u]


def send_for_approval(reel, script, date):
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        print("Telegram secrets not set, skipping the approval message.")
        return
    base = f"https://api.telegram.org/bot{token}"
    buttons = {"inline_keyboard": [[{"text": "✅ Post it", "callback_data": f"reel:post:{date}"},
                                    {"text": "❌ Skip", "callback_data": f"reel:skip:{date}"}]]}
    label = SUFFIXES.get(date[10:], "Today's Reel")
    with open(reel, "rb") as video:
        requests.post(f"{base}/sendVideo", timeout=300, files={"video": video}, data={
            "chat_id": chat, "supports_streaming": "true",
            "caption": f"{label}: {script.get('title', '')}\n\nTap Post it and it goes live on Facebook "
                       "and Instagram within a few minutes. Skip and nothing is posted.",
            "reply_markup": json.dumps(buttons),
        }).raise_for_status()
    requests.post(f"{base}/sendMessage", timeout=60, data={
        "chat_id": chat, "text": script["caption"][:4096], "disable_web_page_preview": "true",
    }).raise_for_status()


MIN_OWN_PHOTOS = 2  # and at least this many of them show the person the Reel is about
MIN_PHOTOS = 6  # fewer distinct photos than this and the Reel looks repetitive: try another story


def well_known(name):
    """True when the person has their own English Wikipedia page as a wrestler: then the web has plenty of real
    photos of them. Unknown names (a new signing, a wrestler's relative) give Reels full of the wrong people."""
    if not name:
        return False
    # One-word ring names ("Asuka") often land on a disambiguation page, so the "(wrestler)" page is tried too.
    for title in (name.strip(), f"{name.strip()} (wrestler)"):
        try:
            response = requests.get(f"https://en.wikipedia.org/api/rest_v1/page/summary/{title.replace(' ', '_')}",
                                    headers={"User-Agent": "HeadOfTheTableTalkReels/1.0 "
                                                           "(github.com/MoshikTwig/hott-reels-engine)"}, timeout=20)
            if not response.ok:
                continue
            page = response.json()
        except (requests.RequestException, ValueError):
            continue
        text = f"{page.get('description', '')} {page.get('extract', '')}".lower()
        if page.get("type") == "standard" and "wrestl" in text:
            return True
    return False


class Prefetched:
    """Photos found before rendering, handed to the renderer by the same keys it asks with."""

    def __init__(self, found):
        self.found = found
        self.last = None

    def photo_for(self, wanted, index, reuse=False):
        path = self.found.get(str(index)) or self.last
        self.last = path
        return path

    def credit_line(self):
        return ""


def find_photos(script, out_dir):
    """Find every photo the script asks for. Returns (photos by key, number of distinct photos, how many of those
    show the person the Reel is about). The photos of anyone else are listed in script["other_people"], by the same
    keys, so the Reel can say who they are."""
    picker = webphotos.WebPhotoPicker(out_dir, script.get("story"))
    found = {}
    for i, segment in enumerate(script["segments"][:-1]):
        for key, wanted in [(str(i), segment.get("image")),
                            *((f"{i}_{k}", shot) for k, shot in enumerate(segment.get("shots") or [], 1))]:
            path = picker.photo_for(wanted, key)
            if path:  # a reused photo is recorded too, so the renderer shows that one and not the last frame
                found[key] = path
    distinct = len(set(found.values()))
    person = script.get("main_person") or ""
    own = [path for name, paths in picker.by_person.items() if webphotos.names_person(name, person) for path in paths]
    if own and found.get("0") not in own:  # the hook names the person, so it must show them
        found["0"] = own[0]
    if found and "0" not in found:  # the hook must never open on an empty frame
        found["0"] = next(iter(found.values()))
    others = {path: name for name, paths in picker.by_person.items() if not webphotos.names_person(name, person)
              for path in paths}  # by the photo and not by what was asked for: a reused one can be someone else
    script["other_people"] = {key: others[path] for key, path in found.items() if person and path in others}
    return found, distinct, len(own)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-notify", action="store_true")
    parser.add_argument("--script", help="Render this script JSON instead of writing one (it may include a story)")
    parser.add_argument("--story", help="Only consider stories whose title contains this text")
    parser.add_argument("--extra", action="store_true",
                        help="A second Reel today: its own Post / Skip buttons, and a different story from today's Reel")
    parser.add_argument("--afternoon", action="store_true",
                        help="The afternoon Reel: the most talked-about story right now, different from today's Reels")
    args = parser.parse_args()

    config = yaml.safe_load((ROOT / "config.yaml").read_text())
    today = f"{dt.datetime.now(dt.UTC):%Y-%m-%d}"
    date = today + ("p" if args.afternoon else "x" if args.extra else "")
    out_dir = ROOT / "out" / f"{date}-reel"
    if args.script:
        script = writer.enforce_rules(json.loads(Path(args.script).read_text()))
        found, distinct, own = find_photos(script, out_dir)
    else:
        used_today = todays_reel_stories(today, "p") if args.afternoon else []
        stories = trending.hot_stories(config, skip=used_today) if args.afternoon else todays_stories(config)
        if args.story:
            stories = [s for s in stories if args.story.lower() in s["title"].lower()] or stories
        if args.extra:
            used = morning_story(today)
            if used and (used["link"] or used["title"]):
                print(f"Today's Reel was about: {used['title'] or used['link']}")
                stories = [s for s in stories if s["link"] != used["link"]
                           and not (used["title"] and feeds.same_story(s["title"], used["title"]))]
        articles.add_full_text(stories)
        rejected, rejections = "", {}
        for attempt in range(6):
            if not stories:
                raise SystemExit("No story had enough photos and a script that passed the fact check today.")
            try:
                script = write_script(stories, config["ai"]["model"], hot=args.afternoon, rejected=rejected)
            except writer.BadScript as error:
                print(f"The script can't be used ({error}), asking again")
                continue
            rejected = ""
            person = script.get("main_person") or ""
            hook = script["segments"][0].get("voice", "")
            if not (well_known(person) and webphotos.names_person(hook, person)):
                print(f"{script['story']['title']}: {person!r} isn't a well-known wrestler, trying another story")
                stories = [s for s in stories if s["link"] != script["story"]["link"]]
                continue
            if any(webphotos.names_person(used, person) for used in used_today):
                print(f"{script['story']['title']}: today already had a Reel about {person}, trying another story")
                stories = [s for s in stories if s["link"] != script["story"]["link"]]
                continue
            link = script["story"]["link"]
            story = next(s for s in stories if s["link"] == link)  # this one still has the article
            checked, wrong = factcheck.check_script(script, story, config["ai"]["model"])
            if checked is None:
                rejected = REJECTED_NOTE.format(title=story["title"], wrong=wrong)
                rejections[link] = rejections.get(link, 0) + 1
                if rejections[link] == 2:  # one rewrite, then another story
                    stories = [s for s in stories if s["link"] != link]
                continue
            script = checked
            script.pop("reason_quote", None)  # a sentence of the article: only for the check, never saved
            found, distinct, own = find_photos(script, out_dir)
            print(f"{script['story']['title']}: {distinct} distinct photos, {own} of {person}")
            if distinct >= MIN_PHOTOS and own >= MIN_OWN_PHOTOS:
                break
            stories = [s for s in stories if s["link"] != script["story"]["link"]]
        else:
            raise SystemExit("No story had enough photos and a script that passed the fact check today.")
    reel = run.build(script, config, out_dir, photos=Prefetched(found))
    (out_dir / "status.json").write_text(json.dumps({"date": date, "title": script.get("title", ""),
                                                     "caption": script["caption"], "state": "waiting",
                                                     "main_person": script.get("main_person", ""),
                                                     "story_title": (script.get("story") or {}).get("title", ""),
                                                     "story_link": (script.get("story") or {}).get("link", "")},
                                                    indent=2))
    print(f"Reel ready: {reel}")
    if not args.no_notify:
        send_for_approval(reel, script, date)


if __name__ == "__main__":
    main()
