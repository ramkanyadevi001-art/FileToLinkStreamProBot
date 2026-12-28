"""The library against a real MongoDB and a SIMULATED Telegram channel."""
import asyncio
import datetime
import os
import uuid

import pytest
from motor.motor_asyncio import AsyncIOMotorClient
from telethon import errors
from telethon.tl import types

from app.library.organize import UNSORTED, organize, parse_title
from app.library.service import FILE_NAME, Library, ScanBusy, media_record

MONGO = os.getenv("TEST_MONGODB_URI", "mongodb://127.0.0.1:27017")


def post(message_id, caption="", name="", mime="video/mp4", grouped_id=None, document_id=None, extra=()):
    attributes = [types.DocumentAttributeFilename(name)] if name else []
    document = types.Document(id=document_id or 1000 + message_id, access_hash=1, file_reference=b"r",
                              date=datetime.datetime.now(), mime_type=mime, size=5_000_000, dc_id=4,
                              attributes=[*attributes, *extra])
    return types.Message(id=message_id, peer_id=types.PeerChannel(5), date=datetime.datetime.now(),
                         message=caption, grouped_id=grouped_id,
                         media=types.MessageMediaDocument(document=document))


class Channel:
    def __init__(self, posts):
        self.posts = {m.id: m for m in posts}
        self.sent, self.requests, self.fail = [], [], []

    async def get_messages(self, chat_id, ids):
        self.requests.append(ids[0])
        if self.fail:
            raise self.fail.pop(0)
        return [self.posts.get(i) for i in ids]

    async def send_file(self, chat_id, file, caption, force_document):
        if self.fail:
            raise self.fail.pop(0)
        self.sent.append((chat_id, file.name, file.read().decode(), caption))

    async def send_message(self, chat_id, text):
        self.sent.append((chat_id, None, text, None))


def lessons():
    return [
        post(3, "वर्ण विचार PART 01"), post(4, "वर्ण विचार PART 02"),
        post(5, "वर्ण विचार notes", "notes.pdf", "application/pdf"),
        post(150, "संधि-विच्छेद PART 01"), post(151, "संधि विच्छेद भाग २"),
        post(152, name="सामान्य हिंदी Class 1.mp4"),
        post(260, name="VID_20250101_101010.mp4"),
        types.Message(id=261, peer_id=types.PeerChannel(5), date=None, message="just text"),
        post(1500, "वर्ण विचार PART 04"),  # far behind a long gap of deleted posts
    ]


def run(coroutine_function, channel=None, **options):
    async def main():
        client = AsyncIOMotorClient(MONGO, serverSelectionTimeoutMS=2000)
        try:
            await client.admin.command("ping")
        except Exception:
            pytest.skip("no MongoDB at TEST_MONGODB_URI")
        name = "test_" + uuid.uuid4().hex[:10]
        db = client[name]
        checked = []

        async def check(url):
            checked.append(url)

        telegram = channel or Channel(lessons())
        library = Library(lambda: telegram, db.files, db.settings, base_url="https://x.test", channel_id=-1005,
                          owner_id=7, delay=0, **{"check_link": check, "empty_limit": 15, **options})
        await library.create_indexes()
        try:
            await coroutine_function(library, telegram)
        finally:
            await client.drop_database(name)
    asyncio.run(main())


async def tokens(library):
    return {i["message_id"]: i["short_code"] for i in await library.items()}


def test_titles():
    assert parse_title("वर्ण विचार PART 01") == ("वर्ण विचार", 1)
    assert parse_title("संधि विच्छेद भाग २.mp4") == ("संधि विच्छेद", 2)
    assert parse_title("01. सामान्य हिंदी - Lecture 3") == ("सामान्य हिंदी", 3)
    assert parse_title("वर्ण विचार notes.pdf") == ("वर्ण विचार", None)
    assert parse_title("कक्षा 10 व्याकरण") == ("कक्षा 10 व्याकरण", None)
    assert parse_title("VID_20250101_101010.mp4")[0] is None
    assert parse_title("Department 5")[0] == "Department"


def test_only_videos_and_pdfs():
    assert media_record(post(1, name="a.pdf", mime="application/octet-stream"))["media_type"] == "pdf"
    assert media_record(post(1, name="a.mkv", mime="application/octet-stream"))["media_type"] == "video"
    assert media_record(post(1, name="a.zip", mime="application/zip")) is None
    assert media_record(post(1, extra=[types.DocumentAttributeAnimated()])) is None
    assert media_record(types.Message(id=1, peer_id=types.PeerChannel(5), date=None, message="hi")) is None


def test_full_scan_reaches_past_gaps_and_is_idempotent():
    async def check(library, telegram):
        state = await library.scan()
        assert state["status"] == "done" and (state["videos"], state["pdfs"], state["new"]) == (7, 1, 8)
        assert state["last_id"] == 1500
        first = await tokens(library)
        assert len(set(first.values())) == 8
        state = await library.scan("full")
        assert state["new"] == 0 and await tokens(library) == first
        assert await library.files.count_documents({}) == 8
    run(check)


def test_incremental_delete_edit_and_top():
    async def check(library, telegram):
        await library.scan()
        first = await tokens(library)
        telegram.posts[1501] = post(1501, "वर्ण विचार PART 05")
        telegram.requests.clear()
        state = await library.scan()
        assert telegram.requests[0] == 1501 and state["new"] == 1
        del telegram.posts[4]
        telegram.posts[3] = post(3, "वर्ण विचार PART 01 (fixed)", document_id=999)
        state = await library.scan("full")
        assert state["removed"] == 1 and 4 not in await tokens(library)
        assert (await tokens(library))[3] == first[3]
        # a post beyond a gap longer than the stop rule is reached when its id is given
        telegram.posts[9000] = post(9000, "वर्ण विचार PART 06")
        assert 9000 not in await tokens(library)
        await library.scan("incremental", top=9000)
        assert 9000 in await tokens(library)
    run(check)


def test_interrupted_scan_resumes():
    async def check(library, telegram):
        async def stop(stats):
            library.stop_requested = True
        state = await library.scan(progress=stop)
        assert state["status"] == "interrupted" and state["next_id"] == 101
        telegram.requests.clear()
        state = await library.scan()
        assert telegram.requests[0] == 101 and state["status"] == "done" and state["videos"] == 7
    run(check)


def test_failed_batch_is_recorded_and_retried():
    async def check(library, telegram):
        telegram.fail = [ConnectionError()] * 4  # every attempt at the first batch
        state = await library.scan()
        assert state["failed"] == [1] and 3 not in await tokens(library)
        state = await library.retry_failed()
        assert state["failed"] == [] and 3 in await tokens(library)
    run(check)


def test_flood_wait_is_honoured_and_lock_refuses_a_second_scan():
    async def check(library, telegram):
        telegram.fail = [errors.FloodWaitError(None, capture=0)]
        first = asyncio.create_task(library.scan())
        await asyncio.sleep(0.1)
        with pytest.raises(ScanBusy):
            await library.scan()
        assert (await first)["status"] == "done"
    run(check)


def test_folders_order_and_review():
    async def check(library, telegram):
        await library.scan()
        folders, review = organize(await library.items(), [])
        assert [f["name"] for f in folders] == ["वर्ण विचार", "संधि-विच्छेद", "सामान्य हिंदी", UNSORTED]
        assert [v["message_id"] for v in folders[0]["videos"]] == [3, 4, 1500] and len(folders[0]["pdfs"]) == 1
        assert len(folders[1]["videos"]) == 2
        assert any("PART 3 नहीं मिला" in why for _, why in review)
        assert await library.set_folder(260, 260, "सामान्य हिंदी") == 1
        await library.scan("full")  # a manual folder survives rescans
        folders, _ = organize(await library.items(), await library.rules())
        assert [f["name"] for f in folders] == ["वर्ण विचार", "संधि-विच्छेद", "सामान्य हिंदी"]
        await library.set_rule("संधि", "संधि")
        assert organize(await library.items(), await library.rules())[0][1]["name"] == "संधि"
    run(check)


def test_album_caption_applies_to_every_post():
    channel = Channel([post(1, "समास PART 1", grouped_id=9), post(2, grouped_id=9, name="VID_1.mp4")])

    async def check(library, telegram):
        await library.scan()
        folders, _ = organize(await library.items(), [])
        assert [(f["name"], len(f["videos"])) for f in folders] == [("समास", 2)]
    run(check, channel)


def test_publish_sends_once_and_keeps_last_good_html():
    async def check(library, telegram):
        await library.scan()
        assert await library.publish() is True
        chat, name, html, caption = telegram.sent[-1]
        assert chat == 7 and name == FILE_NAME and "पवन जी की पाठशाला" in html and "𝐏𝐚𝐰𝐚𝐧 𝐒𝐚𝐢𝐧𝐢" in html
        assert "Videos: 7" in caption and "PDFs: 1" in caption and "antarella" not in html
        assert await library.publish() is False and len(telegram.sent) == 1

        async def broken(url):
            raise RuntimeError("link check failed")
        library.check_link = broken
        telegram.posts[1501] = post(1501, "वर्ण विचार PART 05")
        await library.scan()
        await library.publish_and_report()
        assert "fail" in telegram.sent[-1][2]
        await library.send(7)
        assert telegram.sent[-1][2] == html  # still the last good file

        async def fine(url):
            pass
        library.check_link = fine
        telegram.fail = []
        assert await library.publish() is True
    run(check)


def test_delivery_is_retried():
    async def check(library, telegram):
        await library.scan()
        await library.build()
        telegram.fail = [ConnectionError(), ConnectionError()]
        assert await library.send(7) is True and len(telegram.sent) == 1
    run(check)


def test_new_posts_publish_once_and_captions_cannot_inject():
    async def check(library, telegram):
        await library.scan()
        for n in (1600, 1601):
            telegram.posts[n] = post(n, "</script><script>alert(1)</script>")
            await library.on_post(telegram.posts[n])
        await asyncio.sleep(0.6)
        assert len(telegram.sent) == 1 and "<script>alert(1)" not in telegram.sent[0][2]
        del telegram.posts[1601]
        await library.on_deleted([1601])
        await asyncio.sleep(0.6)
        assert len(telegram.sent) == 2
    run(check, debounce=0.2)
