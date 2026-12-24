"""
High-throughput file download service for Multition Academic Publishing.

Supports:
- Strong ETag & Last-Modified conditional requests (instant HTTP 304 Not Modified)
- CDN / browser Cache-Control headers for public templates & published PDFs
- Strict private/no-store headers for confidential portal manuscripts
- Zero-copy reverse-proxy offload via Nginx X-Accel-Redirect or Apache/Caddy X-Sendfile
- Streaming FileResponse fallback with Accept-Ranges and Content-Length
"""

from __future__ import annotations

import hashlib
import os
from email.utils import formatdate, parsedate_to_datetime

from django.conf import settings
from django.http import FileResponse, Http404, HttpResponse, HttpResponseNotModified


def _compute_file_etag(file_field) -> tuple[str, float | None, int | None]:
    """Build a strong, fast ETag from storage path, file size, and modification time without reading full bytes."""
    name = getattr(file_field, 'name', '') or ''
    size = None
    mtime = None
    try:
        path = file_field.path
        st = os.stat(path)
        size = st.st_size
        mtime = st.st_mtime
    except Exception:
        try:
            size = file_field.size
        except Exception:
            size = 0

    raw = f'{name}:{size}:{int(mtime) if mtime is not None else 0}'.encode('utf-8')
    digest = hashlib.sha256(raw).hexdigest()[:24]
    return f'"{digest}"', mtime, size


def _is_not_modified(request, etag: str, mtime: float | None) -> bool:
    inm = (request.META.get('HTTP_IF_NONE_MATCH') or '').strip()
    if inm:
        # Handle comma-separated ETag lists or weak ETags (W/"...")
        tokens = [t.strip().removeprefix('W/') for t in inm.split(',')]
        if '*' in tokens or etag in tokens:
            return True

    ims = (request.META.get('HTTP_IF_MODIFIED_SINCE') or '').strip()
    if ims and mtime is not None:
        try:
            ims_dt = parsedate_to_datetime(ims)
            if int(mtime) <= int(ims_dt.timestamp()):
                return True
        except Exception:
            pass
    return False


def _apply_cache_and_download_headers(
    response: HttpResponse,
    *,
    filename: str,
    as_attachment: bool,
    is_public: bool,
    cache_max_age: int,
    etag: str,
    mtime: float | None,
    size: int | None,
) -> HttpResponse:
    disposition = 'attachment' if as_attachment else 'inline'
    safe_name = filename.replace('"', '').replace('\r', '').replace('\n', '')
    response['Content-Disposition'] = f'{disposition}; filename="{safe_name}"'
    response['ETag'] = etag
    response['Accept-Ranges'] = 'bytes'
    if mtime is not None:
        response['Last-Modified'] = formatdate(mtime, usegmt=True)
    if size is not None:
        response['Content-Length'] = str(size)

    if is_public:
        response['Cache-Control'] = f'public, max-age={cache_max_age}, stale-while-revalidate=86400'
    else:
        response['Cache-Control'] = 'private, no-store, max-age=0'
        response['Pragma'] = 'no-cache'
    return response


def build_high_throughput_file_response(
    request,
    file_field,
    *,
    filename: str,
    content_type: str,
    as_attachment: bool = True,
    is_public: bool = True,
    cache_max_age: int = 3600,
) -> HttpResponse:
    """
    Serve a Django FileField with HTTP 304 conditional caching and optional zero-copy
    Nginx X-Accel-Redirect / Apache X-Sendfile offload for heavy download traffic.
    """
    if not file_field or not getattr(file_field, 'name', ''):
        raise Http404('Requested file is not available.')

    etag, mtime, size = _compute_file_etag(file_field)

    # 1. Instant 304 Not Modified (zero disk I/O and zero bandwidth)
    if is_public and _is_not_modified(request, etag, mtime):
        resp_304 = HttpResponseNotModified()
        resp_304['ETag'] = etag
        if mtime is not None:
            resp_304['Last-Modified'] = formatdate(mtime, usegmt=True)
        resp_304['Cache-Control'] = f'public, max-age={cache_max_age}, stale-while-revalidate=86400'
        return resp_304

    # 2. Zero-copy Nginx X-Accel-Redirect offload when enabled in production
    nginx_prefix = (getattr(settings, 'MULTITION_NGINX_MEDIA_INTERNAL_PREFIX', '') or '').strip()
    if nginx_prefix:
        rel_path = file_field.name.lstrip('/')
        internal_uri = f'{nginx_prefix.rstrip("/")}/{rel_path}'
        resp = HttpResponse(content_type=content_type)
        resp['X-Accel-Redirect'] = internal_uri
        return _apply_cache_and_download_headers(
            resp,
            filename=filename,
            as_attachment=as_attachment,
            is_public=is_public,
            cache_max_age=cache_max_age,
            etag=etag,
            mtime=mtime,
            size=size,
        )

    # 3. Zero-copy Apache/Caddy X-Sendfile offload when enabled in production
    if getattr(settings, 'MULTITION_ENABLE_XSENDFILE', False):
        try:
            abs_path = file_field.path
            resp = HttpResponse(content_type=content_type)
            resp['X-Sendfile'] = abs_path
            return _apply_cache_and_download_headers(
                resp,
                filename=filename,
                as_attachment=as_attachment,
                is_public=is_public,
                cache_max_age=cache_max_age,
                etag=etag,
                mtime=mtime,
                size=size,
            )
        except Exception:
            pass

    # 4. Streaming FileResponse fallback (reads in chunks, never loads whole file into RAM)
    try:
        file_field.open('rb')
    except FileNotFoundError as exc:
        raise Http404('Requested file could not be located on storage.') from exc

    resp = FileResponse(
        file_field,
        as_attachment=as_attachment,
        filename=filename,
        content_type=content_type,
    )
    return _apply_cache_and_download_headers(
        resp,
        filename=filename,
        as_attachment=as_attachment,
        is_public=is_public,
        cache_max_age=cache_max_age,
        etag=etag,
        mtime=mtime,
        size=size,
    )
