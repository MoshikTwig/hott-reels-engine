"""Post photos and Reels to the Facebook Page and its linked Instagram account through Meta's Graph API.

Used when PUBLISH_VIA is "meta" (a repository variable); otherwise Make does the posting.
The token goes in a header, never in the URL, so it can't end up in an error message in this public repo's logs.
"""

import os
import time
from pathlib import Path

import requests

VERSION = "v27.0"
GRAPH = f"https://graph.facebook.com/{VERSION}"
UPLOAD = f"https://rupload.facebook.com/video-upload/{VERSION}"
RETRY_WAITS = [20, 60]  # seconds between tries of the same post within one run
TEMPORARY = {1, 2, 4, 17, 32, 341, 613}  # Meta error codes for "try again later" and rate limits


class MetaError(Exception):
    """Meta refused. `temporary` means trying again later can work."""

    def __init__(self, message, temporary=False, code=None):
        super().__init__(message)
        self.temporary = temporary
        self.code = code


class MetaUnsure(MetaError):
    """A publish call got no clear answer, so the post may or may not be live. Never blindly send it again."""


def direct():
    """Whether to post straight to Meta instead of through Make."""
    return os.environ.get("PUBLISH_VIA", "").strip().lower() == "meta"


def _request(method, url, publishes=False, **kwargs):
    """One call to Meta. `publishes`: this call makes something public, so an unclear answer is MetaUnsure."""
    where = f"{method} {url.split('.com/', 1)[-1]}"
    try:
        response = requests.request(method, url, timeout=kwargs.pop("timeout", 120), **kwargs)
    except requests.ConnectTimeout:  # never reached Meta
        raise MetaError(f"{where}: could not reach Meta", temporary=True) from None
    except requests.RequestException as error:
        kind = MetaUnsure if publishes else MetaError
        raise kind(f"{where}: no answer ({type(error).__name__})", temporary=True) from None
    try:
        data = response.json()
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    if response.ok and "error" not in data and data.get("success") is not False:
        return data
    error = data.get("error") or {}
    if not isinstance(error, dict):
        error = {"message": str(error)}
    message = error.get("error_user_msg") or error.get("message") or response.text[:300] or response.status_code
    code = error.get("code")
    temporary = response.status_code >= 500 or code in TEMPORARY or bool(error.get("is_transient"))
    unclear = response.status_code >= 500 or code in (1, 2)
    kind = MetaUnsure if publishes and unclear else MetaError
    raise kind(f"{where}: {message} (code {code})", temporary=temporary, code=code)


def _call(method, path, token, publishes=False, **kwargs):
    return _request(method, f"{GRAPH}/{path}", publishes, headers={"Authorization": f"Bearer {token}"}, **kwargs)


def page_token():
    token = os.environ.get("META_PAGE_TOKEN", "").strip()
    if not token:
        raise MetaError("META_PAGE_TOKEN is not set. Add it as a GitHub secret.")
    return token


def accounts(token):
    """The Page, the Instagram account linked to it (or None), and the Page's own token.

    META_PAGE_TOKEN may be a Page token or the token of a system user (or person) who manages the Page. The second
    kind is exchanged for the Page's token here. When it manages several Pages, META_PAGE_ID says which one.
    """
    fields = "id,name,instagram_business_account{id,username}"
    try:
        page = _call("GET", "me", token, params={"fields": fields})
        return page, page.get("instagram_business_account"), token
    except MetaError as error:
        if error.temporary or error.code == 190:  # 190: the token itself is no good
            raise
    pages = _call("GET", "me/accounts", token, params={"fields": f"{fields},access_token", "limit": 100}).get("data", [])
    wanted = os.environ.get("META_PAGE_ID", "").strip()
    if wanted:
        pages = [page for page in pages if page["id"] == wanted]
    if len(pages) != 1:
        raise MetaError(f"The token gives access to {len(pages)} matching Pages, and exactly 1 is needed. "
                        "Assign the Page to it, or set META_PAGE_ID.")
    page = pages[0]
    if not page.get("access_token"):
        raise MetaError(f"The token can see {page['name']} but isn't allowed to act as the Page.")
    page_token_ = page.pop("access_token")
    print(f"::add-mask::{page_token_}")  # keeps it out of GitHub's public logs, like a secret
    return page, page.get("instagram_business_account"), page_token_


NEEDED = ("pages_manage_posts", "pages_read_engagement", "instagram_basic", "instagram_content_publish")
WARN_DAYS = 14  # how long before the token runs out to start warning


def health(now=None):
    """(what will stop the posting or soon will, what the check saw). Posts nothing.

    A hiccup at Meta is not a problem with the token, so it is only noted. The token's own details come from
    debug_token, which not every token may ask for: then that part is noted as unknown and never raises an alarm.
    """
    now = now or time.time()
    problems, seen = [], []
    try:
        token = page_token()
        for pause in [*RETRY_WAITS, None]:
            try:
                page, instagram, _ = accounts(token)
                break
            except MetaError as error:
                if not error.temporary or pause is None:
                    raise
                time.sleep(pause)
    except MetaError as error:
        (seen if error.temporary else problems).append(f"Meta connection: {error}")
        return problems, seen
    seen.append(f"Page: {page['name']}")
    if instagram:
        seen.append(f"Instagram: @{instagram['username']}")
    else:
        problems.append("No Instagram account is linked to the Page any more.")
    try:
        # A POST that asks for a GET keeps the token out of the URL.
        info = _call("POST", "debug_token", token, data={"method": "get", "input_token": token}).get("data") or {}
    except MetaError as error:
        seen.append(f"Token details unknown ({error})")
        return problems, seen
    if info.get("is_valid") is False:
        problems.append("Meta says the token is no longer valid.")
    if info.get("scopes"):
        missing = [scope for scope in NEEDED if scope not in info["scopes"]]
        if missing:
            problems.append(f"The token lost these permissions: {', '.join(missing)}.")
        else:
            seen.append("Permissions: all there")
    for field, what in (("expires_at", "The token"), ("data_access_expires_at", "The token's data access")):
        end = info.get(field)
        if end is None:
            continue
        days = int((end - now) // 86400)
        if end and days < WARN_DAYS:
            problems.append(f"{what} runs out in {days} days." if days >= 0 else f"{what} has run out.")
        else:
            seen.append(f"{what}: {f'{days} days left' if end else 'never runs out'}")
    return problems, seen


def _confirm(look, tries=3, wait=20):
    """After an unclear publish: what `look` finds, None when it's really not there, or MetaUnsure if we can't tell."""
    answered = False
    for _ in range(tries):
        time.sleep(wait)
        try:
            found = look()
        except MetaError:
            answered = False
            continue
        if found:
            return found
        answered = True
    if not answered:
        raise MetaUnsure("Meta didn't say whether the post went live. Look at the Page before posting it again.")
    return None


def _publish(send, look):
    """Run `send`; when the answer is unclear, check with `look` whether the post is live."""
    try:
        return send()
    except MetaUnsure as error:
        found = _confirm(look)
        if found:
            return found
        raise MetaError(f"{error}; checked, and it is not live", temporary=True) from None


def _same(a, b):
    return bool(a) and " ".join(a.split()) == " ".join((b or "").split())


def _wait(check, minutes, every, what):
    """Call `check` until it returns True."""
    for _ in range(int(minutes * 60 / every)):
        if check():
            return
        time.sleep(every)
    raise MetaError(f"{what} was still being processed after {minutes} minutes", temporary=True)


# ---- Facebook Page

def _find_on_page(token, page_id, caption):
    for post in _call("GET", f"{page_id}/published_posts", token, params={"fields": "id,message", "limit": 10}).get("data", []):
        if _same(caption, post.get("message")):
            return post["id"]
    return None


def post_facebook(token, page_id, image_path, caption):
    """Publish the image with its caption on the Page. Returns the post id."""
    image = Path(image_path)

    def send():
        data = _call("POST", f"{page_id}/photos", token, publishes=True,
                     data={"caption": caption, "published": "true"}, files={"source": (image.name, image.read_bytes())})
        return data.get("post_id") or data["id"]

    return _publish(send, lambda: _find_on_page(token, page_id, caption))


def _reel_status(token, video_id):
    return _call("GET", video_id, token, params={"fields": "status"}).get("status") or {}


def _reel_failure(status):
    for phase in ("uploading_phase", "processing_phase", "publishing_phase"):
        error = (status.get(phase) or {}).get("error")
        if error:
            return error.get("message", str(error)) if isinstance(error, dict) else str(error)
    return f"video status: {status.get('video_status')}"


def _reel_live(token, video_id):
    """The id once the Reel is published, None while it isn't. Raises when Facebook rejected the video."""
    status = _reel_status(token, video_id)
    if status.get("video_status") in ("error", "expired", "upload_failed"):
        raise MetaError(f"Facebook could not publish the Reel: {_reel_failure(status)}")
    phase = status.get("publishing_phase") or {}
    return video_id if phase.get("publish_status") == "published" else None


def post_facebook_reel(token, page_id, video_path, caption):
    """Upload the video and publish it as a Page Reel. Returns the video id once Facebook shows it as published."""
    video = Path(video_path).read_bytes()
    video_id = _call("POST", f"{page_id}/video_reels", token, data={"upload_phase": "start"})["video_id"]
    _request("POST", f"{UPLOAD}/{video_id}", timeout=300, data=video, headers={
        "Authorization": f"OAuth {token}", "offset": "0", "file_size": str(len(video)),
        "Content-Type": "application/octet-stream"})
    unclear = None
    try:
        _call("POST", f"{page_id}/video_reels", token, publishes=True, data={
            "upload_phase": "finish", "video_id": video_id, "video_state": "PUBLISHED", "description": caption})
    except MetaUnsure as error:
        unclear = error
    # Facebook accepts the publish before it has processed the video, so only its status says that it is live.
    # From here on the Reel can still appear by itself, so running out of time is "unsure", never "send it again".
    for _ in range(40):
        try:
            if _reel_live(token, video_id):
                return video_id
        except MetaError as error:
            if not error.temporary:
                raise
        time.sleep(15)
    raise MetaUnsure(str(unclear) if unclear else "Facebook took the Reel but hasn't shown it as published yet")


# ---- Instagram

def _find_on_instagram(token, ig_id, caption):
    for media in _call("GET", f"{ig_id}/media", token, params={"fields": "id,caption", "limit": 10}).get("data", []):
        if _same(caption, media.get("caption")):
            return media["id"]
    return None


def _instagram(token, ig_id, caption, fields, minutes):
    container = _call("POST", f"{ig_id}/media", token, data={"caption": caption, **fields})["id"]

    def ready():
        info = _call("GET", container, token, params={"fields": "status_code,status"})
        if info.get("status_code") in ("ERROR", "EXPIRED"):
            raise MetaError(f"Instagram could not process it: {info.get('status') or info['status_code']}", temporary=True)
        return info.get("status_code") == "FINISHED"

    _wait(ready, minutes, 10, "Instagram media")
    return _publish(
        lambda: _call("POST", f"{ig_id}/media_publish", token, publishes=True, data={"creation_id": container})["id"],
        lambda: _find_on_instagram(token, ig_id, caption))


def post_instagram(token, ig_id, image_url, caption):
    return _instagram(token, ig_id, caption, {"image_url": image_url}, 3)


def post_instagram_reel(token, ig_id, video_url, caption):
    return _instagram(token, ig_id, caption, {"media_type": "REELS", "video_url": video_url}, 8)


def _instagram_link(token, media_id):
    try:
        return _call("GET", media_id, token, params={"fields": "permalink"}).get("permalink")
    except MetaError:  # the post is live; a missing link must not look like a failure
        return None


# ---- Both places

def deliver(record, caption, *, image=None, image_url=None, video=None, video_url=None):
    """Post to Facebook and Instagram, each on its own, and note the result in `record`.

    A place that already has its post (from an earlier try) is skipped, so calling this again never posts twice.
    Sets facebook_post / instagram_post, facebook_link / instagram_link, `unsure` (places to look at by hand) and
    `errors`. Returns True when nothing is left to try.
    """
    record["errors"] = []
    unsure = record.setdefault("unsure", [])
    try:
        page, instagram, token = accounts(page_token())
    except MetaError as error:
        record["errors"].append(f"Meta connection: {error}")
        return False

    if video:
        jobs = {"facebook": lambda: post_facebook_reel(token, page["id"], video, caption),
                "instagram": lambda: post_instagram_reel(token, instagram["id"], video_url, caption)}
    else:
        jobs = {"facebook": lambda: post_facebook(token, page["id"], image, caption),
                "instagram": lambda: post_instagram(token, instagram["id"], image_url, caption)}
    if not instagram:
        jobs.pop("instagram")
        record["errors"].append("Instagram: no account is linked to this Page")

    left = False
    for place, send in jobs.items():
        if record.get(f"{place}_post") or place in unsure:
            continue
        for pause in [*RETRY_WAITS, None]:
            try:
                record[f"{place}_post"] = send()
            except MetaUnsure as error:
                unsure.append(place)
                record["errors"].append(f"{place.capitalize()}: not sure it went live, please look. {error}")
            except MetaError as error:
                if error.temporary and pause is not None:
                    print(f"{place}: {error}. Trying again in {pause}s.")
                    time.sleep(pause)
                    continue
                left = True
                record["errors"].append(f"{place.capitalize()}: {error}")
            break
        post_id = record.get(f"{place}_post")
        if post_id and place == "facebook":
            record["facebook_link"] = f"https://www.facebook.com/{'reel/' if video else ''}{post_id}"
        elif post_id:
            record["instagram_link"] = _instagram_link(token, post_id)
    return not left


def report(record):
    """Lines for Telegram: where it is live, with links, then what went wrong."""
    lines = []
    for place in ("facebook", "instagram"):
        if record.get(f"{place}_post"):
            lines.append(f"Live on {place.capitalize()}: {record.get(f'{place}_link') or 'no link'}")
    return lines + record.get("errors", [])
