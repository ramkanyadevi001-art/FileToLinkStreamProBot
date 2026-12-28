"""
Turns indexed channel media into folders. Pure functions: nothing here is stored,
so changing a rule or a manual folder takes effect on the next build.

Order inside a folder is always the channel's order (message id). PART numbers are
only read to label items and to flag things a person should look at.
"""
import re
import unicodedata

UNSORTED = "अन्य"

# \b does not work next to Devanagari vowel signs, so the markers avoid it
_PART = re.compile(r"(?<![A-Za-z])(?:part|pt|lecture|lec|class|episode|ep|पार्ट|भाग|लेक्चर)"
                   r"\s*[-–—_.:#()\[\]]*\s*(\d{1,4})", re.IGNORECASE)
_NOISE = re.compile(r"https?://\S+|t\.me/\S+|@\w+|[*`~]|__|[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]")
_LEADING_NUMBER = re.compile(r"^\s*\d{1,4}\s*[.)\]:-]\s*")
_FILLER = re.compile(r"(?<![A-Za-z])(?:pdf|notes?|video|full)(?![A-Za-z])|नोट्स|वीडियो|पीडीएफ", re.IGNORECASE)
_TRAILING_NUMBER = re.compile(r"(?:^|\s)[-–—#]?\s*(\d{1,3})\s*$")
_JUNK = re.compile(r"^(?:(?:vid|img|doc|file|document|movie|wa|screen ?recording)?[\s\d._()-]*"
                   r"|(?:vid|img)[\s_-]?\d.*)$", re.IGNORECASE)
_EXTENSION = re.compile(r"\.(mp4|mkv|webm|mov|avi|m4v|flv|3gp|ts|pdf)$", re.IGNORECASE)
_EDGES = " \t-–—|:.,_()[]{}#/\\="


def folder_key(name: str) -> str:
    """Spelling-insensitive identity, so "संधि-विच्छेद" and "संधि विच्छेद" are one folder."""
    text = unicodedata.normalize("NFC", name).casefold()
    return re.sub(r"[\s\-–—_.|:,]+", " ", text).strip()


def _clean(line: str) -> str:
    line = _EXTENSION.sub("", line.strip())
    line = _NOISE.sub(" ", line).replace("_", " ")
    return re.sub(r"\s+", " ", _LEADING_NUMBER.sub("", line)).strip(_EDGES)


def parse_title(line: str):
    """(subject or None, part number or None) from one caption line or filename."""
    text = _clean(line)
    match = _PART.search(text)
    part = int(match.group(1)) if match else None
    if match:
        subject = text[:match.start()].strip(_EDGES) or text[match.end():]
    else:
        subject = text
    subject = re.split(r"\s+[|\-–—]\s+|\s*\|\s*|:\s", subject.strip(_EDGES))[0]
    subject = re.sub(r"\s+", " ", _FILLER.sub(" ", subject)).strip(_EDGES)
    if part is None:
        number = _TRAILING_NUMBER.search(subject)
        if number:
            part = int(number.group(1))
            subject = subject[:number.start()].strip(_EDGES)
    if len(subject) < 2 or len(subject) > 80 or _JUNK.match(subject):
        subject = None
    return subject, part


def first_line(text: str) -> str:
    return next((line.strip() for line in (text or "").splitlines() if _clean(line)), "")


def classify(item: dict, rules: list, album_caption: str = ""):
    """(folder or None, part, title) for one indexed item."""
    caption = first_line(item.get("caption")) or first_line(album_caption)
    name = item.get("filename") or ""
    own_caption = first_line(item.get("caption"))
    title = _clean(own_caption) or _clean(name) or f"#{item['message_id']}"

    subject_c, part_c = parse_title(caption) if caption else (None, None)
    subject_f, part_f = parse_title(name) if name else (None, None)
    part = part_c if part_c is not None else part_f

    folder = item.get("folder_override")
    if not folder:
        haystack = folder_key(f"{item.get('caption') or album_caption} {name}")
        folder = next((r["folder"] for r in rules if folder_key(r["keyword"]) in haystack), None)
    return folder or subject_c or subject_f, part, title


def organize(items: list, rules: list):
    """
    Returns (folders, review). Folders are in the order their first post appeared;
    review lists what could not be placed or numbered with confidence.
    """
    items = sorted(items, key=lambda i: (i["chat_id"], i["message_id"]))
    captions = {}
    for item in items:  # Telegram puts an album's caption on one of its posts only
        if item.get("grouped_id") and item.get("caption"):
            captions.setdefault(item["grouped_id"], item["caption"])

    folders, review = {}, []
    for item in items:
        name, part, title = classify(item, rules, captions.get(item.get("grouped_id"), ""))
        if not name:
            review.append((item["message_id"], f"विषय पहचान में नहीं आया: {title[:60]}"))
            name = UNSORTED
        folder = folders.setdefault(folder_key(name), {"name": name, "videos": [], "pdfs": []})
        entry = {**item, "folder": folder["name"], "part": part, "title": title}
        folder["videos" if item["media_type"] == "video" else "pdfs"].append(entry)

    for folder in folders.values():
        numbered = [(v["part"], v["message_id"]) for v in folder["videos"] if v["part"] is not None]
        parts = [p for p, _ in numbered]
        if not parts:
            continue
        name = folder["name"]
        for part in sorted({p for p in parts if parts.count(p) > 1}):
            review.append((next(m for p, m in numbered if p == part), f"{name}: PART {part} एक से ज़्यादा बार है"))
        missing = sorted(set(range(1, max(parts) + 1)) - set(parts)) if max(parts) <= 500 else []
        if missing:
            review.append((numbered[0][1], f"{name}: PART {', '.join(map(str, missing[:15]))} नहीं मिला"))
        if parts != sorted(parts):
            review.append((numbered[0][1], f"{name}: PART का क्रम channel के क्रम से अलग है (channel क्रम रखा है)"))
    return list(folders.values()), review
