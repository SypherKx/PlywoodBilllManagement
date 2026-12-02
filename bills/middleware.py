import time
from django.core.cache import cache
from django.http import HttpRequest, HttpResponse, JsonResponse


def get_client_ip(request: HttpRequest) -> str:
    """Return the client IP address, respecting reverse-proxy X-Forwarded-For."""
    xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if xff:
        first_ip = xff.split(",")[0].strip()
        if first_ip:
            return first_ip
    return request.META.get("REMOTE_ADDR", "unknown")


def _is_rate_limited(bucket: str, limit: int, window_seconds: int) -> tuple[bool, int]:
    """Sliding-window-lite fixed counter using Django cache. Returns (limited, retry_after)."""
    now = int(time.time())
    window_id = now // window_seconds
    key = f"rl:{bucket}:{window_id}"
    try:
        count = cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=window_seconds + 5)
        count = 1
    retry_after = max(1, (window_id + 1) * window_seconds - now)
    return count > limit, retry_after


def _rate_limit_response(request: HttpRequest, retry_after: int, message: str) -> HttpResponse:
    if request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.path in ("/upload-pdf/", "/returns/upload/"):
        resp = JsonResponse({"ok": False, "error": message}, status=429)
    else:
        resp = HttpResponse(message, status=429, content_type="text/plain; charset=utf-8")
    resp["Retry-After"] = str(retry_after)
    return resp


class SecurityHardeningMiddleware:
    """
    Protects against DDoS bursts, upload/export flooding, brute-force logins,
    and attaches defense-in-depth HTTP security & cache-control headers.
    """

    _CSP = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline' https://cdn.tailwindcss.com; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; "
        "img-src 'self' data: blob:; "
        "connect-src 'self'; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'"
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        path = request.path
        if not path.startswith("/static/"):
            ip = get_client_ip(request)

            limited, retry = _is_rate_limited(f"global:{ip}", limit=180, window_seconds=60)
            if limited:
                return _rate_limit_response(request, retry, "Too many requests. Please slow down.")

            if path == "/login/" and request.method == "POST":
                limited, retry = _is_rate_limited(f"login_post:{ip}", limit=15, window_seconds=60)
                if limited:
                    return _rate_limit_response(
                        request, retry, "Too many login attempts. Please wait a minute and try again."
                    )

            if path in ("/upload-pdf/", "/returns/upload/") and request.method == "POST":
                limited, retry = _is_rate_limited(f"upload:{ip}", limit=25, window_seconds=60)
                if limited:
                    return _rate_limit_response(
                        request, retry, "Upload rate limit reached. Please wait a moment before uploading more PDFs."
                    )

            if path in ("/report/export.pdf", "/reports/export.pdf", "/backup/download/"):
                limited, retry = _is_rate_limited(f"export:{ip}", limit=20, window_seconds=60)
                if limited:
                    return _rate_limit_response(
                        request, retry, "Too many export requests. Please wait a moment."
                    )

        response = self.get_response(request)

        response.setdefault("Content-Security-Policy", self._CSP)
        response.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        response.setdefault("X-Permitted-Cross-Domain-Policies", "none")
        response.setdefault("Cross-Origin-Opener-Policy", "same-origin")

        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and not path.startswith("/static/"):
            response["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
            response["Pragma"] = "no-cache"

        return response
