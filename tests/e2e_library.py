"""Chrome walk through the published library. Run bench/library_demo.py first: python tests/e2e_library.py <url> <shots>"""
import sys

from playwright.sync_api import sync_playwright

url, shots = sys.argv[1].rstrip("/"), sys.argv[2]
results = []


def check(name, ok):
    results.append(ok)
    print(("PASS " if ok else "FAIL ") + name)


with sync_playwright() as p:
    browser = p.chromium.launch(channel="chrome")
    for label, viewport in (("desktop", {"width": 1280, "height": 800}), ("mobile", {"width": 390, "height": 844})):
        page = browser.new_page(viewport=viewport)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(url + "/")
        check(f"{label}: three folders", page.locator("button.folder").count() == 3)
        check(f"{label}: no files on home", page.locator("article.item").count() == 0)
        check(f"{label}: heading", page.locator("h1").inner_text() == "पवन जी की पाठशाला")
        page.screenshot(path=f"{shots}/{label}-home.png")
        page.locator("button.folder").first.click()
        titles = page.locator("article.item .info b").all_inner_texts()
        check(f"{label}: only this folder, in order",
              titles == [f"वर्ण विचार PART 0{n}" for n in range(1, 5)] + ["वर्ण विचार notes"])
        page.screenshot(path=f"{shots}/{label}-folder.png")
        page.fill("#search", "part 03")
        check(f"{label}: search", page.locator("article.item").count() == 1)
        page.fill("#search", "")
        hrefs = [a.get_attribute("href") for a in page.locator(".links a").all()]
        statuses = [page.request.get(h, headers={"Range": "bytes=0-99"} if "/watch/" not in h else {}) for h in hrefs]
        check(f"{label}: all {len(hrefs)} links answer", all(r.status in (200, 206) for r in statuses))
        pdf = page.request.get(next(h for h in hrefs if "/stream/" in h))
        check(f"{label}: PDF opens inline",
              pdf.headers["content-type"] == "application/pdf" and pdf.headers["content-disposition"].startswith("inline"))
        page.click("#back")
        check(f"{label}: back", page.locator("button.folder").first.is_visible())
        check(f"{label}: no sideways scroll", page.evaluate("document.documentElement.scrollWidth <= innerWidth"))

        watch = next(h for h in hrefs if "/watch/" in h)
        page.goto(watch)
        check(f"{label}: first video has next only", page.locator("#next").count() == 1 and page.locator("#previous").count() == 0)
        check(f"{label}: playlist of 4", page.locator(".playlist li").count() == 4)
        page.click("#next")
        page.wait_for_load_state()
        check(f"{label}: next opens PART 02", "PART 02" in page.locator("h1").inner_text() and page.locator("#previous").count() == 1)
        page.wait_for_function("document.getElementById('video').readyState >= 1", timeout=30000)
        check(f"{label}: video loads", page.evaluate("document.getElementById('video').duration > 19"))
        page.locator(".playlist").scroll_into_view_if_needed()
        page.screenshot(path=f"{shots}/{label}-watch.png")
        check(f"{label}: no script errors", not errors)
        page.close()
    browser.close()
print(f"{sum(results)}/{len(results)} passed")
