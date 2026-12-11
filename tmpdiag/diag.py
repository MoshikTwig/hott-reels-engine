import requests
from engine import faces
for n in ("CM Punk", "Cody Rhodes", "MJF", "CM Punk"):
    r = requests.get(faces.COMMONS_API, headers=faces.WIKI_HEADERS, timeout=20, params={
            "action": "query", "format": "json", "generator": "search", "gsrnamespace": 6,
            "gsrsearch": f'"{n}" filetype:bitmap', "gsrlimit": 20, "prop": "imageinfo",
            "iiprop": "url|size", "iiurlwidth": 1280})
    print(n, r.status_code, r.text[:300])
    print(n, len(faces.commons_files(n)))
