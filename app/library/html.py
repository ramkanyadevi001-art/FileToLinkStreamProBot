"""The standalone library file: one HTML document with its data, styles and script inline."""
import json
import re
from pathlib import Path

TITLE = "पवन जी की पाठशाला"
BRAND = "𝐏𝐚𝐰𝐚𝐧 𝐒𝐚𝐢𝐧𝐢"
_TEMPLATE = Path(__file__).with_name("library.html")
_DATA = re.compile(r'<script id="data" type="application/json">(.*?)</script>', re.S)


def render_library(folders: list, base_url: str) -> str:
    def entry(item):
        code = item["short_code"]
        links = ({"watch": f"{base_url}/watch/{code}"} if item["media_type"] == "video"
                 else {"open": f"{base_url}/stream/{code}"})
        return {"title": item["title"], "file": item["filename"], "part": item["part"],
                "size": item["file_size"], **links, "download": f"{base_url}/dl/{code}"}

    data = [{"name": f["name"], "videos": [entry(i) for i in f["videos"]],
             "pdfs": [entry(i) for i in f["pdfs"]]} for f in folders]
    # "<" is escaped so no caption can close the script element
    payload = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    return (_TEMPLATE.read_text(encoding="utf-8")
            .replace("__TITLE__", TITLE).replace("__BRAND__", BRAND).replace("__DATA__", payload))


def validate_library(html: str, expected_items: int):
    """Refuse to publish a file that lost items or has an unusable link."""
    match = _DATA.search(html)
    if not match or "__DATA__" in html or "</html>" not in html:
        raise ValueError("HTML is incomplete")
    items = [i for f in json.loads(match.group(1)) for i in f["videos"] + f["pdfs"]]
    if len(items) != expected_items:
        raise ValueError(f"HTML holds {len(items)} items, expected {expected_items}")
    links = [i[k] for i in items for k in ("watch", "open", "download") if k in i]
    if len(links) != 2 * expected_items or not all(re.match(r"https?://[^/\s]+/\w+/[A-Za-z0-9]+$", u) for u in links):
        raise ValueError("HTML has a malformed link")
    if len({i["download"] for i in items}) != len(items):
        raise ValueError("two items share one link")
