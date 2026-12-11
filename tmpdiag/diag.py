import requests, cv2, numpy as np
from engine import webphotos, faces
faces.available()
for t in ("CM Punk (wrestler)", "CM Punk", "CM_Punk"):
    p = requests.get(f"https://en.wikipedia.org/api/rest_v1/page/summary/{t.replace(' ','_')}", headers=faces.WIKI_HEADERS, timeout=20)
    print(t, p.status_code, p.text[:600])
res = webphotos.news_sites("Cody Rhodes")
for u, t in res:
    if "doomsday" in u.lower():
        print("POSTER", u, "|", t)
        data = requests.get(u, headers=webphotos.HEADERS, timeout=25).content
        img = faces._read(data)
        h, w = img.shape[:2]
        f = faces._features(img)
        print("size", w, h, "faces", [round(a / (w*h) if max(h,w)<=1280 else a/((w*h)*(1280/max(h,w))**2), 4) for a, _ in f])
        ref = faces.reference("Cody Rhodes")
        print("scores", [round(float(faces._models[1].match(ref, x, cv2.FaceRecognizerSF_FR_COSINE)), 3) for _, x in f])
        open("poster.jpg", "wb").write(data)
for q in ("CM Punk looking frustrated", "CM Punk wrestler", "CM Punk"):
    hits = webphotos.bing(q)
    print(q, len(hits), [t[:60] for _, t in hits[:5]])
    print("  usable", [(u[:80]) for u, t in hits if webphotos.names_person(t, "CM Punk") and webphotos._usable(u, t)][:5])
    print("  naming but unusable", [(u[:80], t[:60]) for u, t in hits if webphotos.names_person(t, "CM Punk") and not webphotos._usable(u, t)][:8])
