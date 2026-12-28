"""
Drives the watch page in real Google Chrome against the app on a SIMULATED Telegram.

    python bench/server.py . 8080   (FILE=<mkv with 2 audio + 1 subtitle track>)
    python tests/e2e.py http://127.0.0.1:8080 <that file> [screenshot_dir]
"""
import hashlib
import sys
import tempfile

from playwright.sync_api import sync_playwright

BASE, MEDIA = sys.argv[1], sys.argv[2]
SHOTS = sys.argv[3] if len(sys.argv) > 3 else None
results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""), flush=True)


def shot(page, name):
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/{name}.png")


with sync_playwright() as p:
    browser = p.chromium.launch(channel="chrome")

    def open_page(**options):
        context = browser.new_context(accept_downloads=True, **options)
        page = context.new_page()
        errors, requests = [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: m.type == "error" and errors.append(m.text))
        page.on("request", lambda r: requests.append(r.url))
        page.on("response", lambda r: r.status >= 400 and errors.append(f"{r.status} {r.url}"))
        page.goto(BASE + "/watch/a")
        page.wait_for_function("() => document.getElementById('video').readyState >= 2", timeout=30000)
        return context, page, errors, requests

    def v(page, expr):
        return page.evaluate(f"() => {{ const v = document.getElementById('video'); return {expr}; }}")

    def shown_time(page):
        parts = [int(x) for x in page.inner_text("#time-now").split(":")]
        return sum(n * 60 ** i for i, n in enumerate(reversed(parts)))

    def button(page, action):
        page.mouse.move(400, 300)
        page.mouse.move(410, 310)
        page.click(f".bar [data-action={action}]")

    # ── Desktop ──
    context, page, errors, requests = open_page(viewport={"width": 1280, "height": 800})
    page.wait_for_function("() => document.getElementById('fact-audio').textContent !== '--'", timeout=60000)
    total = v(page, "v.duration")
    check("metadata: duration shown", page.inner_text("#time-total") == "1:00" and 59 < total < 61, f"{total}")
    check("metadata: audio tracks listed", "Hindi" in page.inner_text("#fact-audio") and "English" in page.inner_text("#fact-audio"))
    check("quality shows source only", page.inner_text("#quality") == "Original 1280×720")
    check("background video is not downloaded", not any("cantarella-smiles" in u for u in requests))
    check("no third-party requests", all(u.startswith((BASE, "data:", "blob:")) for u in requests))
    shot(page, "desktop-ready")

    button(page, "toggle")
    page.wait_for_function("() => document.getElementById('video').currentTime > 1")
    check("play", not v(page, "v.paused"))
    button(page, "toggle")
    check("pause", v(page, "v.paused"))

    v(page, "v.currentTime = 25")
    page.wait_for_timeout(300)
    button(page, "forward")
    check("forward 10s", abs(v(page, "v.currentTime") - 35) < 0.05, v(page, "v.currentTime"))
    button(page, "back")
    check("back 10s", abs(v(page, "v.currentTime") - 25) < 0.05, v(page, "v.currentTime"))
    v(page, "v.currentTime = 4")
    button(page, "back")
    check("back never below 0", v(page, "v.currentTime") == 0)
    v(page, "v.currentTime = v.duration - 3")
    button(page, "forward")
    check("forward never past the end", abs(v(page, "v.currentTime") - total) < 0.2, v(page, "v.currentTime"))

    v(page, "v.currentTime = 20")
    page.focus("#player")
    for key, expected in (("l", 30), ("j", 20), ("ArrowRight", 30), ("ArrowLeft", 20), ("5", total / 2)):
        page.keyboard.press(key)
        page.wait_for_timeout(100)
        check(f"key {key}", abs(v(page, "v.currentTime") - expected) < 0.1, v(page, "v.currentTime"))
    page.keyboard.press("Space")
    page.wait_for_timeout(300)
    check("key space plays", not v(page, "v.paused"))
    page.keyboard.press("k")
    check("key k pauses", v(page, "v.paused"))
    page.keyboard.press("m")
    check("key m mutes", v(page, "v.muted"))
    page.keyboard.press("m")
    check("key m unmutes", not v(page, "v.muted"))
    page.keyboard.press("ArrowDown")
    check("key down lowers volume", abs(v(page, "v.volume") - 0.9) < 0.01)
    page.fill("#volume", "0.5")
    check("volume slider", abs(v(page, "v.volume") - 0.5) < 0.01)

    button(page, "settings")
    for rate in ("0.25", "0.5", "0.75", "1", "1.25", "1.5", "1.75", "2"):
        page.select_option("#speed", rate)
        if v(page, "v.playbackRate") != float(rate):
            check(f"speed {rate}", False, v(page, "v.playbackRate"))
            break
    else:
        check("all 8 playback speeds", True)
    page.select_option("#speed", "1")

    # embedded subtitles
    page.select_option("#subtitles", "e:0")
    page.wait_for_function("() => [...document.getElementById('video').textTracks].some(t => t.cues && t.cues.length)", timeout=30000)
    check("embedded subtitle loads", "embedded" in v(page, "v.textTracks[0].cues[0].text"))
    shot(page, "desktop-settings")
    # controls: time mode, subtitle delay, rotation, A-B repeat, loop, lock
    v(page, "v.pause(), v.currentTime = 20")
    page.wait_for_timeout(300)
    button(page, "timemode")
    check("remaining time", page.inner_text("#time-now") == "-0:40", page.inner_text("#time"))
    button(page, "timemode")
    check("elapsed time", page.inner_text("#time-now") == "0:20")
    start = v(page, "v.textTracks[0].cues[0].startTime")
    for _ in range(3):
        page.click("[data-delay='0.1']")
    check("subtitle delay +0.3s", page.inner_text("#sub-delay") == "+0.3s"
          and abs(v(page, "v.textTracks[0].cues[0].startTime") - start - 0.3) < 0.001)
    page.click("[data-delay='0']")
    check("subtitle delay reset", page.inner_text("#sub-delay") == "0.0s")
    page.select_option("#rotate", "90")
    box = page.locator("#video").bounding_box()
    frame = page.locator("#player").bounding_box()
    check("rotate 90 fits the box", abs(box["width"] - frame["width"]) < 2 and abs(box["height"] - frame["height"]) < 2, f"{box} {frame}")
    shot(page, "desktop-rotated")
    page.select_option("#rotate", "0")
    page.click("#ab")
    v(page, "v.currentTime = 22")
    page.wait_for_timeout(300)
    page.click("#ab")
    v(page, "v.currentTime = 21.8, v.play()")
    page.wait_for_timeout(1200)
    check("A-B repeat", 19.9 < v(page, "v.currentTime") < 22.3, v(page, "v.currentTime"))
    page.click("#ab")
    page.check("#loop")
    check("loop on", v(page, "v.loop"))
    page.uncheck("#loop")
    button(page, "settings")
    button(page, "lock")
    at = v(page, "v.currentTime")
    page.keyboard.press("l")
    page.mouse.click(400, 300)
    page.wait_for_timeout(500)
    check("lock ignores keys and taps", not v(page, "v.paused") and v(page, "v.currentTime") - at < 5)
    check("lock hides controls", not page.is_visible(".bar") and page.is_visible("#unlock"))
    shot(page, "desktop-locked")
    page.click("#unlock")
    check("a short tap does not unlock", page.is_visible("#unlock"))
    page.click("#unlock", delay=1100)
    check("hold unlocks", not page.is_visible("#unlock"))
    page.wait_for_timeout(500)
    check("unlock release does not toggle playback", not v(page, "v.paused"))
    v(page, "v.pause()")
    button(page, "settings")

    with tempfile.NamedTemporaryFile("w", suffix=".vtt", delete=False) as handle:
        handle.write("WEBVTT\n\n00:00:00.000 --> 00:00:59.000\n<b>My own subtitle</b>\n")
    page.set_input_files("#subtitle-file", handle.name)
    page.wait_for_timeout(500)
    check("local VTT file", v(page, "v.textTracks[0].cues[0].text") == "My own subtitle")
    with tempfile.NamedTemporaryFile("w", suffix=".srt", delete=False) as handle:
        handle.write("1\r\n00:00:00,500 --> 00:00:59,000\r\nAn SRT line\r\n")
    page.set_input_files("#subtitle-file", handle.name)
    page.wait_for_timeout(500)
    check("local SRT file", v(page, "v.textTracks[0].cues[0].text") == "An SRT line")
    page.select_option("#subtitles", "")
    check("subtitles off", v(page, "v.textTracks[0].mode") == "disabled")

    # audio track switch (FFmpeg remux), position kept
    v(page, "v.currentTime = 30")
    page.wait_for_timeout(300)
    page.select_option("#audio", "1")
    page.wait_for_function("() => { const v = document.getElementById('video'); return v.src.includes('/remux/') && v.readyState >= 2 }", timeout=30000)
    button(page, "settings")
    button(page, "toggle")
    page.wait_for_function("() => document.getElementById('video').currentTime > 1", timeout=30000)
    check("audio track 2 keeps position", 28 <= shown_time(page) <= 34, shown_time(page))
    check("audio track 2: full duration kept", page.inner_text("#time-total") == "1:00")
    before = shown_time(page)
    button(page, "back")
    page.wait_for_timeout(2500)
    check("audio track 2: back 10s", before - 12 <= shown_time(page) <= before - 4, f"{before} -> {shown_time(page)}")
    button(page, "settings")
    page.select_option("#audio", "direct")
    page.wait_for_function("() => { const v = document.getElementById('video'); return v.src.includes('/stream/') && v.readyState >= 2 }")
    button(page, "settings")

    button(page, "theater")
    check("theater mode", page.evaluate("() => document.getElementById('page').classList.contains('theater')"))
    button(page, "theater")
    button(page, "fullscreen")
    page.wait_for_timeout(800)
    check("fullscreen on", page.evaluate("() => document.fullscreenElement?.id") == "player")
    button(page, "fullscreen")
    page.wait_for_timeout(800)
    check("fullscreen off", page.evaluate("() => !document.fullscreenElement"))
    button(page, "pip")
    page.wait_for_timeout(800)
    check("picture in picture", page.evaluate("() => document.pictureInPictureElement?.id") == "video")
    button(page, "pip")

    if v(page, "v.paused"):
        button(page, "toggle")
    page.mouse.move(5, 790)
    page.wait_for_timeout(4200)
    check("controls auto-hide while playing", page.evaluate("() => document.getElementById('player').classList.contains('idle')"))
    page.mouse.move(400, 300)
    page.mouse.move(420, 320)
    check("controls return on mouse move", page.evaluate("() => !document.getElementById('player').classList.contains('idle')"))
    button(page, "toggle")

    # resume
    v(page, "v.currentTime = 42")
    page.wait_for_timeout(300)
    page.reload()
    page.wait_for_function("() => document.getElementById('video').readyState >= 2")
    page.wait_for_timeout(500)
    check("resume after reload", abs(v(page, "v.currentTime") - 42) < 1, v(page, "v.currentTime"))
    check("resume notice", "0:42" in page.inner_text("#toast"))
    page.click("#toast-action")
    page.wait_for_timeout(300)
    check("start over", v(page, "v.currentTime") < 1)

    context.grant_permissions(["clipboard-read", "clipboard-write"])
    page.click("#copy")
    check("copy link", page.evaluate("() => navigator.clipboard.readText()") == BASE + "/watch/a")

    with page.expect_download(timeout=60000) as info:
        page.click("#download")
    path = info.value.path()
    with open(path, "rb") as got, open(MEDIA, "rb") as want:
        check("Chrome download is byte-identical", hashlib.sha256(got.read()).digest() == hashlib.sha256(want.read()).digest())
    check("download keeps the file name", info.value.suggested_filename.endswith(".mkv"), info.value.suggested_filename)
    page.wait_for_function("() => /Sent in full|%/.test(document.getElementById('download-status').textContent)", timeout=10000)
    check("download progress shown", True, page.inner_text("#download-status"))
    shot(page, "desktop-full")
    check("desktop: no JavaScript errors", not errors, "; ".join(errors)[:300])
    context.close()

    # ── Android-sized, touch ──
    context, page, errors, _ = open_page(viewport={"width": 390, "height": 844}, is_mobile=True,
                                         has_touch=True, device_scale_factor=2)
    page.wait_for_function("() => document.getElementById('fact-audio').textContent !== '--'", timeout=60000)
    check("mobile: no sideways scroll", page.evaluate("() => document.documentElement.scrollWidth <= 390"))
    for name in ("back", "forward"):
        box = page.locator(f".center-controls [data-action={name}]").bounding_box()
        check(f"mobile: {name} button is at least 48px", box["width"] >= 48 and box["height"] >= 48, box["width"])
    shot(page, "mobile-ready")
    page.tap(".center-controls [data-action=toggle]")
    page.wait_for_function("() => document.getElementById('video').currentTime > 0.5")
    check("mobile: play", not v(page, "v.paused"))
    v(page, "v.currentTime = 20")
    page.wait_for_timeout(200)
    page.tap(".center-controls [data-action=forward]")
    page.wait_for_timeout(100)
    check("mobile: forward button", 30 <= v(page, "v.currentTime") < 31.5, v(page, "v.currentTime"))
    page.wait_for_timeout(4200)
    check("mobile: controls auto-hide", page.evaluate("() => document.getElementById('player').classList.contains('idle')"))
    box = page.locator("#player").bounding_box()
    y = box["y"] + box["height"] * 0.3

    def double_tap(fraction):
        x = box["x"] + box["width"] * fraction
        before = v(page, "v.currentTime")
        page.touchscreen.tap(x, y)
        page.wait_for_timeout(100)
        page.touchscreen.tap(x, y)
        page.wait_for_timeout(150)
        return v(page, "v.currentTime") - before

    moved = double_tap(0.85)
    check("mobile: double-tap right skips forward", 9.5 < moved < 11.5, moved)
    page.wait_for_timeout(600)
    moved = double_tap(0.12)
    check("mobile: double-tap left skips back", -10.5 < moved < -8.5, moved)
    page.wait_for_timeout(600)
    if page.evaluate("() => document.getElementById('player').classList.contains('idle')"):
        page.touchscreen.tap(box["x"] + box["width"] / 2, y)
    page.tap(".bar [data-action=settings]")
    sheet = page.locator("#settings").bounding_box()
    check("mobile: settings fit on screen", sheet["x"] >= 0 and sheet["y"] >= 0 and sheet["y"] + sheet["height"] <= 844)
    shot(page, "mobile-settings")
    page.keyboard.press("Escape")
    check("mobile: settings close", not page.locator("#settings").is_visible())
    page.wait_for_timeout(600)
    if page.evaluate("() => document.getElementById('player').classList.contains('idle')"):
        page.touchscreen.tap(box["x"] + box["width"] / 2, y)
    page.tap(".bar [data-action=fullscreen]")
    page.wait_for_timeout(800)
    check("mobile: fullscreen", page.evaluate("() => document.fullscreenElement?.id") == "player")
    check("mobile: no JavaScript errors", not errors, "; ".join(errors)[:300])
    context.close()
    browser.close()

print(f"{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
