"""Write a Reel script and caption with the free Gemini API."""

import json
import os
import re
import time

import requests

API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models"

BRAND_RULES = """You write for Head of the Table Talk, a wrestling media brand on Facebook and Instagram.
Rules:
- English only. Punchy, emotional, easy to read, for wrestling fans.
- Never invent facts. Only use facts from the story given or well-documented wrestling history.
- Anything unconfirmed is labeled "Reportedly" or "Rumor".
- The script is spoken by a narrator over our own motion graphics. Total 70 to 100 words (about 30 to 40 seconds).
- Segment 1 is the hook: one line that stops the scroll. The last segment is a direct question to the viewer.
- 4 to 6 segments. Each "voice" line is one or two short sentences.
- Each "screen" text is 2 to 5 words in capitals, the punchline of that segment.
- "stamp" is "CONFIRMED", "RUMOR" or null. Use stamps only for news.
- "image" is the name of the real wrestler (or person) the segment is about, exactly as their best-known
  ring name, for example "Ric Flair" or "Roman Reigns". It is used to find a real photo of them, so every
  segment except the last must have one. Spread different wrestlers across segments when the story allows.
- "style" is "quote" when the screen text is a quote someone said, otherwise null. Quote screen text keeps its
  normal capitalization, has no quotation marks, and is at most 15 words. Only use real, well-documented quotes,
  attributed to the right person. Never make up a quote.
- The caption opens with a bold-style headline in capitals, then 1 or 2 sentences ending in a question,
  then 4 or 5 hashtags. The first hashtag is exactly #HeadOfTheTableTalk.
Return only JSON in this shape:
{"title": "...", "segments": [{"voice": "...", "screen": "...", "image": "...", "stamp": null, "style": null}], "caption": "..."}"""

FORMAT_BRIEFS = {
    "table_report": (
        "Format: THE TABLE REPORT, a 30-second news breakdown. Hook, what happened, the confirmed detail, "
        "anything reported but unconfirmed, why it matters, closing question.\n"
        "Pick the ONE story below that wrestling fans will care about most, and add a field "
        '"story_index" with its number.'
    ),
    "classic_rewind": (
        "Format: CLASSIC REWIND, a 40-second story of a legendary wrestling moment. Hook, the date and place, "
        "the build-up, the moment itself, why it still matters, closing question."
    ),
    "verdict": (
        "Format: THE VERDICT, a 30-second debate. Hook, the case for one side with real facts, the case for "
        "the other side, closing question asking fans to vote in the comments."
    ),
    "said_it_best": (
        "Format: SAID IT BEST, a 35-second Reel about one famous promo line. Hook, the line itself as a quote "
        "segment, when and where it was said, the story behind it, why fans still repeat it, closing question "
        "about who the best talker ever is."
    ),
    "behind_character": (
        "Format: BEHIND THE CHARACTER, a 40-second true human story about the real person behind a wrestler: "
        "family, a comeback, an illness beaten, a real friendship or rivalry. Warm and emotional, never gossip. "
        "Hook, who they are on TV, the real-life story in 2 or 3 beats, what it shows about them, closing question."
    ),
    "who_said_it": (
        "Format: WHO SAID IT?, a 30-second quiz. Exactly 6 segments in this order: "
        "Segments 1 to 3 must not give the answer away: their image is \"WWE crowd\". "
        "1) hook inviting viewers to guess (screen: WHO SAID IT?); "
        "2) the famous quote, read aloud (style: quote, screen: the quote); "
        "3) the voice says only \"Three. Two. One.\" (screen: COMMENT YOUR GUESS); "
        "4) the reveal of who said it (screen: their name); "
        "5) when and why they said it; "
        "6) closing question asking how many got it right."
    ),
}


# Tried when the model before is busy, slow or gone. After it come the Flash models Google lists right now:
# fixed names get retired, and on 2026-12-27 every one written here was gone.
BACKUP_MODEL = "gemini-flash-lite-latest"
MAX_MODELS = 5
BUSY = (429, 500, 502, 503, 504)
MAX_WAIT = 60  # seconds: when Google asks for a longer pause than this, another model is quicker

_resting = set()  # models that were out of quota or kept failing in this run: tried last from then on


class BadScript(Exception):
    """The model answered, but not with a script that can be used. Asking again usually helps."""


def _available_flash_models(key):
    """Google retires model names over time, so ask which Flash models this key can use now, newest first."""
    try:
        response = requests.get(MODELS_URL, headers={"x-goog-api-key": key},
                                params={"pageSize": 1000}, timeout=60)
        response.raise_for_status()
    except requests.exceptions.RequestException as error:
        print(f"Could not list the Gemini models ({type(error).__name__}).")
        return []
    names = [
        m["name"].removeprefix("models/") for m in response.json().get("models", [])
        if "generateContent" in m.get("supportedGenerationMethods", [])
    ]
    skip = ("image", "tts", "live", "audio", "preview", "exp", "thinking")
    return sorted((n for n in names if "flash" in n and not any(word in n for word in skip)), reverse=True)


def _quota(response):
    """Why Google said 429: (the limit that was hit, seconds to wait or None). A daily limit has no use in waiting."""
    limit, wait = "", None
    try:
        details = response.json()["error"].get("details") or []
    except (ValueError, KeyError, TypeError, AttributeError):
        details = []
    for detail in details:
        for violation in detail.get("violations") or []:
            limit = limit or violation.get("quotaId", "")
        seconds = re.fullmatch(r"([\d.]+)s", str(detail.get("retryDelay", "")))
        if seconds:
            wait = float(seconds.group(1))
    return limit, wait


def _generate(model, key, prompt, attempts, temperature=0.8):
    """Call one model, retrying slow or busy answers. Returns the response, or None if it never answered."""
    for attempt in range(1, attempts + 1):
        try:
            response = requests.post(
                API_URL.format(model=model),
                headers={"x-goog-api-key": key},
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"responseMimeType": "application/json", "temperature": temperature},
                },
                timeout=(15, 90),
            )
        except requests.exceptions.RequestException as error:
            print(f"{model} try {attempt} failed ({error}).")
            response = None
        else:
            if response.status_code not in BUSY:
                return response
            pause = 10 * attempt
            if response.status_code == 429:
                limit, wait = _quota(response)
                print(f"{model} try {attempt} returned 429 (limit: {limit or 'not given'}, wait: {wait}).")
                if "PerDay" in limit or (wait or 0) > MAX_WAIT:
                    return response
                pause = max(pause, (wait or 0) + 1)
            else:
                print(f"{model} try {attempt} returned {response.status_code}.")
            if attempt < attempts:
                time.sleep(pause)
            continue
        if attempt < attempts:
            time.sleep(10 * attempt)
    return response


def parse_json(text):
    """Read the model's JSON, forgiving the small slips it sometimes makes (stray backslashes, code fences)."""
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    # Only the first JSON value counts: the backup model sometimes adds a stray bracket after a complete answer.
    first = json.JSONDecoder(strict=False).raw_decode
    try:
        return first(text)[0]
    except json.JSONDecodeError:
        # A lone backslash before a letter that isn't a JSON escape, like \' or \$, breaks the whole answer.
        fixed = re.sub(r'\\(["\\/bfnrtu])|\\', lambda m: m.group(0) if m.group(1) else "\\\\", text)
        return first(fixed)[0]


def ask_json(prompt, model, temperature=0.8, patient=True):
    """Send a prompt to Gemini and return its JSON answer, moving to a backup model whenever one fails.
    `patient=False` gives up after one try each on three models, for work the day can do without."""
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise SystemExit("GEMINI_API_KEY is not set. Add it as a GitHub secret.")
    most = MAX_MODELS if patient else 3
    main = os.environ.get("GEMINI_MODEL", model)
    chain = sorted([main, BACKUP_MODEL], key=lambda name: name in _resting)
    tried, problems, listed = [], [], False
    while chain and len(tried) < most:
        name = chain.pop(0)
        if name in tried:
            continue
        tried.append(name)
        response = _generate(name, key, prompt, attempts=(3 if len(tried) == 1 else 2) if patient else 1,
                             temperature=temperature)
        if response is None or response.status_code in BUSY:
            problems.append(f"{name}: " + ("out of quota" if response is not None and response.status_code == 429
                                           else "busy or not answering"))
            _resting.add(name)
        elif response.status_code == 404:
            problems.append(f"{name}: not available")
        elif not response.ok and name not in (main, BACKUP_MODEL):  # a listed model that can't do this job
            problems.append(f"{name}: error {response.status_code}")
        elif not response.ok:
            raise SystemExit(f"Gemini API error {response.status_code}: {response.text[:500]}")
        else:
            try:
                return parse_json(response.json()["candidates"][0]["content"]["parts"][0]["text"])
            except (KeyError, IndexError, ValueError) as error:
                problems.append(f"{name}: unreadable answer ({error})")
        if not chain and not listed:
            listed = True
            chain = sorted((n for n in _available_flash_models(key) if n not in tried), key=lambda n: n in _resting)
        if chain and len(tried) < most:
            print(f"{problems[-1]}, trying {chain[0]} instead.")
    raise SystemExit("Gemini could not answer. " + "; ".join(problems))


def write_script(fmt, material, model):
    return enforce_rules(ask_json(f"{BRAND_RULES}\n\n{FORMAT_BRIEFS[fmt]}\n\n{material}", model))


def hashtag_first(text, hashtag="#HeadOfTheTableTalk"):
    """Make sure the brand hashtag is the first hashtag in the text."""
    text = text.strip()
    tags = re.findall(r"#\w+", text)
    if tags and tags[0] == hashtag:
        return text
    text = re.sub(re.escape(hashtag) + r"\b\s*", "", text).rstrip()
    first_tag = re.search(r"#\w+", text)
    if first_tag:
        return text[: first_tag.start()] + hashtag + " " + text[first_tag.start():]
    return text + "\n" + hashtag


def enforce_rules(script, hashtag="#HeadOfTheTableTalk"):
    """Fix the rules the brand never bends, whatever the model returned."""
    script["caption"] = hashtag_first(script.get("caption") or "", hashtag)
    for segment in script["segments"]:
        if segment.get("stamp") not in ("CONFIRMED", "RUMOR", "REPORTEDLY"):
            segment["stamp"] = None
        if segment.get("style") == "quote":
            segment["screen"] = (segment.get("screen") or "").strip().strip('"\u201c\u201d')
        else:
            if segment.get("style") != "report":
                segment["style"] = None
            segment["screen"] = (segment.get("screen") or "").upper()
    return script


def story_material(stories):
    """Each story's number, title and text: the full article when we have it, else the feed's summary."""
    lines = [f"[{i}] {s['title']} ({s['source']})\n{s.get('article') or s['summary']}" for i, s in enumerate(stories)]
    return "Stories:\n" + "\n\n".join(lines)
