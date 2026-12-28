"""Live transfer statistics, measured from the bytes actually handed to the client."""
import logging
import time
from collections import deque

logger = logging.getLogger(__name__)

WINDOW = 5.0       # seconds used for the current-speed figure
KEEP_DONE = 30.0   # finished transfers stay visible this long
MB = 1024 * 1024


class Transfer:
    def __init__(self, short_code, tid, start, end, size, ip="", kind="stream"):
        self.short_code, self.tid, self.ip = short_code, tid, ip
        self.start, self.end, self.size = start, end, size
        self.sent = 0
        self.kind = kind
        self.failed = False
        self.began = time.monotonic()
        self.finished = None
        self.telegram_wait = 0.0
        self.client_wait = 0.0
        self._samples = deque([(self.began, 0)])

    def add(self, n):
        self.sent += n
        now = time.monotonic()
        self._samples.append((now, self.sent))
        while len(self._samples) > 2 and now - self._samples[1][0] > WINDOW:
            self._samples.popleft()

    def speed(self):
        """Bytes per second over the last few seconds."""
        if self.finished:
            return 0.0
        then, sent = self._samples[0]
        elapsed = time.monotonic() - then
        return (self.sent - sent) / elapsed if elapsed > 0 else 0.0


    def snapshot(self):
        elapsed = max(time.monotonic() - self.began, 1e-6)
        speed = self.speed()
        remaining = self.end - self.start + 1 - self.sent
        return {
            "kind": self.kind,
            "size_mb": round(self.size / MB, 1),
            "remaining_mb": round(remaining / MB, 1),
            "average_mbps": round(self.sent / MB / elapsed, 2),
            "eta_seconds": round(remaining / speed) if speed > 0 else None,
            "code": self.short_code[:4] + "…",
            "sent_mb": round(self.sent / MB, 1),
            "speed_mbps": round(self.speed() / MB, 2),
            "percent": round(100 * (self.start + self.sent) / self.size, 1) if self.size else 0,
            "seconds": round(time.monotonic() - self.began, 1),
        }


class Registry:
    def __init__(self):
        self.active = set()
        self.done = deque()
        # Since this process started; a restart resets them
        self.totals = {"downloads_completed": 0, "downloads_stopped": 0, "downloads_failed": 0,
                       "streams": 0, "bytes_sent": 0}

    def begin(self, *args):
        transfer = Transfer(*args)
        self.active.add(transfer)
        return transfer

    def count_for(self, ip):
        return sum(1 for t in self.active if t.ip == ip)

    def finish(self, t):
        t.finished = time.monotonic()
        self.active.discard(t)
        self.done.append(t)
        self._prune()
        self.totals["bytes_sent"] += t.sent
        if t.kind == "stream":
            self.totals["streams"] += 1
        elif t.failed:
            self.totals["downloads_failed"] += 1
        elif t.sent == t.end - t.start + 1:
            self.totals["downloads_completed"] += 1
        else:
            self.totals["downloads_stopped"] += 1
        elapsed = max(t.finished - t.began, 1e-6)
        complete = t.sent == t.end - t.start + 1
        logger.info(
            "transfer code=%s %s sent=%.1fMB time=%.1fs speed=%.2fMB/s telegram_wait=%.1fs client_wait=%.1fs slower_side=%s",
            t.short_code, "complete" if complete else "stopped", t.sent / MB, elapsed, t.sent / MB / elapsed,
            t.telegram_wait, t.client_wait, "telegram" if t.telegram_wait > t.client_wait else "client",
        )

    def _prune(self):
        limit = time.monotonic() - KEEP_DONE
        while self.done and (self.done[0].finished < limit or len(self.done) > 500):
            self.done.popleft()

    def progress(self, short_code, tid):
        self._prune()
        mine = [t for t in (*self.active, *self.done) if t.short_code == short_code and t.tid == tid]
        if not mine:
            return {"found": False}
        size = mine[0].size
        position = min(size, min(t.start for t in mine) + sum(t.sent for t in mine))
        speed = sum(t.speed() for t in mine)
        return {
            "found": True,
            "active": any(not t.finished for t in mine),
            "percent": round(100 * position / size, 1) if size else 0,
            "speed_mbps": round(speed / MB, 2),
            "eta_seconds": round((size - position) / speed) if speed > 0 else None,
        }


registry = Registry()
