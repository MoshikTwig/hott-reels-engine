import json, shutil
from pathlib import Path
from engine import faces, reel
faces.available()
print("REF", faces.reference("CM Punk") is not None)
print("COMMONS", [t[:60] for _, t in faces.commons_files("CM Punk")][:10])
script = json.loads(Path("examples/daily-2026-12-11-mjf.json").read_text())
found, distinct = reel.find_photos(script, Path("diag/work"))
print("DISTINCT", distinct)
out = Path("diag/out"); out.mkdir(parents=True, exist_ok=True)
for k, p in found.items():
    shutil.copy(p, out / f"{k}.jpg")
