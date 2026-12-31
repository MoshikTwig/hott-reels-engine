"""Build each segment from a real photo, branded overlays and word-by-word captions, then assemble the Reel."""

import math
import re
import subprocess
from pathlib import Path

try:  # face finding is optional: without OpenCV photos are simply centered
    import cv2
    import numpy as np
    _FACES = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
except Exception:  # noqa: BLE001
    cv2 = None

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

ROOT = Path(__file__).resolve().parent.parent
LOGO = ROOT / "assets" / "logo.png"
FONT_DIR = ROOT / "assets" / "fonts"
FONT_CANDIDATES = [
    ROOT / "assets" / "fonts" / "ArchivoBlack-Regular.ttf",  # heavy, wide and easy to read on phones
    ROOT / "assets" / "fonts" / "Anton-Regular.ttf",
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
]
PAD_SECONDS = 0.3
CAPTION_FONT = "Archivo Black" if (FONT_DIR / "ArchivoBlack-Regular.ttf").exists() else "Anton"
MONO_CANDIDATES = [
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"),
]


def _font(size):
    for path in FONT_CANDIDATES:
        if path.exists():
            return ImageFont.truetype(str(path), size)
    return ImageFont.load_default(size)


def _hex(color):
    color = color.lstrip("#")
    return tuple(int(color[i:i + 2], 16) for i in (0, 2, 4))


def _wrap(draw, text, font, max_width):
    lines, line = [], ""
    for word in text.split():
        trial = f"{line} {word}".strip()
        if draw.textlength(trial, font=font) <= max_width or not line:
            line = trial
        else:
            lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines


def _fit(draw, text, max_width, max_lines, start, smallest):
    size = start
    while size > smallest:
        font = _font(size)
        lines = _wrap(draw, text, font, max_width)
        if len(lines) <= max_lines and all(draw.textlength(l, font=font) <= max_width for l in lines):
            return font, lines
        size -= 6
    font = _font(smallest)
    return font, _wrap(draw, text, font, max_width)


def _centered(draw, lines, font, y, fill, gap=1.12):
    height = font.size * gap
    for i, line in enumerate(lines):
        width = draw.textlength(line, font=font)
        draw.text(((draw.im.size[0] - width) / 2, y + i * height), line, font=font, fill=fill)
    return y + len(lines) * height


def background(width, height, brand):
    """Near-black canvas with a soft gold glow, used when no photo is found."""
    black, gold = _hex(brand["black"]), _hex(brand["gold"])
    base = Image.new("RGB", (width, height), black)
    glow = Image.new("L", (width, height), 0)
    ImageDraw.Draw(glow).ellipse((-width * 0.3, height * 0.18, width * 1.3, height * 0.72), fill=60)
    glow = glow.filter(ImageFilter.GaussianBlur(220))
    return Image.composite(Image.new("RGB", (width, height), gold), base, glow)


def face_center(img):
    """Where the biggest face is, as (x, y) fractions of the photo. None when no face is found."""
    if cv2 is None:
        return None
    small = img.copy()
    small.thumbnail((900, 900))
    gray = cv2.cvtColor(np.asarray(small), cv2.COLOR_RGB2GRAY)
    faces = _FACES.detectMultiScale(gray, 1.1, 6, minSize=(70, 70))
    if len(faces) == 0:
        return None
    x, y, w, h = max(faces, key=lambda f: f[2] * f[3])
    return (x + w / 2) / small.width, (y + h / 2) / small.height, w / small.width


def has_face(path):
    try:
        return face_center(ImageOps.exif_transpose(Image.open(path)).convert("RGB")) is not None
    except OSError:
        return False


def _cover(img, width, height, focus_y=0.35, face=None):
    """Scale to fill the frame and crop. With a face, the crop is built around it;
    otherwise it keeps the upper part where faces usually are."""
    scale = max(width / img.width, height / img.height)
    img = img.resize((round(img.width * scale), round(img.height * scale)), Image.LANCZOS)
    if face:
        left = int(max(0, min(img.width - width, face[0] * img.width - width / 2)))
        top = int(max(0, min(img.height - height, face[1] * img.height - height * 0.33)))
    else:
        left = (img.width - width) // 2
        top = int(max(0, min(img.height - height, img.height * focus_y - height * focus_y)))
    return img.crop((left, top, left + width, top + height))


def _vignette(img, strength=120):
    """Darker corners pull the eye to the person in the middle."""
    W, H = img.size
    mask = Image.new("L", (64, 64), 0)
    px = mask.load()
    for y in range(64):
        for x in range(64):
            d = (((x - 31.5) / 31.5) ** 2 + ((y - 31.5) / 31.5) ** 2) ** 0.5
            px[x, y] = int(strength * max(0, min(1, (d - 0.55) / 0.85)))
    mask = mask.resize((W, H), Image.BICUBIC)
    return Image.composite(Image.new("RGB", (W, H), (0, 0, 0)), img, mask)


def photo_canvas(photo, width, height, bg):
    """A full-screen photo. Landscape shots sit large over a blurred copy of themselves."""
    if photo is None:
        return bg.copy()
    img = ImageOps.exif_transpose(Image.open(photo)).convert("RGB")
    face = face_center(img)
    if face:
        # A small face in a wide crowd or ring shot: crop in close so the wrestler fills the screen.
        crop_w = min(img.width, max(420, face[2] * img.width / 0.28))
        crop_h = min(img.height, crop_w * height / width)
        crop_w = crop_h * width / height
        if crop_w < img.width * 0.8:
            cx, cy = face[0] * img.width, face[1] * img.height
            left = max(0, min(img.width - crop_w, cx - crop_w / 2))
            top = max(0, min(img.height - crop_h, cy - crop_h * 0.33))
            img = img.crop((int(left), int(top), int(left + crop_w), int(top + crop_h)))
            face = face_center(img) or (0.5, 0.33, 0.28)
    # A wide photo can still fill the screen when we know where the face is and the slice is sharp enough.
    sharp_slice = img.height * width / height >= min(width, 480)
    if img.height / img.width >= 1.15 or (face and sharp_slice):
        canvas = _cover(img, width, height, face=face)
    else:
        canvas = _cover(img, width, height).filter(ImageFilter.GaussianBlur(40))
        canvas = ImageEnhance.Brightness(canvas).enhance(0.45)
        fg_width = int(width * 1.3)
        fg = img.resize((fg_width, int(img.height * fg_width / img.width)), Image.LANCZOS)
        fg = fg.crop(((fg_width - width) // 2, 0, (fg_width - width) // 2 + width, fg.height))
        canvas.paste(fg, (0, int(height * 0.42 - fg.height / 2)))
    canvas = ImageEnhance.Contrast(canvas).enhance(1.12)
    return ImageEnhance.Color(canvas).enhance(1.08)


def vhs_look(img):
    """Make a photo look like an old VHS tape: soft, warm, faded, slightly misaligned colors and scanlines."""
    W, H = img.size
    soft = img.resize((W // 3, H // 3), Image.BILINEAR).resize((W, H), Image.BILINEAR)
    soft = ImageEnhance.Color(soft).enhance(0.55)
    soft = ImageEnhance.Contrast(soft).enhance(0.92)
    r, g, b = soft.split()
    r = r.point(lambda v: min(255, int(v * 1.08 + 14)))
    b = b.point(lambda v: int(v * 0.86))
    r = ImageChops.offset(r, 7, 0)
    b = ImageChops.offset(b, -5, 0)
    tape = Image.merge("RGB", (r, g, b))
    lines = Image.new("L", (W, H), 0)
    draw = ImageDraw.Draw(lines)
    for y in range(0, H, 4):
        draw.line((0, y, W, y), fill=70)
    return Image.composite(Image.new("RGB", (W, H), (0, 0, 0)), tape, lines)


def split_canvas(left, right, width, height, bg):
    """THEN on the left (VHS look), NOW on the right (crisp), for the era comparison format."""
    half = width // 2
    canvas = Image.new("RGB", (width, height))
    for i, photo in enumerate((left, right)):
        part = photo_canvas(photo, half, height, bg.crop((i * half, 0, (i + 1) * half, height)))
        canvas.paste(vhs_look(part) if i == 0 else part, (i * half, 0))
    return canvas


def _mono(size):
    for path in MONO_CANDIDATES:
        if path.exists():
            return ImageFont.truetype(str(path), size)
    return _font(size)


def _era_marks(layer, era, brand):
    """A VHS 'PLAY' readout on classic shots, a gold 'NOW' tag on modern ones."""
    draw = ImageDraw.Draw(layer)
    W = layer.width
    if era == "classic":
        font = _mono(58)
        text = "PLAY \u25b6"
        w = draw.textlength(text, font=font)
        draw.text((W - w - 56, 80), text, font=font, fill=(235, 235, 235), stroke_width=3, stroke_fill=(0, 0, 0))
    elif era == "modern":
        font = _font(60)
        w = draw.textlength("NOW", font=font)
        draw.rounded_rectangle((W - w - 96, 74, W - 48, 164), 12, fill=_hex(brand["gold"]))
        draw.text((W - w - 72, 82), "NOW", font=font, fill=_hex(brand["black"]))


def _split_labels(layer, brand):
    draw = ImageDraw.Draw(layer)
    W, H = layer.size
    draw.rectangle((W // 2 - 4, 0, W // 2 + 4, H), fill=_hex(brand["gold"]))
    then_font, now_font = _mono(84), _font(96)
    y = 210
    w = draw.textlength("THEN", font=then_font)
    draw.text((W // 4 - w / 2, y), "THEN", font=then_font, fill=(240, 240, 240), stroke_width=4, stroke_fill=(0, 0, 0))
    w = draw.textlength("NOW", font=now_font)
    draw.text((W * 3 // 4 - w / 2, y - 8), "NOW", font=now_font, fill=_hex(brand["gold"]),
              stroke_width=4, stroke_fill=(0, 0, 0))


def _shade(img, top=300, bottom_start=1050, strength=235):
    """Dark gradients at the top and bottom so text stays readable on any photo."""
    W, H = img.size
    mask = Image.new("L", (1, H), 0)
    for y in range(H):
        if y < top:
            mask.putpixel((0, y), int(strength * (1 - y / top) ** 1.4))
        elif y > bottom_start:
            mask.putpixel((0, y), int(strength * ((y - bottom_start) / (H - bottom_start)) ** 1.2))
    mask = mask.resize((W, H))
    return Image.composite(Image.new("RGB", (W, H), (8, 8, 8)), img, mask)


def _logo(width):
    logo = Image.open(LOGO).convert("RGBA")
    return logo.resize((width, int(logo.height * width / logo.width)), Image.LANCZOS)


def _chyron(img, text, bottom, brand):
    """The headline: black capitals on a gold bar, like a TV graphic, ending at `bottom`."""
    gold, black = _hex(brand["gold"]), _hex(brand["black"])
    draw = ImageDraw.Draw(img)
    font, lines = _fit(draw, text, img.width - 200, 2, 80, 50)
    line_h = font.size * 1.15
    y = bottom - len(lines) * (line_h + 14)
    for i, line in enumerate(lines):
        w = draw.textlength(line, font=font)
        x = (img.width - w) / 2
        top = y + i * (line_h + 14)
        draw.rectangle((x - 30, top - 10, x + w + 30, top + line_h + 6), fill=gold)
        draw.text((x, top), line, font=font, fill=black)
    return y + len(lines) * (line_h + 14)


def name_tag(name, width, height, brand):
    """A transparent full-screen layer with a small name plate, for a photo of someone other than the Reel's main
    person. It sits between the face and the captions, and doesn't zoom with the photo."""
    layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    font, lines = _fit(draw, name.upper(), width - 300, 1, 54, 36)
    w, top, bottom = draw.textlength(lines[0], font=font), 1084, 1166
    left = (width - w) / 2 - 36
    draw.rectangle((left, top, left + w + 72, bottom), fill=_hex(brand["black"]) + (225,))
    draw.rectangle((left, top, left + 12, bottom), fill=_hex(brand["gold"]) + (255,))
    draw.text((width / 2 + 6, (top + bottom) / 2), lines[0], font=font, fill=_hex(brand["white"]), anchor="mm")
    return layer


def _stamp(img, text, y, brand):
    gold, black, white = _hex(brand["gold"]), _hex(brand["black"]), _hex(brand["white"])
    font = _font(70)
    probe = ImageDraw.Draw(img)
    w = int(probe.textlength(text, font=font)) + 70
    h = 110
    tile = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(tile)
    if text == "CONFIRMED":
        d.rounded_rectangle((0, 0, w - 1, h - 1), 14, fill=gold)
        d.text((35, 12), text, font=font, fill=black)
    else:
        d.rounded_rectangle((0, 0, w - 1, h - 1), 14, fill=(20, 20, 20, 200), outline=white, width=6)
        d.text((35, 12), text, font=font, fill=white)
    tile = tile.rotate(6, expand=True, resample=Image.BICUBIC)
    img.paste(tile, ((img.width - tile.width) // 2, int(y)), tile)
    return y + tile.height


def _vote_buttons(layer, options, y, brand):
    """Two big numbered buttons, so answering takes one keystroke in the comments."""
    gold, black, white = _hex(brand["gold"]), _hex(brand["black"]), _hex(brand["white"])
    draw = ImageDraw.Draw(layer)
    W = layer.width
    box_w, box_h, gap = 440, 250, 40
    left = (W - 2 * box_w - gap) // 2
    for i, label in enumerate(options):
        x = left + i * (box_w + gap)
        fill, ink = ((20, 20, 20, 215), white) if i == 0 else (gold + (255,), black)
        draw.rounded_rectangle((x, y, x + box_w, y + box_h), 28, fill=fill, outline=white if i == 0 else gold, width=6)
        number = _font(120)
        w = draw.textlength(str(i + 1), font=number)
        draw.text((x + (box_w - w) / 2, y + 14), str(i + 1), font=number, fill=gold if i == 0 else black)
        font, lines = _fit(draw, label.upper(), box_w - 50, 1, 60, 34)
        w = draw.textlength(lines[0], font=font)
        draw.text((x + (box_w - w) / 2, y + box_h - font.size - 34), lines[0], font=font, fill=ink)
    return y + box_h


def pointer(base, brand):
    """The hook's attention grabber: a gold ring around the face and a big gold arrow pointing at it."""
    W, H = base.size
    face = face_center(base)
    cx, cy = (face[0] * W, face[1] * H) if face else (W * 0.5, H * 0.38)
    gold = _hex(brand["gold"])
    img = base.convert("RGBA")
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    r = 230
    for width, color in ((26, (0, 0, 0, 150)), (16, gold + (255,))):
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=color, width=width)
    # Arrow from the lower right, aimed at the ring.
    sx, sy = min(W - 90, cx + 420), min(H * 0.62, cy + 470)
    ang = math.atan2(cy - sy, cx - sx)
    tip = (cx - math.cos(ang) * (r + 30), cy - math.sin(ang) * (r + 30))
    head = 95
    left = (tip[0] - head * math.cos(ang - 0.5), tip[1] - head * math.sin(ang - 0.5))
    right = (tip[0] - head * math.cos(ang + 0.5), tip[1] - head * math.sin(ang + 0.5))
    neck = (tip[0] - head * 0.8 * math.cos(ang), tip[1] - head * 0.8 * math.sin(ang))
    for width, color in ((44, (0, 0, 0, 150)), (30, gold + (255,))):
        draw.line((sx, sy, *neck), fill=color, width=width)
    draw.polygon([tip, left, right], fill=gold + (255,), outline=(0, 0, 0, 150))
    return Image.alpha_composite(img, layer).convert("RGB")


def report_card(base, segment, brand):
    """Our own news card (instead of a screenshot of someone else's site): a gold-framed
    black card with a tag and the headline, the name in gold. No source is shown."""
    W, H = base.size
    gold, black, white = _hex(brand["gold"]), _hex(brand["black"]), _hex(brand["white"])
    img = ImageEnhance.Brightness(base.filter(ImageFilter.GaussianBlur(10))).enhance(0.5).convert("RGBA")
    card = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(card)
    left, right = 70, W - 70
    font, lines = _fit(draw, segment["headline"].upper(), right - left - 100, 5, 96, 60)
    line_h = font.size * 1.14
    top = 560
    bottom = top + 190 + len(lines) * line_h + 120
    draw.rounded_rectangle((left, top, right, bottom), 26, fill=black + (238,), outline=gold, width=8)
    tag = segment.get("tag", "REPORT")
    tag_font = _font(58)
    tw = draw.textlength(tag, font=tag_font)
    draw.rounded_rectangle((left + 50, top + 50, left + 50 + tw + 56, top + 140), 12, fill=gold)
    draw.text((left + 78, top + 60), tag, font=tag_font, fill=black)
    highlight = [w.upper() for w in (segment.get("highlight") or "").split()]
    y = top + 190
    for line in lines:
        x = left + 50
        for word in line.split():
            bare = re.sub("['\u2019]S$", "", word.strip(".,:!?\"")).strip("'\u2019")
            color = gold if bare in highlight else white
            draw.text((x, y), word, font=font, fill=color)
            x += draw.textlength(word + " ", font=font)
        y += line_h
    small = _font(40)
    draw.line((left + 50, bottom - 90, right - 50, bottom - 90), fill=gold, width=3)
    draw.text((left + 50, bottom - 72), "THE TABLE REPORT", font=small, fill=gold)
    return Image.alpha_composite(img, card).convert("RGB")


def draw_frame(segment, index, total, photo, bg, brand):
    """Return the photo layer (which slowly zooms) and a transparent graphics layer (which stays still)."""
    W, H = bg.size
    gold, white = _hex(brand["gold"]), _hex(brand["white"])
    last = index == total - 1
    quote = segment.get("style") == "quote"

    era = segment.get("era")
    if isinstance(photo, (list, tuple)):
        base = split_canvas(photo[0], photo[1], W, H, bg)
    else:
        base = photo_canvas(photo, W, H, bg)
        if era == "classic" and not last:
            base = vhs_look(base)
    if segment.get("style") == "report" and not last:
        base = report_card(base, segment, brand)
    elif segment.get("pointer") and not last:
        base = pointer(_vignette(base), brand)
    if last or quote:
        base = ImageEnhance.Brightness(base.filter(ImageFilter.GaussianBlur(14 if last else 6))).enhance(0.4)
    elif segment.get("style") != "report" and not segment.get("pointer"):
        base = _vignette(base)
    base = _shade(base)

    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    draw.rectangle((0, 0, W * (index + 1) / total, 12), fill=gold)

    if last:
        logo = _logo(360)
        layer.paste(logo, ((W - logo.width) // 2, 170), logo)
        font, lines = _fit(draw, segment["screen"], W - 160, 3, 140, 80)
        y = _centered(draw, lines, font, 170 + logo.height + 80, gold)
        vote = segment.get("vote")
        if vote and len(vote) == 2:
            y = _vote_buttons(layer, vote, y + 70, brand)
            _centered(draw, ["COMMENT 1 OR 2"], _font(64), y + 50, white)
        else:
            _centered(draw, ["COMMENT BELOW"], _font(64), y + 50, white)
        return base, layer

    logo = _logo(120)
    layer.paste(logo, (48, 56), logo)
    if isinstance(photo, (list, tuple)):
        _split_labels(layer, brand)
    else:
        _era_marks(layer, era, brand)

    if quote:
        font, lines = _fit(draw, f"\u201c{segment['screen']}\u201d", W - 140, 6, 120, 70)
        block = len(lines) * font.size * 1.12
        _centered(draw, lines, font, H * 0.45 - block / 2, white)
        return base, layer

    # Text sits low, under the faces, and above the app buttons at the very bottom.
    if segment.get("screen") and segment.get("style") != "report":
        _chyron(layer, segment["screen"], 1640, brand)
    if segment.get("stamp"):
        _stamp(layer, segment["stamp"], 330, brand)
    return base, layer


def _ass_time(seconds):
    cs = int(round(seconds * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def captions_ass(words, path, brand, max_words=2, y=1300):
    """Big word-by-word captions: groups of up to 2 words, the spoken word lit in gold and popping in."""
    r, g, b = _hex(brand["gold"])
    gold = f"&H00{b:02X}{g:02X}{r:02X}"
    groups, current = [], []
    for word in words:
        current.append(word)
        if len(current) == max_words or word[2].rstrip().endswith((".", ",", "?", "!")):
            groups.append(current)
            current = []
    if current:
        groups.append(current)
    timed = []
    for group in groups:
        for i, (start, end, _) in enumerate(group):
            text = " ".join(
                (f"{{\\c{gold}}}{w.upper()}{{\\c&H00FFFFFF&}}" if j == i else w.upper())
                for j, (_, _, w) in enumerate(group)
            )
            timed.append([start, end + 0.15, text])
    for current, following in zip(timed, timed[1:]):
        current[1] = following[0]
    events = [
        f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Pop,,0,0,0,,"
        f"{{\\pos(540,{y})\\fscx122\\fscy122\\t(0,110,\\fscx100\\fscy100)}}{text}"
        for start, end, text in timed
    ]
    path.write_text(
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\n\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, "
        "Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Pop,{CAPTION_FONT},96,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,0,0,0,0,100,100,1,0,1,"
        "8,4,5,60,60,0,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        + "\n".join(events) + "\n"
    )


def segment_video(base_path, layer_path, audio_path, seconds, out_path, fps, index=0, ass_path=None,
                  look=None, static_burst=False, tags=None):
    """`base_path` may be a list: the photos then cut one after another while the voice runs,
    so the picture changes every second or two. `tags` gives a name plate by the photo's place in that list."""
    bases = base_path if isinstance(base_path, (list, tuple)) else [base_path]
    total = int((seconds + PAD_SECONDS) * fps)
    lengths = [total // len(bases)] * len(bases)
    lengths[-1] += total - sum(lengths)
    inputs, chains = [], []
    for k, (path, frames) in enumerate(zip(bases, lengths)):
        inputs += ["-loop", "1", "-i", str(path)]
        n = index + k
        # Alternate a slow push in with a slow pull out so cuts feel alive. Every shot lands with a
        # quick snap zoom; long shots also punch in closer halfway so nothing sits still for long.
        z = "min(1+0.0012*on,1.12)" if n % 2 == 0 else "max(1.12-0.0012*on,1)"
        z += "+0.16*exp(-on/3)"
        if frames > fps * 3:
            z += f"+0.10*gte(on,{frames // 2})"
        chain = (
            f"[{k}:v]scale=2160:-1,zoompan=z='{z}':d={frames}"
            f":x='iw/2-(iw/zoom/2)':y='(ih-ih/zoom)*0.4':s=1080x1920:fps={fps},trim=end_frame={frames},setpts=PTS-STARTPTS"
        )
        flash = "0.45*exp(-t*16)" if n else "0"  # a white flash on every cut
        if look == "classic":
            chain += f",noise=alls=16:allf=t+u,eq=brightness='0.025*sin(t*37)+{flash}':eval=frame"
        elif n:
            chain += f",eq=brightness='{flash}':eval=frame"
        if static_burst and k == 0:
            chain += ",noise=alls=100:allf=t:enable='lt(t,0.25)'"
        chains.append(chain + f"[p{k}]")
    graph = ";".join(chains) + ";"
    graph += "".join(f"[p{k}]" for k in range(len(bases))) + f"concat=n={len(bases)}:v=1:a=0[photo];"
    L, A = len(bases), len(bases) + 1
    graph += f"[photo][{L}:v]overlay=0:0:format=auto"
    tag_inputs = []
    for n, (k, path) in enumerate(sorted((tags or {}).items())):
        start = sum(lengths[:k])
        tag_inputs += ["-loop", "1", "-i", str(path)]
        graph += (f"[t{n}];[t{n}][{A + 1 + n}:v]overlay=0:0:format=auto"
                  f":enable='gte(n,{start})*lt(n,{start + lengths[k]})'")
    if ass_path:
        graph += f",subtitles={ass_path}:fontsdir={FONT_DIR}"
    graph += "[v]"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", *inputs, "-loop", "1", "-i", str(layer_path),
         "-i", str(audio_path), *tag_inputs, "-filter_complex", graph, "-map", "[v]", "-map", f"{A}:a",
         "-af", f"apad=pad_dur={PAD_SECONDS}", "-t", f"{seconds + PAD_SECONDS:.2f}",
         "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-r", str(fps),
         "-maxrate", "4500k", "-bufsize", "9000k", "-g", str(fps * 2),
         "-c:a", "aac", "-ar", "44100", "-ac", "2", str(out_path)],
        check=True,
    )


def score_expression(cuts):
    """An original soundtrack made from pure maths, so no one can ever claim it:
    a dark minor pad, a steady pulse, a deep hit on every cut and a riser into the final question."""
    pad = ("0.05*(sin(2*PI*110*t)+sin(2*PI*130.81*t)+sin(2*PI*164.81*t)+0.6*sin(2*PI*220*t))"
           "*(0.65+0.35*sin(2*PI*0.15*t))+0.10*sin(2*PI*55*t)")
    kick = "0.30*sin(2*PI*(55*mod(t,0.6)+2.67*(1-exp(-30*mod(t,0.6)))))*exp(-7*mod(t,0.6))"
    tick = "0.035*(random(0)*2-1)*exp(-40*mod(t+0.3,0.6))"
    parts = [pad, kick, tick]
    for c in cuts:
        d = f"max(t-{c:.2f},0)"
        parts.append(
            f"gte(t,{c:.2f})*(0.55*sin(2*PI*(45*{d}+6*(1-exp(-20*{d}))))*exp(-3.5*{d})"
            f"+0.22*(random(1)*2-1)*exp(-25*{d}))"
        )
    if cuts:
        end = cuts[-1]
        parts.append(f"0.10*(random(2)*2-1)*pow(clip((t-{end - 1.5:.2f})/1.5,0,1),2)*lt(t,{end:.2f})")
    return "+".join(parts)


def assemble(segment_paths, out_path, music=None, music_volume=0.12, cuts=None):
    workdir = Path(out_path).parent
    listing = workdir / "segments.txt"
    listing.write_text("".join(f"file '{Path(p).name}'\n" for p in segment_paths))
    joined = workdir / "joined.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(listing),
         "-c", "copy", str(joined)],
        check=True,
    )
    if not music and cuts is not None:
        # No music file: lay the engine's own score under the voice, ducked whenever he speaks.
        total = float(subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(joined)],
            capture_output=True, text=True, check=True).stdout.strip())
        graph = (
            f"aevalsrc='{score_expression(cuts)}':s=44100:d={total:.2f},lowpass=f=9000,"
            f"afade=t=out:st={max(total - 0.8, 0):.2f}:d=0.8[m];"
            "[0:a]volume=1.5,asplit[v1][v2];"
            "[m][v2]sidechaincompress=threshold=0.03:ratio=5:attack=15:release=350[duck];"
            "[v1][duck]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[a]"
        )
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(joined), "-filter_complex", graph,
             "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-ar", "44100", "-ac", "2",
             "-b:a", "128k", "-movflags", "+faststart", str(out_path)],
            check=True,
        )
        joined.unlink()
        return
    if not music:
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(joined), "-c", "copy", "-movflags", "+faststart",
                        str(out_path)], check=True)
        joined.unlink()
        return
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(joined), "-stream_loop", "-1", "-i", str(music),
         "-filter_complex",
         f"[1:a]volume={music_volume}[m];[0:a][m]amix=inputs=2:duration=first:dropout_transition=0[a]",
         "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-shortest", str(out_path)],
        check=True,
    )
    joined.unlink()
