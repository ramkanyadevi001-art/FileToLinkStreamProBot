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
_INLINE_IMAGES = {"image/jpeg", "image/png", "image/gif", "image/webp"}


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
    return mime.startswith(_INLINE_PREFIXES) or mime in _INLINE_IMAGES


def client_ip(request: Request) -> str:
    # Railway's edge sets X-Real-IP; fall back to the socket for local runs
    return request.headers.get("x-real-ip") or (request.client.host if request.client else "unknown")
