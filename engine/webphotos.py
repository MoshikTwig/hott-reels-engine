"""Find photos for a story on the open web: the article's own pictures first, then an image search.

A segment asks for a photo with "Name | extra words", for example "Bronson Reed | Raw". The name decides
whose photo it must be: image search results only count when their title names that person, and every
photo must clearly show a face. Search results are often other wrestlers from the same show, so this
check matters more than anything else.

python -m engine.webphotos "Bronson Reed | WWE Raw"   # try a search and save what it finds in out/photos-test/
"""

import hashlib
import html
import json
import re
import sys
from pathlib import Path
from urllib.parse import urljoin

import requests

from engine import faces, render

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/130.0 Safari/537.36",
           "Accept-Language": "en-US,en;q=0.9"}
MIN_SIDE = 500
# Thumbnails of videos, memes and pinboards: usually covered in someone else's text and logos.
SKIP_HOSTS = ("ytimg.com", "youtube.com", "pinimg.com", "pinterest.", "tiktok", "fbcdn", "instagram",
              "twimg.com", "redd.it", "reddit", "memes", "imgflip", "shutterstock", "alamy", "dreamstime",
              "gettyimages.com/detail", "lookaside", "x.com", "/products/", "ebay", "etsy", "amazon",
              "signedbysuperstars", "retrowrestling", "/shop/", "walmart", "fanatics", "sportsmemorabilia")
SKIP_WORDS = ("logo", "meme", "poster", "card", "funko", "figure", "toy", "shirt", "merch", "wallpaper",
              "drawing", "cartoon", "render", "ai generated", "vs.png", "thumbnail", "signed", "autograph",
              "8x10", "memorabilia", "for sale", "price")


def _words(name):
    return [w.lower() for w in re.findall(r"[A-Za-z0-9']{3,}", name)]


def names_person(text, name):
    """True when the text names the person: their full name, or their last name for two-word names."""
    text = (text or "").lower()
    words = _words(name)
    if not words:
        return False
    if " ".join(words) in re.sub(r"[^a-z0-9' ]+", " ", text):
        return True
    return len(words) >= 2 and all(w in text for w in words)


def article_images(link):
    """Big photos from the story's own page: the share image, then pictures in the article."""
    try:
        page = requests.get(link, headers=HEADERS, timeout=30)
        page.raise_for_status()
    except requests.RequestException as error:
        print(f"Could not open {link}: {error}")
        return []
    text = page.text
    urls = []
    for pattern in (r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)',
                    r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']',
                    r'<meta[^>]+name=["\']twitter:image["\'][^>]+content=["\']([^"\']+)'):
        urls += re.findall(pattern, text, re.I)
    body = re.search(r"<article.*?</article>", text, re.S | re.I)
    for tag in re.findall(r"<img[^>]+>", body.group(0) if body else text, re.I)[:30]:
        src = re.search(r'(?:data-src|data-lazy-src|src)=["\']([^"\']+)', tag)
        if src and not re.search(r"avatar|logo|icon|emoji|gravatar|sprite|\.svg|\.gif", src.group(1), re.I):
            urls.append(src.group(1))
    return [urljoin(link, html.unescape(u)) for u in dict.fromkeys(urls)]


def _bing_tiles(text):
    results = []
    for blob in re.findall(r'\bm="(\{[^"]+\})"', text):
        try:
            data = json.loads(html.unescape(blob))
        except ValueError:
            continue
        if data.get("murl"):
            results.append((data["murl"], f"{data.get('t', '')} {data.get('desc', '')} {data.get('purl', '')}"))
    return results


def bing(query, count=40):
    """Image search results as (image url, title). Bing's image page holds them as JSON in each tile.

    Bing's quick "async" address sometimes ignores the query and returns unrelated pictures, so when nothing
    it returns names the first word of the query, the normal results page is read instead."""
    first_word = (re.findall(r"[A-Za-z0-9']{3,}", query) or [""])[0].lower()
    results = []
    for url, params in (("https://www.bing.com/images/async", {"q": query, "first": 0, "count": count,
                                                               "qft": "+filterui:imagesize-large", "adlt": "strict",
                                                               "mmasync": 1}),
                        ("https://www.bing.com/images/search", {"q": query, "qft": "+filterui:imagesize-large",
                                                                "form": "IRFLTR", "first": 1})):
        try:
            page = requests.get(url, headers=HEADERS, timeout=30, params=params)
            page.raise_for_status()
        except requests.RequestException as error:
            print(f"Image search failed for {query!r}: {error}")
            continue
        results = _bing_tiles(page.text)
        if any(first_word in t.lower() for _, t in results):
            return results
    return results


def duckduckgo(query, count=40):
    """Backup search, used when Bing returns nothing."""
    try:
        token_page = requests.get("https://duckduckgo.com/", params={"q": query, "iax": "images", "ia": "images"},
                                  headers=HEADERS, timeout=30)
        vqd = (re.search(r'vqd=["\']?([\d-]+)', token_page.text)
               or re.search(r'vqd["\']?\s*[:=]\s*["\']([\w-]+)["\']', token_page.text))
        if not vqd:
            print(f"Backup image search: no search token for {query!r}")
            return []
        page = requests.get("https://duckduckgo.com/i.js", headers={**HEADERS, "Referer": "https://duckduckgo.com/"},
                            timeout=30, params={"l": "us-en", "o": "json", "q": query, "vqd": vqd.group(1),
                                                "f": ",size:Large,,,,", "p": "1"})
        page.raise_for_status()
        return [(r["image"], f"{r.get('title', '')} {r.get('url', '')}") for r in page.json().get("results", [])][:count]
    except (requests.RequestException, ValueError, KeyError) as error:
        print(f"Backup image search failed for {query!r}: {error}")
        return []


# Wrestling and sports news sites: their photos are real event and press photos, not fan edits, flyers or merch.
NEWS_HOSTS = ("wwe.com", "wrestlingnews.co", "wrestlingheadlines.com", "cagesideseats.com", "wrestlinginc.com",
              "fightful.com", "sportskeeda.com", "ringsidenews.com", "itrwrestling.com", "athlonsports.com",
              "givemesport", "ewrestlingnews.com", "featuresofwrestling.com", "si.com", "espn", "cbssports.com",
              "bleacherreport.com", "wrestletalk.com", "pwmania.com", "411mania.com", "postwrestling.com",
              "wrestlingobserver.com", "f4wonline.com", "whatculture.com", "thesportster.com", "essentiallysports.com",
              "dailymail.co.uk", "thesun.co.uk", "mirror.co.uk", "nypost.com", "usatoday.com", "forbes.com",
              "tjrwrestling.net", "wrestlezone.com", "prowrestlingsheet", "pwinsider.com", "wikimedia.org",
              "wikipedia.org", "bodyslam.net", "allelitewrestling.com", "tmz.com", "talksport.com", "vox-cdn.com",
              "sportsnaut.com", "yardbarker.com", "fansided.com", "clutchpoints.com", "wrestlingworld.co")
SKIP_TEXT = ("ticket", "flyer", "graphic", "artwork", "key art", "promo art", "disney+", "disney plus",
             "disney-plus", "streaming", "how to watch", "start time", "premiere", "match card", "lineup", "meet and greet", "meet & greet", "autograph signing", "appearance", "fanart",
             "fan art", "concept", "fantasy", "custom", "mock", "ai art")


def _usable(url, title):
    """`title` also holds the address of the page the photo is on."""
    low = (url + " " + title).lower()
    return (not any(h in url.lower() for h in SKIP_HOSTS) and not any(w in low for w in SKIP_WORDS + SKIP_TEXT)
            and any(h in low for h in NEWS_HOSTS))


# WordPress news sites whose search API is open: each article's featured image is a real event or press photo.
WP_SITES = ("wrestlingnews.co", "www.ringsidenews.com", "www.wrestlingheadlines.com", "www.ewrestlingnews.com",
            "wrestletalk.com", "www.wrestlezone.com", "www.pwmania.com")


def news_sites(name, count=40):
    """Featured photos of recent articles that name the person in their headline, as (image url, title)."""
    results, named = [], 0
    for site in WP_SITES:
        try:
            page = requests.get(f"https://{site}/wp-json/wp/v2/posts", headers=HEADERS, timeout=20, params={
                "search": name, "per_page": 20, "_embed": "wp:featuredmedia", "_fields": "title,link,_embedded,_links"})
            if not page.ok:
                continue
            posts = page.json()
        except (requests.RequestException, ValueError):
            continue
        for post in posts if isinstance(posts, list) else []:
            title = html.unescape(re.sub(r"<[^>]+>", "", (post.get("title") or {}).get("rendered", "")))
            for media in (post.get("_embedded") or {}).get("wp:featuredmedia") or []:
                if isinstance(media, dict) and media.get("source_url"):
                    results.append((media["source_url"], f"{title} {media.get('alt_text', '')} {post.get('link', '')}"))
        # Only photos that name the person can be used, so only those count: a site answers with plenty of others.
        named = sum(names_person(t, name) for _, t in results)
        if named >= count:
            break
    print(f"News sites for {name!r}: {len(results)} photos, {named} name them")
    return results


def picture_id(url):
    """The same picture in another size counts once: ".../x-1024x576.jpg?w=800" and ".../x.jpg" match,
    and so do two copies of one Getty photo, even on different sites."""
    low = url.lower().split("?")[0]
    getty = re.search(r"gettyimages-(\d{6,})", low)
    if getty:
        return f"getty:{getty.group(1)}"
    folder, _, name = low.rpartition("/")
    name = re.sub(r"-(?:\d{2,4}x\d{2,4}|scaled|e\d{10,})(?=[.-])", "", name)
    return folder + "/" + re.sub(r"\.(?:jpe?g|png|webp|avif)$", "", name)


def look(path):
    """A 64-bit picture fingerprint (difference hash): the same photo resized, recompressed or lightly cropped
    gives almost the same bits, a different photo does not."""
    from PIL import Image, ImageOps
    with Image.open(path) as img:
        small = ImageOps.exif_transpose(img).convert("L").resize((9, 8), Image.LANCZOS)
    px = list(small.getdata())
    return sum(1 << i for i in range(64) if px[(i // 8) * 9 + i % 8] > px[(i // 8) * 9 + i % 8 + 1])


LOOKALIKE_BITS = 10


def batch(url):
    """A news site's upload folder for one month ("ringsidenews.com/2026/12"). Its stories about one interview
    all carry screenshots of the same video, so only one photo is taken from each folder. A gallery folder is
    one photo shoot, so it counts once too."""
    low = url.lower()
    found = (re.search(r"//(?:www\.)?([^/]+)/.*?/(gallery/[^/]+)/", low)  # one photo shoot
             or re.search(r"//(?:www\.)?([^/]+)/.*?/((?:19|20)\d\d/\d\d)/", low))
    return f"{found.group(1)}/{found.group(2)}" if found else None  # fingerprints this close (out of 64) are the same photo


def lookalike(a, b):
    return bin(a ^ b).count("1") <= LOOKALIKE_BITS


# More searches when the first ones run out: different shows and moments give different photos.
EXTRA_QUERIES = ("WWE", "Raw", "SmackDown", "entrance", "in ring", "promo", "match", "backstage")


class WebPhotoPicker:
    """Same job as images.PhotoPicker, but for news: photos from the article and the web."""

    def __init__(self, workdir, story=None):
        self.workdir = Path(workdir)
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.story = story or {}
        self.cache = {}
        self.used_urls, self.used_hashes = set(), set()
        # A hand-corrected script can name photos to leave out ("avoid" in its story).
        self.used_ids, self.used_batches = {picture_id(url) for url in self.story.get("avoid") or []}, set()
        self.shown = []  # (fingerprint, main face) of every photo picked, to keep out near copies
        self.extra = {}  # name -> how many extra searches were tried
        self.last = None
        self.best = {}
        self.article = None
        self.news = {}
        self.commons = {}
        self.by_person = {}  # name -> that person's photos, so a reuse never shows someone else

    def _article_candidates(self, name):
        if self.article is None:
            self.article = article_images(self.story["link"]) if self.story.get("link") else []
        # The story's photos belong to the story; they can only stand in for the person it is about.
        if names_person(self.story.get("title", "") + " " + self.story.get("summary", ""), name):
            return [(u, "article") for u in self.article]
        return []

    def _candidates(self, name, query):
        key = (name, query)
        if key not in self.cache:
            found = self._article_candidates(name)
            if name not in self.news:
                # News sites often show someone else on a story, so their photos are only used with a face check.
                self.news[name] = ([(u, t) for u, t in news_sites(name) if names_person(t, name) and _usable(u, t)]
                                   if faces.reference(name) is not None else [])
            found += self.news[name]
            if name not in self.commons:
                # Free photos named after the person: always there, even when the image searches misread the
                # name (on 2026-12-11 Bing read "CM Punk" as centimetres and found no photo of him at all).
                files = faces.commons_files(name)
                self.commons[name] = [(u, t) for u, t in files if names_person(t.replace("_", " "), name) and _usable(u, t)]
                self.commons[name].sort(key=lambda hit: bool(re.search(
                    r"\bvs\.?\b|\bversus\b| & | and |\bwith\b", hit[1].replace("_", " "), re.I)))
                print(f"Commons for {name!r}: {len(self.commons[name])} photos")
            for q in dict.fromkeys([f"{name} {query}".strip(), f"{name} wrestler", name]):
                hits = bing(q)
                if not any(names_person(t, name) for _, t in hits):
                    if hits:
                        print(f"  Bing's first titles: {[t[:70] for _, t in hits[:3]]}")
                    hits = hits + duckduckgo(q)
                    if not any(names_person(t, name) for _, t in hits):
                        print(f"  Second search's first titles: {[t[:70] for _, t in hits[-3:]]}")
                print(f"Search {q!r}: {len(hits)} results, "
                      f"{sum(names_person(t, name) for _, t in hits)} name {name}")
                hits = [(u, t) for u, t in hits if names_person(t, name) and _usable(u, t)]
                # Photos of two people ("X vs Y", "X and Y") may show the other one, so they go last.
                hits.sort(key=lambda hit: bool(re.search(r"\bvs\.?\b|\bversus\b| & | and |\bwith\b", hit[1], re.I)))
                found += hits
                if len(found) >= 30:
                    break
            found += self.commons[name]
            self.cache[key] = found
        return self.cache[key]

    def _more(self, name):
        """One more search for the person, for when every candidate so far was used or was a near copy."""
        tried = self.extra.get(name, 0)
        if tried >= len(EXTRA_QUERIES):
            return []
        self.extra[name] = tried + 1
        q = f"{name} {EXTRA_QUERIES[tried]}"
        hits = bing(q)
        if not any(names_person(t, name) for _, t in hits):
            hits = hits + duckduckgo(q)
        hits = [(u, t) for u, t in hits if names_person(t, name) and _usable(u, t)]
        print(f"Extra search {q!r}: {len(hits)} usable")
        return hits

    def _near_copy(self, path):
        """True when the photo is the same picture as one already picked (resized, recropped or recompressed)."""
        try:
            mark = look(path)
        except OSError:
            return True
        face = faces.main_face(path)
        for other_mark, other_face in self.shown:
            if lookalike(mark, other_mark) or faces.same_shot(face, other_face):
                return True
        self._pending = (mark, face)
        return False

    def photo_for(self, wanted, index, reuse=False):
        if not wanted:
            return self.last
        name, _, query = (part.strip() for part in wanted.partition("|"))
        if reuse and wanted in self.best:
            return self.best[wanted]
        path = self.workdir / f"photo_{index}.jpg"
        candidates = list(self._candidates(name, query))
        while True:
            path_found = self._try(candidates, name, wanted, index, path)
            if path_found:
                return path_found
            more = self._more(name)
            if not more:
                break
            candidates = more
        return self._reuse(name, wanted)

    def _try(self, candidates, name, wanted, index, path, tries=0):
        for url, title in candidates:
            if (url in self.used_urls or picture_id(url) in self.used_ids or batch(url) in self.used_batches
                    or tries >= 25):
                continue
            tries += 1
            self.used_urls.add(url)
            try:
                response = requests.get(url, headers=HEADERS, timeout=25)
                response.raise_for_status()
            except requests.RequestException:
                continue
            digest = hashlib.md5(response.content).hexdigest()
            if digest in self.used_hashes:
                continue
            path.write_bytes(response.content)
            try:
                from PIL import Image
                with Image.open(path) as img:
                    if min(img.size) < MIN_SIDE:
                        continue
            except OSError:
                continue
            if render.cv2 is not None and not render.has_face(path):
                continue
            if faces.crowded(path):
                print(f"  A poster or crowd, not a photo of {name}: {url[:90]}")
                continue
            if faces.shows(path, name) is False:
                print(f"  Not {name}: {url[:90]}")
                continue
            if self._near_copy(path):
                print(f"  Same photo as one already used: {url[:90]}")
                self.used_hashes.add(digest)
                continue
            self.shown.append(self._pending)
            self.used_ids.add(picture_id(url))
            if batch(url):
                self.used_batches.add(batch(url))
            self.used_hashes.add(digest)
            self.last = path
            self.best.setdefault(wanted, path)
            self.by_person.setdefault(name, []).append(path)
            print(f"Photo {index} for {name}: {url[:90]}")
            return path
        return None

    def _reuse(self, name, wanted):
        own = self.by_person.get(name) or []
        if own:
            # Reuse this person's photos in turn, never the one just shown if there is another.
            choice = next((p for p in own if p != self.last), own[0])
            own.remove(choice)
            own.append(choice)
            print(f"No new web photo for {wanted!r}, reusing another photo of {name}.")
            self.last = choice
            return choice
        print(f"No new web photo for {wanted!r}, reusing the previous one.")
        return self.last

    def credit_line(self):
        return ""  # daily posts never name a source


if __name__ == "__main__":
    picker = WebPhotoPicker(Path("out/photos-test"))
    for wanted in sys.argv[1:]:
        found = {picker.photo_for(wanted, i) for i in range(6)}
        print(f"{wanted}: {len(found - {None})} distinct photos")
