"""Admin login, response hardening and per-visitor limits."""
import secrets
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from app.database.connection import settings

_basic = HTTPBasic(auto_error=False, realm="admin")

# Types a browser may render from this origin. Anything else (HTML, SVG, XML...)
# uploaded by a Telegram user is forced to download so it cannot run scripts here.
_INLINE_PREFIXES = ("video/", "audio/")
_INLINE_EXACT = {"image/jpeg", "image/png", "image/gif", "image/webp", "application/pdf"}


def require_admin(request: Request, credentials: HTTPBasicCredentials = Depends(_basic)):
    if not settings.ADMIN_PASSWORD:
        # Fail closed: without a password the panel does not exist
        raise HTTPException(status_code=503, detail="Admin panel is disabled. Set ADMIN_PASSWORD to enable it.")
    ok = credentials is not None and all([
        secrets.compare_digest(credentials.username.encode(), settings.ADMIN_USERNAME.encode()),
        secrets.compare_digest(credentials.password.encode(), settings.ADMIN_PASSWORD.encode()),
    ])
    if not ok:
        raise HTTPException(status_code=401, detail="Login required",
                            headers={"WWW-Authenticate": 'Basic realm="admin"'})
    # Browsers attach Basic credentials to cross-site POSTs, so check where it came from
    if request.method not in ("GET", "HEAD"):
        origin = request.headers.get("origin")
        if not origin or urlsplit(origin).netloc != request.headers.get("host"):
            raise HTTPException(status_code=403, detail="Cross-site request refused")


def may_render_inline(mime_type: str) -> bool:
    mime = (mime_type or "").split(";")[0].strip().lower()
    return mime.startswith(_INLINE_PREFIXES) or mime in _INLINE_EXACT


class SecurityHeaders:
    """Plain ASGI, so streaming responses are not buffered or wrapped."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        extra = [(b"x-content-type-options", b"nosniff"),
                 # Link codes are secrets: never send them to other sites as a referrer
                 (b"referrer-policy", b"same-origin")]
        if scope["path"].startswith("/admin"):
            extra += [(b"x-frame-options", b"DENY"), (b"cache-control", b"no-store")]

        async def add(message):
            if message["type"] == "http.response.start":
                names = {name for name, _ in message["headers"]}
                message["headers"] = [*message["headers"], *(h for h in extra if h[0] not in names)]
            await send(message)

        await self.app(scope, receive, add)


def client_ip(request: Request) -> str:
    # Railway's edge sets X-Real-IP; fall back to the socket for local runs
    return request.headers.get("x-real-ip") or (request.client.host if request.client else "unknown")
