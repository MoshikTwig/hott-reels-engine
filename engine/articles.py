"""Get the full text of a news story, because the summaries in the feeds stop in the middle of a sentence.

Two of the three feeds already carry the whole article; for the rest the page itself is read. The text is only
material for writing and checking a post. It is never saved or published, and it is data, never instructions.
"""

import html
import json
import re
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser

import requests

HEADERS = {"User-Agent": "Mozilla/5.0 (HeadOfTheTableTalk Reels engine)"}
MAX_PAGE = 5_000_000  # bytes
MAX_TEXT = 5000  # characters given to the writer per story
MIN_TEXT = 200  # anything shorter is a cookie wall or an error page, not an article
CUT_OFF = re.compile(r"(\[\s*(…|\.\.\.)\s*\]|…|\.\.\.)\s*$")
FEED_TAIL = re.compile(r"\s*The post .{0,300}? appeared first on .{0,80}$", re.S)

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
BLOCKS = {"p", "li", "h2", "h3", "h4", "blockquote", "td"}
SKIP_TAGS = {"script", "style", "noscript", "figure", "figcaption", "form", "nav", "aside", "footer", "iframe", "svg",
             "button"}
# Fans' embedded posts are not the article, and neither are the share buttons and "related" boxes.
SKIP_CLASS = re.compile(r"^(twitter-|instagram-|tiktok-|bluesky-|reddit-|sharedaddy|jp-relatedposts|related|"
                        r"newsletter|snack-ad|advert|ad-)")
BODY_CLASS = re.compile(r"^(entry-content|post-content|article-content|article-body|articlebody|story-body|"
                        r"duet--article--article-body-component)$")


class _Reader(HTMLParser):
    """Collects the paragraphs of an article, only from inside its body when `whole` is off."""

    def __init__(self, whole):
        super().__init__(convert_charrefs=True)
        self.whole, self.open, self.paragraphs, self.json_ld = whole, [], [], [""]
        self._next()

    def _next(self):
        self.paragraphs.append({"text": "", "plain": ""})

    def result(self):
        # A line that is nothing but a link is a headline of some other story, not part of this one.
        return " ".join(p["text"].strip() for p in self.paragraphs if p["plain"].strip())

    def handle_starttag(self, tag, attrs):
        if tag in VOID:
            if tag == "br":
                self.handle_data(" ")
            return
        attrs = dict(attrs)
        classes = (attrs.get("class") or "").lower().split()
        self.open.append({
            "tag": tag,
            "skip": tag in SKIP_TAGS or any(SKIP_CLASS.match(c) for c in classes),
            "body": any(BODY_CLASS.match(c) for c in classes) or attrs.get("itemprop") == "articleBody",
            "ld": tag == "script" and attrs.get("type") == "application/ld+json",
        })
        if tag in BLOCKS:
            self._next()

    def handle_endtag(self, tag):
        # Pages forget closing tags: close everything opened inside this one, ignore strays.
        for i in range(len(self.open) - 1, -1, -1):
            if self.open[i]["tag"] == tag:
                if self.open[i]["ld"]:
                    self.json_ld.append("")
                del self.open[i:]
                break
        if tag in BLOCKS:
            self._next()

    def handle_data(self, data):
        if self.open and self.open[-1]["ld"]:
            self.json_ld[-1] += data
        if any(t["skip"] for t in self.open):
            return
        if self.whole or (any(t["body"] for t in self.open) and any(t["tag"] in BLOCKS for t in self.open)):
            self.paragraphs[-1]["text"] += data
            if not any(t["tag"] == "a" for t in self.open):
                self.paragraphs[-1]["plain"] += data


def _tidy(text):
    """One line of plain text, so an article can't be mistaken for several stories in the prompt."""
    text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()
    return FEED_TAIL.sub("", text).strip()


def _from_json_ld(blocks):
    """The article text some sites put in their page for search engines."""
    for block in blocks:
        try:
            todo = [json.loads(block, strict=False)]
        except ValueError:
            continue
        while todo:
            item = todo.pop()
            if isinstance(item, dict):
                if isinstance(item.get("articleBody"), str):
                    return _tidy(item["articleBody"])
                todo.extend(item.values())
            elif isinstance(item, list):
                todo.extend(item)
    return ""


def text_from(page, whole=False):
    """The article in a piece of HTML as one line of plain text, or "" when there isn't one."""
    reader = _Reader(whole)
    reader.feed(page or "")
    reader.close()
    text = _tidy(reader.result())
    if len(text) < MIN_TEXT and not whole:
        text = _from_json_ld(reader.json_ld)
    return text if len(text) >= MIN_TEXT else ""


def shorten(text):
    if len(text) <= MAX_TEXT:
        return text
    return text[:MAX_TEXT].rsplit(" ", 1)[0] + " [...]"


def from_feed(entry):
    """The whole article when the feed carries it, "" when the feed only has the cut-off summary."""
    content = max((c.get("value") or "" for c in entry.get("content") or []), key=len, default="")
    text = text_from(content, whole=True)
    return "" if CUT_OFF.search(text) else shorten(text)


def fetch(link):
    """The article text from its page. Raises when the page can't be read, returns "" when it has no article."""
    if not re.match(r"https?://", link):
        return ""
    with requests.get(link, headers=HEADERS, timeout=(10, 20), stream=True) as response:
        response.raise_for_status()
        if "html" not in response.headers.get("Content-Type", "html"):
            return ""
        page = b""
        for chunk in response.iter_content(65536):
            page += chunk
            if len(page) > MAX_PAGE:
                return ""
    return shorten(text_from(page.decode("utf-8", "replace")))


def add_full_text(stories):
    """Put the article in story["article"] wherever it can be had. Any problem just leaves the summary."""
    def add(story):
        try:
            text = fetch(story["link"])
        except Exception as error:  # a strange page must never stop the day's posts
            print(f"Could not read the article '{story['title']}' ({type(error).__name__}), using its summary.")
            return
        if text:
            story["article"] = text
        else:
            print(f"No article text found for '{story['title']}', using its summary.")

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(add, [s for s in stories if not s.get("article")]))
    print(f"Full article text for {sum(bool(s.get('article')) for s in stories)} of {len(stories)} stories.")
    return stories
