"""
Indexes a Telegram channel's videos and PDFs, and builds and delivers the HTML library.

Reading history with a bot: Telegram does not let bots list a chat's history, but a
bot that is an admin of a channel may request its messages by id (channels.getMessages).
So a scan asks for ids 1..N in batches of 100. N is unknown to a bot, so the scan ends
after `empty_limit` batches in a row hold no message at all (and never before the
highest id it has already heard about).

Items live in the same collection as other links, so /watch and /dl serve them.
"""
import asyncio
import datetime
import hashlib
import io
import logging

from telethon import errors
from telethon.tl import types

from app.library.html import render_library, validate_library
from app.library.organize import organize
from app.utils.helpers import generate_short_code

logger = logging.getLogger(__name__)

BATCH = 100
VIDEO_EXTENSIONS = (".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi", ".flv", ".3gp", ".ts")
MAX_CONSECUTIVE_FAILURES = 5
ATTEMPTS = 4
MAX_FLOOD_WAIT = 900
FILE_NAME = "pawan-ji-ki-pathshala.html"


class ScanBusy(Exception):
    pass


def media_record(message):
    """Index fields for a video or PDF post, or None for anything else."""
    media = getattr(message, "media", None)
    document = getattr(media, "document", None)
    if not isinstance(document, types.Document):
        return None
    attributes = document.attributes
    if any(isinstance(a, (types.DocumentAttributeAnimated, types.DocumentAttributeSticker))
           or getattr(a, "round_message", False) for a in attributes):
        return None
    name = next((a.file_name for a in attributes if isinstance(a, types.DocumentAttributeFilename)), "")
    mime = (document.mime_type or "").lower()
    if mime == "application/pdf" or name.lower().endswith(".pdf"):
        kind, mime, extension = "pdf", "application/pdf", ".pdf"
    elif (mime.startswith("video/") or name.lower().endswith(VIDEO_EXTENSIONS)
          or any(isinstance(a, types.DocumentAttributeVideo) for a in attributes)):
        kind, extension = "video", ".mp4"
        mime = mime if mime.startswith("video/") else "video/mp4"
    else:
        return None
    return {
        "media_type": kind, "mime_type": mime, "file_size": document.size,
        "filename": name or f"{kind}_{message.id}{extension}",
        "file_id": f"{document.id}_{document.access_hash}",
        "caption": message.message or "",
        "message_date": message.date.replace(tzinfo=None) if message.date else None,
        "grouped_id": message.grouped_id,
    }


class Library:
    def __init__(self, get_client, files, store, *, base_url, channel_id, owner_id,
                 delay=1.0, empty_limit=30, debounce=60.0, check_link=None):
        self.get_client = get_client
        self.files = files      # link records (shared with the rest of the app)
        self.store = store      # scan state, rules and the last published HTML
        self.base_url = base_url
        self.channel_id = channel_id
        self.owner_id = owner_id
        self.delay = delay
        self.empty_limit = empty_limit
        self.debounce = debounce
        self.check_link = check_link or check_link_over_http
        self.scan_lock = asyncio.Lock()
        self.publish_lock = asyncio.Lock()
        self.stop_requested = False
        self._pending = None

    async def create_indexes(self):
        await self.files.create_index([("chat_id", 1), ("message_id", 1)], unique=True,
                                      name="library_message", partialFilterExpression={"library": True})

    # ── state ───────────────────────────────────────────────────────
    async def state(self) -> dict:
        return await self.store.find_one({"_id": f"scan:{self.channel_id}"}) or {}

    async def _save_state(self, **fields):
        fields["updated_at"] = datetime.datetime.utcnow()
        await self.store.update_one({"_id": f"scan:{self.channel_id}"}, {"$set": fields}, upsert=True)

    async def rules(self) -> list:
        return (await self.store.find_one({"_id": "rules"}) or {}).get("rules", [])

    async def set_rule(self, keyword, folder):
        rules = [r for r in await self.rules() if r["keyword"] != keyword]
        if folder:
            rules.append({"keyword": keyword, "folder": folder})
        await self.store.update_one({"_id": "rules"}, {"$set": {"rules": rules}}, upsert=True)

    async def set_folder(self, first_id, last_id, folder) -> int:
        """Manually place posts; an empty folder name goes back to automatic."""
        change = {"$set": {"folder_override": folder}} if folder else {"$unset": {"folder_override": ""}}
        result = await self.files.update_many(
            {"library": True, "chat_id": self.channel_id, "message_id": {"$gte": first_id, "$lte": last_id}}, change)
        return result.matched_count

    async def items(self) -> list:
        return await self.files.find(
            {"library": True, "chat_id": self.channel_id, "deleted": {"$ne": True}}, {"_id": 0}).to_list(None)

    # ── indexing ────────────────────────────────────────────────────
    async def index(self, message) -> str:
        """Add or refresh one post. Returns "new", "updated" or "skipped"."""
        record = media_record(message)
        key = {"chat_id": self.channel_id, "message_id": message.id}
        if record is None:
            # An edit may have replaced a video with something we do not list
            await self.mark_deleted([message.id])
            return "skipped"
        now = datetime.datetime.utcnow()
        # The token is set once: scanning again never changes or duplicates a link
        result = await self.files.update_one(key, {
            "$set": {**record, "library": True, "deleted": False, "expiry_time": None, "updated_at": now},
            "$setOnInsert": {"short_code": generate_short_code(), "uploader_id": 0, "access_count": 0,
                             "created_at": now, "file_unique_id": str(message.id)},
        }, upsert=True)
        return "new" if result.upserted_id is not None else "updated"

    async def mark_deleted(self, message_ids):
        result = await self.files.update_many(
            {"library": True, "chat_id": self.channel_id, "message_id": {"$in": list(message_ids)},
             "deleted": {"$ne": True}}, {"$set": {"deleted": True}})
        return result.modified_count

    async def _fetch(self, ids):
        for attempt in range(1, ATTEMPTS + 1):
            try:
                return await self.get_client().get_messages(self.channel_id, ids=list(ids))
            except errors.FloodWaitError as e:
                if e.seconds > MAX_FLOOD_WAIT:
                    raise
                logger.warning("scan: Telegram asked to wait %ss", e.seconds)
                await asyncio.sleep(e.seconds + 1)
            except (ConnectionError, asyncio.TimeoutError, errors.ServerError):
                if attempt == ATTEMPTS:
                    raise
                await asyncio.sleep(self.delay * 2 ** attempt)
        raise ConnectionError("Telegram kept asking to wait")

    async def scan(self, mode="auto", top=0, progress=None) -> dict:
        """
        mode: "full" starts at 1, "incremental" after the last post seen, and
        "auto" resumes an interrupted scan, else is incremental (full the first time).
        """
        if self.scan_lock.locked():
            raise ScanBusy()
        async with self.scan_lock:
            self.stop_requested = False
            old = await self.state()
            resume = mode == "auto" and old.get("status") in ("running", "interrupted")
            if mode == "auto" and not resume:
                mode = "incremental" if old.get("last_id") else "full"
            if resume:
                stats = {k: old.get(k, 0) for k in ("scanned", "videos", "pdfs", "new", "removed")}
                start, failed = old.get("next_id", 1), old.get("failed", [])
                mode = old.get("mode", "full")
            else:
                stats = dict.fromkeys(("scanned", "videos", "pdfs", "new", "removed"), 0)
                start = 1 if mode == "full" else old.get("last_id", 0) + 1
                failed = [] if mode == "full" else old.get("failed", [])
            top = max(top, old.get("top_id", 0))
            last_id = old.get("last_id", 0)
            empty = failures = 0
            await self._save_state(status="running", mode=mode, next_id=start, top_id=top,
                                   failed=failed, error=None, **stats)
            try:
                while empty < self.empty_limit or start <= top:
                    if self.stop_requested:
                        await self._save_state(status="interrupted", error="admin ने रोका")
                        return await self.state()
                    ids = range(start, start + BATCH)
                    try:
                        messages = await self._fetch(ids)
                        failures = 0
                    except (ConnectionError, asyncio.TimeoutError, errors.ServerError) as e:
                        failures += 1
                        failed.append(start)
                        logger.error("scan: ids %s-%s failed: %s", start, start + BATCH - 1, type(e).__name__)
                        if failures >= MAX_CONSECUTIVE_FAILURES:
                            raise
                    else:
                        found = await self._index_batch(ids, messages, stats)
                        empty = 0 if found else empty + 1
                        if found:
                            last_id = max(last_id, found)
                    start += BATCH
                    await self._save_state(next_id=start, last_id=last_id, failed=failed, **stats)
                    if progress:
                        await progress({**stats, "next_id": start, "failed": len(failed)})
                    await asyncio.sleep(self.delay)
                await self._save_state(status="done", finished_at=datetime.datetime.utcnow(),
                                       top_id=max(top, last_id))
            except BaseException as e:
                # Saved progress lets the next /scan carry on from here
                await self._save_state(status="interrupted", error=type(e).__name__)
                raise
            return await self.state()

    async def _index_batch(self, ids, messages, stats) -> int:
        """Index one batch and return the highest id that still has a message (or 0)."""
        highest, missing = 0, []
        stats["scanned"] += sum(m is not None for m in messages)
        for message_id, message in zip(ids, messages):
            if message is None:
                missing.append(message_id)
                continue
            highest = message_id
            record = media_record(message)
            if await self.index(message) == "new":
                stats["new"] += 1
            if record:
                stats["videos" if record["media_type"] == "video" else "pdfs"] += 1
        stats["removed"] += await self.mark_deleted(missing)
        return highest

    async def retry_failed(self) -> dict:
        if self.scan_lock.locked():
            raise ScanBusy()
        async with self.scan_lock:
            state = await self.state()
            stats = {k: state.get(k, 0) for k in ("scanned", "videos", "pdfs", "new", "removed")}
            still = []
            last_id = state.get("last_id", 0)
            for start in state.get("failed", []):
                ids = range(start, start + BATCH)
                try:
                    last_id = max(last_id, await self._index_batch(ids, await self._fetch(ids), stats))
                except (ConnectionError, asyncio.TimeoutError, errors.RPCError):
                    still.append(start)
                await asyncio.sleep(self.delay)
            await self._save_state(failed=still, last_id=last_id, **stats)
            return await self.state()

    # ── building and delivery ───────────────────────────────────────
    async def _verify(self, items) -> list:
        """Drop items whose post or media is gone. Raises if Telegram cannot be asked."""
        alive = []
        by_id = {i["message_id"]: i for i in items}
        ids = sorted(by_id)
        for offset in range(0, len(ids), BATCH):
            chunk = ids[offset:offset + BATCH]
            gone = []
            for message_id, message in zip(chunk, await self._fetch(chunk)):
                record = media_record(message) if message else None
                if record and record["file_id"] == by_id[message_id].get("file_id"):
                    alive.append(by_id[message_id])
                elif record:
                    await self.index(message)  # the file was replaced: same link, new details
                    alive.append({**by_id[message_id], **record})
                else:
                    gone.append(message_id)
            await self.mark_deleted(gone)
            if offset + BATCH < len(ids):
                await asyncio.sleep(self.delay)
        return alive

    async def build(self) -> dict:
        """Generate the HTML from verified items. The last good copy is kept on failure."""
        items = await self._verify(await self.items())
        if not items:
            raise RuntimeError("index में कोई video या PDF नहीं है; पहले /scan चलाएँ")
        folders, review = organize(items, await self.rules())
        # One real request per media type proves the public address serves the links
        for kind, key in (("video", "videos"), ("pdf", "pdfs")):
            sample = next((f[key][0] for f in folders if f[key]), None)
            if sample:
                await self.check_link(f"{self.base_url}/dl/{sample['short_code']}")
        html = render_library(folders, self.base_url)
        validate_library(html, len(items))
        digest = hashlib.sha256(html.encode()).hexdigest()
        previous = await self.store.find_one({"_id": "html"}) or {}
        summary = {
            "videos": sum(len(f["videos"]) for f in folders),
            "pdfs": sum(len(f["pdfs"]) for f in folders),
            "folders": len(folders),
            "added": len({i["short_code"] for i in items} - set(previous.get("tokens", []))),
            "review": len(review),
            "failed": len((await self.state()).get("failed", [])),
        }
        if digest != previous.get("digest"):
            await self.store.update_one({"_id": "html"}, {"$set": {
                "digest": digest, "html": html, "summary": summary,
                "tokens": [i["short_code"] for i in items], "built_at": datetime.datetime.utcnow(),
            }}, upsert=True)
        return {"digest": digest, "summary": summary, "review": review}

    async def review(self) -> list:
        return organize(await self.items(), await self.rules())[1]

    async def send(self, chat_id, only_if_changed=False) -> bool:
        """Send the last good HTML as a document. False when there was nothing new."""
        saved = await self.store.find_one({"_id": "html"})
        if not saved or not saved.get("html"):
            raise RuntimeError("अभी कोई HTML नहीं बना; पहले /update_html चलाएँ")
        if only_if_changed and saved["digest"] == saved.get("sent_digest"):
            return False
        s = saved["summary"]
        caption = (f"📚 पवन जी की पाठशाला\n\n🎬 Videos: {s['videos']}\n📄 PDFs: {s['pdfs']}\n"
                   f"📁 Folders: {s['folders']}\n🆕 नई files: {s['added']}\n"
                   f"⚠️ जाँचने लायक: {s['review']} (/review)\n❌ Failed batches: {s['failed']}")
        for attempt in range(1, ATTEMPTS + 1):
            file = io.BytesIO(saved["html"].encode())
            file.name = FILE_NAME
            try:
                await self.get_client().send_file(chat_id, file, caption=caption, force_document=True)
                break
            except errors.FloodWaitError as e:
                if attempt == ATTEMPTS or e.seconds > MAX_FLOOD_WAIT:
                    raise
                await asyncio.sleep(e.seconds + 1)
            except (ConnectionError, asyncio.TimeoutError, errors.ServerError):
                if attempt == ATTEMPTS:
                    raise
                await asyncio.sleep(self.delay * 2 ** attempt)
        if chat_id == self.owner_id:
            await self.store.update_one({"_id": "html"}, {"$set": {"sent_digest": saved["digest"]}})
        return True

    async def publish(self) -> bool:
        """Build, then send the owner the file only if it changed since the last delivery."""
        async with self.publish_lock:
            await self.build()
            return await self.send(self.owner_id, only_if_changed=True)

    async def _report(self, what, error):
        logger.error("%s failed: %s", what, type(error).__name__)
        try:
            await self.get_client().send_message(
                self.owner_id, f"❌ Library {what} fail हुआ: {type(error).__name__}: {str(error)[:200]}\n"
                               "पिछली HTML सुरक्षित है।")
        except Exception as e:
            logger.error("could not tell the owner: %s", type(e).__name__)

    async def publish_and_report(self):
        try:
            await self.publish()
        except Exception as e:
            await self._report("update", e)

    # ── automatic updates ───────────────────────────────────────────
    def schedule_publish(self):
        """Wait for a burst of posts (an album, several uploads) to finish, then publish once."""
        if self._pending and not self._pending.done():
            self._pending.cancel()

        async def later():
            await asyncio.sleep(self.debounce)
            self._pending = None  # from here on a new post schedules another run
            # Never send a partial library: wait for a full scan to have finished once
            if not self.scan_lock.locked() and (await self.state()).get("finished_at"):
                await self.publish_and_report()

        self._pending = asyncio.create_task(later())

    async def on_post(self, message):
        state = await self.state()
        if message.id > state.get("top_id", 0):
            await self._save_state(top_id=message.id)
        before = await self.files.find_one({"chat_id": self.channel_id, "message_id": message.id})
        if await self.index(message) != "skipped" or (before and before.get("library")):
            self.schedule_publish()

    async def on_deleted(self, message_ids):
        if await self.mark_deleted(message_ids):
            self.schedule_publish()

    async def catch_up(self):
        """After a restart, pick up what was posted meanwhile. Does nothing before the first /scan."""
        state = await self.state()
        if not (state.get("last_id") or state.get("status") in ("running", "interrupted")):
            return
        try:
            await self.scan("auto")
            if await self.items():
                await self.publish_and_report()
        except ScanBusy:
            pass
        except Exception as e:
            await self._report("scan", e)


async def check_link_over_http(url):
    import httpx
    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.get(url, headers={"Range": "bytes=0-1023"})
    if response.status_code != 206:
        raise RuntimeError(f"link check failed: HTTP {response.status_code} (BASE_URL जाँचें)")

