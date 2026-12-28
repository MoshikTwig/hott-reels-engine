"""Check that a photo really shows a given person, by comparing faces with the photo on their Wikipedia page.

News sites often put a different wrestler's photo on a story (the opponent, or a stock picture), and image
search titles can lie the same way. A photo only counts when its main face matches the person's reference face.
Uses OpenCV's free YuNet (find faces) and SFace (compare faces) models, downloaded once into assets/models/.
"""

import os
import re
import time
from pathlib import Path
from urllib.parse import unquote

import requests

try:
    import cv2
    import numpy as np
except ImportError:  # pragma: no cover
    cv2 = None

MODELS = Path(__file__).resolve().parent.parent / "assets" / "models"
ZOO = "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models"
DETECTOR = ("face_detection_yunet_2023mar.onnx", f"{ZOO}/face_detection_yunet/face_detection_yunet_2023mar.onnx")
RECOGNIZER = ("face_recognition_sface_2021dec.onnx", f"{ZOO}/face_recognition_sface/face_recognition_sface_2021dec.onnx")
SAME_PERSON = 0.40  # SFace's own cut-off is 0.363; a little stricter, a wrong face is worse than a missing one
WIKI_HEADERS = {"User-Agent": "HeadOfTheTableTalkReels/1.0 (github.com/MoshikTwig/hott-reels-engine)"}

_models = None
_references = {}


def _model(name, url):
    path = MODELS / name
    if not path.exists() or path.stat().st_size < 10000:
        MODELS.mkdir(parents=True, exist_ok=True)
        response = requests.get(url, timeout=120)
        response.raise_for_status()
        path.write_bytes(response.content)
    return str(path)


def available():
    """True when the face models could be loaded."""
    global _models
    if _models is None:
        _models = False
        if cv2 is not None and hasattr(cv2, "FaceRecognizerSF"):
            try:
                detector = cv2.FaceDetectorYN.create(_model(*DETECTOR), "", (320, 320), 0.8)
                recognizer = cv2.FaceRecognizerSF.create(_model(*RECOGNIZER), "")
                _models = (detector, recognizer)
            except (requests.RequestException, cv2.error, OSError) as error:
                print(f"Face check unavailable: {error}")
    return bool(_models)


def _features(image):
    """Each face in the picture as (area, feature), biggest first."""
    detector, recognizer = _models
    height, width = image.shape[:2]
    scale = min(1.0, 1280 / max(height, width))
    if scale < 1:
        image = cv2.resize(image, (int(width * scale), int(height * scale)))
    detector.setInputSize((image.shape[1], image.shape[0]))
    _, faces = detector.detect(image)
    found = []
    for face in faces if faces is not None else []:
        aligned = recognizer.alignCrop(image, face)
        found.append((float(face[2] * face[3]), recognizer.feature(aligned)))
    return sorted(found, key=lambda item: -item[0])


def _read(data):
    return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)


COMMONS_API = "https://commons.wikimedia.org/w/api.php"


def _commons_by_file_name(name, limit):
    """Commons photos whose file name starts with the name. A plain list, so it also answers while search is down."""
    try:
        data = requests.get(COMMONS_API, headers=WIKI_HEADERS, timeout=20, params={
            "action": "query", "format": "json", "generator": "allimages", "gaiprefix": name.replace(" ", "_"),
            "gailimit": limit, "prop": "imageinfo", "iiprop": "url|size", "iiurlwidth": 1280}).json()
    except (requests.RequestException, ValueError) as error:
        print(f"  Commons file list for {name!r} failed: {str(error)[:80]}")
        return {}
    pages = (data.get("query") or {}).get("pages") or {}
    print(f"  Commons file list for {name!r}: {len(pages)} files")
    return pages


def commons_files(name, limit=20):
    """Freely licensed photos on Wikimedia Commons whose file name or description names the person,
    as (image url, title). Commons answers reliably, unlike the image search engines."""
    pages = None
    for wait in (0, 4, 10):  # Wikimedia sometimes answers "too many requests" right after photo downloads
        time.sleep(wait)
        try:
            page = requests.get(COMMONS_API, headers=WIKI_HEADERS, timeout=20, params={
                "action": "query", "format": "json", "generator": "search", "gsrnamespace": 6,
                "gsrsearch": f'"{name}" filetype:bitmap', "gsrlimit": limit, "prop": "imageinfo",
                "iiprop": "url|size", "iiurlwidth": 1280})
            data = page.json()
        except (requests.RequestException, ValueError) as error:
            print(f"  Commons search for {name!r} failed: {str(error)[:80]}")
            continue
        if "error" in data:
            print(f"  Commons search for {name!r} failed: {str(data['error'])[:80]}")
            continue
        pages = (data.get("query") or {}).get("pages") or {}
        if not pages:
            print(f"  Commons search for {name!r}: no files ({str(data)[:120]})")
        break
    if pages is None:
        pages = _commons_by_file_name(name, limit)
    found = []
    for info in sorted(pages.values(), key=lambda p: p.get("index", 0)):
        image = (info.get("imageinfo") or [{}])[0]
        # Wikimedia adds "?utm_content=thumbnail" and the like, which the photo checks would read as a thumbnail.
        url = (image.get("thumburl") or image.get("url") or "").split("?")[0]
        if url and min(image.get("width", 0), image.get("height", 0)) >= 500:
            found.append((url, f"{info.get('title', '')} https://commons.wikimedia.org"))
    return found


def _one_face(source, strict):
    """The biggest face's feature in the photo, or None. `strict` (a Commons photo, not the Wikipedia one)
    asks for one clear face, so a group photo never becomes someone's reference."""
    image = _read(requests.get(source, headers=WIKI_HEADERS, timeout=30).content)
    faces = _features(image) if image is not None else []
    if faces and (not strict or len(faces) == 1 or faces[1][0] < 0.25 * faces[0][0]):
        return faces[0][1]
    return None


def reference(name):
    """The person's face from their Wikipedia photo, or None. When no face can be read from that photo
    (sunglasses, a far-away shot), a Commons photo named after them that shows one clear face is used.
    The Wikipedia photo only counts when its file name names the person: on 2026-12-28 Liv Morgan's page led with
    a wrestling photo from 1938, and every real photo of her was refused."""
    if name in _references:
        return _references[name]
    _references[name] = None
    if not available():
        return None
    for title in (f"{name} (wrestler)", name):
        try:
            page = requests.get(f"https://en.wikipedia.org/api/rest_v1/page/summary/{title.replace(' ', '_')}",
                                headers=WIKI_HEADERS, timeout=20)
            info = page.json() if page.ok else {}
            if info.get("type") != "standard" or "wrestl" not in (info.get("description", "") + info.get("extract", "")).lower():
                continue
            from engine.webphotos import names_person  # here, because webphotos imports this module
            wiki = [(info.get(key) or {}).get("source") for key in ("originalimage", "thumbnail")]
            # A ring name like "MJF" can have its photo under the full name, which the page's first lines give.
            full = re.match(r"[^(,]+", info.get("extract", "")).group(0) if info.get("extract") else ""
            named = [s for s in wiki if s and any(names_person(unquote(s).replace("_", " "), n)
                                                  for n in (name, info.get("title", "").partition(" (")[0], full))]
            if any(wiki) and not named:
                print(f"Wikipedia's photo for {name} isn't named after them, not used: {wiki[0] or wiki[1]}"[:160])
            sources = list(named)
            sources += [url for url, file in commons_files(name, 10) if names_person(file.replace("_", " "), name)
                        and not re.search(r"\bvs\.?\b| and | & |\bwith\b", file.replace("_", " "), re.I)][:5]
            for source in dict.fromkeys(s for s in sources if s):
                try:
                    face = _one_face(source, strict=source not in wiki)
                except (requests.RequestException, cv2.error):
                    continue
                if face is not None:
                    _references[name] = face
                    print(f"Reference face for {name}: {source[:90]}")
                    return face
        except (requests.RequestException, ValueError, cv2.error):
            continue
    print(f"No reference face for {name}.")
    return None


SECOND_FACE = 0.6  # another face this big next to the person's: the Reel's crop may land on that one instead
SAME_SHOT = 0.80  # two photos whose main faces match this closely are the same picture, cropped or resized


def main_face(path):
    """The feature of the biggest face in the photo, or None."""
    if not available():
        return None
    image = cv2.imread(str(path))
    faces = _features(image) if image is not None else []
    return faces[0][1] if faces else None


def same_shot(a, b):
    """True when two main-face features come from the same picture (a different crop or size of it).
    Different photos of one person score about 0.4 to 0.7; the same photo again scores well above 0.8."""
    if a is None or b is None or not available():
        return False
    return _models[1].match(a, b, cv2.FaceRecognizerSF_FR_COSINE) >= SAME_SHOT


CROWD_FACES = 4  # this many faces, all of them small: a poster, a show graphic or a crowd, not a photo of someone
SMALL_FACE = 0.02  # the biggest face covers less than this share of the picture


def crowded(path):
    """True when the picture has many faces and none of them is big: event posters and collages look like this
    (the Worlds Collide graphic of 2026-12-11 had 7 faces, the biggest one under 1% of the picture)."""
    if not available():
        return False
    image = cv2.imread(str(path))
    if image is None:
        return False
    faces = _features(image)
    if len(faces) < CROWD_FACES:
        return False
    height, width = image.shape[:2]
    scale = min(1.0, 1280 / max(height, width))
    return faces[0][0] / (width * height * scale * scale) < SMALL_FACE


def shows(path, name):
    """True when the biggest face in the photo is the person and nobody else's face is nearly as big.
    None when there is nothing to compare with."""
    ref = reference(name)
    if ref is None:
        return None
    _, recognizer = _models
    image = cv2.imread(str(path))
    faces = _features(image) if image is not None else []
    if not faces:
        return False
    if len(faces) > 1 and faces[1][0] >= SECOND_FACE * faces[0][0]:
        return False
    score = recognizer.match(ref, faces[0][1], cv2.FaceRecognizerSF_FR_COSINE)
    return score >= SAME_PERSON


if __name__ == "__main__" and os.environ.get("FACES_TEST"):
    import sys
    print(shows(sys.argv[1], sys.argv[2]))
