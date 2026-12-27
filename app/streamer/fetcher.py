"""
Fetches file parts from Telegram.

- Pipelines several upload.getFile requests on one kept-alive MTProto connection.
- Shares identical requests between viewers and keeps a small LRU of recent parts.
- Retries temporary failures from the same part, so a dropped connection to
  Telegram does not break the HTTP response.
Nothing is written to disk and a whole file is never held in memory.
"""
import asyncio
import logging
import time
from collections import OrderedDict, deque

from telethon import errors, utils
from telethon.tl import functions, types

logger = logging.getLogger(__name__)

PART_SIZE = 512 * 1024  # largest upload.getFile request Telegram accepts
MAX_ATTEMPTS = 5
REQUEST_TIMEOUT = 30
MAX_FLOOD_WAIT = 60
MEDIA_TTL = 600
MEDIA_CACHE_ENTRIES = 1000


class MediaGone(Exception):
    """The Telegram message or its media no longer exists."""


class Media:
    def __init__(self, chat_id, message_id, message):
        self.chat_id = chat_id
        self.message_id = message_id
        self.fetched_at = time.monotonic()
        self.update(message)

    def update(self, message):
        media = message.media
        info = utils._get_file_info(media)
        obj = getattr(media, "document", None) or getattr(media, "photo", None)
        self.message = message
        self.dc_id = info.dc_id
        self.location = info.location
        self.size = info.size
        self.id = obj.id


class Fetcher:
    def __init__(self, client, max_requests=16, cache_bytes=64 * 1024 * 1024):
        self.client = client
        self._requests = asyncio.Semaphore(max_requests)
        self._cache = OrderedDict()
        self._cache_bytes = 0
        self._cache_limit = cache_bytes
        self._inflight = {}
        self._waiters = {}
        self._media = OrderedDict()
        self._media_inflight = {}

    # ── message lookup ──────────────────────────────────────────────
    async def _get_message(self, chat_id, message_id):
        message = await self.client.get_messages(chat_id, ids=message_id)
        if not message or not (getattr(message.media, "document", None) or getattr(message.media, "photo", None)):
            raise MediaGone()
        return message

    async def media(self, chat_id, message_id) -> Media:
        key = (chat_id, message_id)
        cached = self._media.get(key)
        if cached and time.monotonic() - cached.fetched_at < MEDIA_TTL:
            return cached

        task = self._media_inflight.get(key)
        if task is None:
            async def load():
                media = Media(chat_id, message_id, await self._get_message(chat_id, message_id))
                self._media[key] = media
                while len(self._media) > MEDIA_CACHE_ENTRIES:
                    self._media.popitem(last=False)
                return media
            task = self._share(self._media_inflight, key, load())
        return await asyncio.shield(task)

    def _share(self, registry, key, coro):
        task = asyncio.ensure_future(coro)
        registry[key] = task

        def done(t):
            if registry.get(key) is t:
                del registry[key]
            if not t.cancelled():
                t.exception()  # mark as retrieved if every waiter left
        task.add_done_callback(done)
        return task

    async def close(self):
        """Stop part downloads still running at shutdown."""
        tasks = list(self._inflight.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # ── parts ───────────────────────────────────────────────────────
    async def part(self, media: Media, index: int) -> bytes:
        key = (media.id, index)
        data = self._cache.get(key)
        if data is not None:
            self._cache.move_to_end(key)
            return data
        task = self._inflight.get(key)
        if task is None:
            task = self._share(self._inflight, key, self._download(media, index, key))
        self._waiters[task] = self._waiters.get(task, 0) + 1
        try:
            # shield: one viewer disconnecting must not cancel a part others wait for
            return await asyncio.shield(task)
        finally:
            self._waiters[task] -= 1
            if not self._waiters[task]:
                del self._waiters[task]
                if not task.done():
                    # Nobody wants it any more (seek or disconnect): free the request slot
                    task.cancel()
                    if self._inflight.get(key) is task:
                        del self._inflight[key]

    def _remember(self, key, data):
        if len(data) > self._cache_limit:
            return
        self._cache[key] = data
        self._cache_bytes += len(data)
        while self._cache_bytes > self._cache_limit:
            _, old = self._cache.popitem(last=False)
            self._cache_bytes -= len(old)

    async def _request(self, media, offset):
        request = functions.upload.GetFileRequest(media.location, offset=offset, limit=PART_SIZE)
        client = self.client
        dc_id = media.dc_id or client.session.dc_id
        if dc_id == client.session.dc_id:
            return await asyncio.wait_for(client._call(client._sender, request), REQUEST_TIMEOUT)

        sender = await client._borrow_exported_sender(dc_id)
        try:
            if not sender.is_connected():
                async with client._borrow_sender_lock:
                    if not sender.is_connected():
                        dc = await client._get_dc(dc_id)
                        await sender.connect(client._connection(
                            dc.ip_address, dc.port, dc.id,
                            loggers=client._log, proxy=client._proxy, local_addr=client._local_addr,
                        ))
            return await asyncio.wait_for(client._call(sender, request), REQUEST_TIMEOUT)
        finally:
            await client._return_exported_sender(sender)

    async def _download(self, media, index, key):
        offset = index * PART_SIZE
        expected = min(PART_SIZE, media.size - offset)
        last_error = None
        for attempt in range(MAX_ATTEMPTS):
            delay = min(2 ** attempt * 0.5, 8)
            try:
                async with self._requests:
                    result = await self._request(media, offset)
                if isinstance(result, types.upload.FileCdnRedirect):
                    raise RuntimeError("Telegram CDN redirects are not supported")
                data = result.bytes
                if len(data) == expected:
                    self._remember(key, data)
                    return data
                last_error = IOError(f"short part: {len(data)} of {expected} bytes")
            except errors.FloodWaitError as e:
                if e.seconds > MAX_FLOOD_WAIT:
                    raise
                last_error, delay = e, e.seconds + 1
            except (errors.FileReferenceExpiredError, errors.FilerefUpgradeNeededError) as e:
                last_error, delay = e, 0
                media.update(await self._get_message(media.chat_id, media.message_id))
                if media.id != key[0]:
                    raise MediaGone()
            except errors.FileMigrateError as e:
                last_error, delay = e, 0
                media.dc_id = e.new_dc
            except (ConnectionError, OSError, asyncio.TimeoutError, errors.ServerError,
                    errors.TimedOutError, errors.RpcCallFailError, ValueError) as e:
                last_error = e
            logger.warning("part %s of %s failed (attempt %d): %r", index, media.id, attempt + 1, last_error)
            await asyncio.sleep(delay)
        raise IOError(f"part {index} failed after {MAX_ATTEMPTS} attempts: {last_error!r}")

    async def iter_range(self, media: Media, start: int, end: int, parallel: int = 4):
        """Yield exactly bytes start..end (inclusive), fetching `parallel` parts ahead."""
        next_index, last_index = start // PART_SIZE, end // PART_SIZE
        pending = deque()
        try:
            while pending or next_index <= last_index:
                while next_index <= last_index and len(pending) < parallel:
                    pending.append((next_index, asyncio.ensure_future(self.part(media, next_index))))
                    next_index += 1
                index, task = pending.popleft()
                data = await task
                base = index * PART_SIZE
                lo, hi = max(start - base, 0), min(end - base + 1, len(data))
                yield data if (lo == 0 and hi == len(data)) else data[lo:hi]
        finally:
            for _, task in pending:
                if task.done() and not task.cancelled():
                    task.exception()
                task.cancel()
