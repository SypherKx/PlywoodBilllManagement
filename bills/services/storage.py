"""Storage abstraction for PDF files.

Supports local persistent/cache disk (`PRIVATE_STORAGE_ROOT`) and optional
Supabase Storage (via REST API) for stateless cloud deployments.
"""

import logging
import urllib.error
import urllib.request
from pathlib import Path

from django.conf import settings

logger = logging.getLogger(__name__)


def is_supabase_storage_enabled() -> bool:
    return bool(
        getattr(settings, "SUPABASE_URL", "")
        and getattr(settings, "SUPABASE_SERVICE_ROLE_KEY", "")
        and getattr(settings, "SUPABASE_STORAGE_BUCKET", "")
    )


def _supabase_object_url(rel_path: str) -> str:
    base = settings.SUPABASE_URL.rstrip("/")
    bucket = settings.SUPABASE_STORAGE_BUCKET.strip("/")
    key = rel_path.lstrip("/")
    return f"{base}/storage/v1/object/{bucket}/{key}"


def _supabase_headers(content_type: str | None = None) -> dict[str, str]:
    key = settings.SUPABASE_SERVICE_ROLE_KEY
    headers = {
        "Authorization": f"Bearer {key}",
        "apikey": key,
    }
    if content_type:
        headers["Content-Type"] = content_type
    return headers


def save_pdf_bytes(rel_path: str, file_bytes: bytes) -> Path:
    """Save PDF bytes to local cache and (if configured) upload to Supabase Storage."""
    dest_path: Path = settings.PRIVATE_STORAGE_ROOT / rel_path
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    if not dest_path.exists():
        dest_path.write_bytes(file_bytes)

    if is_supabase_storage_enabled():
        url = _supabase_object_url(rel_path)
        headers = _supabase_headers("application/pdf")
        headers["x-upsert"] = "true"
        req = urllib.request.Request(url, data=file_bytes, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                if resp.status not in (200, 201):
                    logger.warning("Unexpected Supabase Storage upload status=%s for %s", resp.status, rel_path)
        except urllib.error.HTTPError as exc:
            logger.error("Supabase Storage upload failed status=%s path=%s", exc.code, rel_path)
            raise RuntimeError(f"Cloud storage upload failed (HTTP {exc.code}).") from exc
        except urllib.error.URLError as exc:
            logger.error("Supabase Storage upload network error path=%s: %s", rel_path, exc.reason)
            raise RuntimeError("Could not reach cloud storage to save PDF.") from exc

    return dest_path


def ensure_local_pdf(rel_path: str) -> Path | None:
    """Return local Path to PDF, downloading from Supabase Storage if missing locally."""
    local_path: Path = settings.PRIVATE_STORAGE_ROOT / rel_path
    if local_path.exists():
        return local_path

    if not is_supabase_storage_enabled():
        return None

    url = _supabase_object_url(rel_path)
    req = urllib.request.Request(url, headers=_supabase_headers(), method="GET")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            if resp.status == 200:
                data = resp.read()
                local_path.parent.mkdir(parents=True, exist_ok=True)
                local_path.write_bytes(data)
                return local_path
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            logger.warning("Supabase Storage download error status=%s path=%s", exc.code, rel_path)
    except urllib.error.URLError as exc:
        logger.warning("Supabase Storage download network error path=%s: %s", rel_path, exc.reason)

    return None


def delete_pdf_file(rel_path: str) -> None:
    """Delete PDF from local cache and (if configured) from Supabase Storage."""
    local_path: Path = settings.PRIVATE_STORAGE_ROOT / rel_path
    if local_path.exists():
        local_path.unlink()

    if is_supabase_storage_enabled():
        url = _supabase_object_url(rel_path)
        req = urllib.request.Request(url, headers=_supabase_headers(), method="DELETE")
        try:
            with urllib.request.urlopen(req, timeout=15):
                pass
        except (urllib.error.HTTPError, urllib.error.URLError) as exc:
            logger.warning("Supabase Storage delete warning path=%s: %s", rel_path, exc)
