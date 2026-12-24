import asyncio
import hashlib
import json
import logging
import mimetypes
import os
import re
from pathlib import Path
from urllib.parse import quote

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from config import (
    DOWNLOAD_DIR,
    REMOTE_SYNC_INTERVAL_DURATION,
    WEBUI_HOST,
    WEBUI_PORT,
)
from db import STORAGE_LOCAL, STORAGE_RCLONE
from progress import get_progress_snapshot
from rclone_manager import sync_storage_with_db

logger = logging.getLogger("downloader.webui")

_REPO_ROOT = Path(__file__).resolve().parent.parent
_STATIC_DIR = _REPO_ROOT / "webui" / "static"
_STATIC_ASSET_RE = re.compile(r'((?:href|src)=["\'])(/static/[^"\'?]+\.(?:css|js|svg))(["\'])')


def _compute_static_version(static_dir=_STATIC_DIR):
    """Computes a short content hash across all static CSS/JS/SVG assets for cache busting."""
    h = hashlib.sha256()
    if static_dir.is_dir():
        for path in sorted(static_dir.iterdir()):
            if path.is_file() and path.suffix in (".css", ".js", ".svg"):
                h.update(path.name.encode("utf-8"))
                h.update(b"\0")
                h.update(path.read_bytes())
                h.update(b"\0")
    return h.hexdigest()[:10]


def _render_index_html(static_dir=_STATIC_DIR):
    """Reads index.html and appends a content-hash query string to /static/*.css and *.js."""
    index_path = static_dir / "index.html"
    if not index_path.is_file():
        return None
    version = _compute_static_version(static_dir)
    raw = index_path.read_text(encoding="utf-8")
    return _STATIC_ASSET_RE.sub(rf"\1\2?v={version}\3", raw)


def _safe_local_path(download_dir, rel_path):
    base = os.path.realpath(download_dir)
    candidate = os.path.realpath(os.path.join(base, rel_path.lstrip("/")))
    if candidate != base and not candidate.startswith(base + os.sep):
        raise HTTPException(status_code=400, detail="Invalid file path")
    return candidate


def _guess_mime(file_name, db_mime=None):
    if db_mime:
        return db_mime
    if file_name:
        guessed, _ = mimetypes.guess_type(file_name)
        if guessed:
            return guessed
    return "application/octet-stream"


def _content_disposition(file_name, as_attachment):
    disposition = "attachment" if as_attachment else "inline"
    encoded = quote(file_name or "file")
    return f"{disposition}; filename*=UTF-8''{encoded}"


def create_app(
    db,
    rclone_manager=None,
    *,
    download_dir=DOWNLOAD_DIR,
    trigger_scan=None,
    trigger_retry=None,
    is_telegram_connected=None,
):
    app = FastAPI(title="telegram-scooper WebUI", docs_url="/api/docs")

    if _STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")

    @app.middleware("http")
    async def static_cache_control(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    @app.get("/")
    async def index():
        html = _render_index_html(_STATIC_DIR)
        if html is None:
            raise HTTPException(status_code=404, detail="WebUI static files not found")
        return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon():
        favicon_path = _STATIC_DIR / "favicon.svg"
        if not favicon_path.is_file():
            raise HTTPException(status_code=404, detail="Favicon not found")
        return FileResponse(
            str(favicon_path),
            media_type="image/svg+xml",
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/api/health")
    async def health():
        return {
            "ok": True,
            "rclone_enabled": bool(rclone_manager and rclone_manager.enabled),
            "telegram_connected": bool(is_telegram_connected() if is_telegram_connected else False),
        }

    @app.get("/api/stats")
    async def stats():
        data = db.get_stats()
        data["rclone_enabled"] = bool(rclone_manager and rclone_manager.enabled)
        data["rclone_remote"] = rclone_manager.remote if (rclone_manager and rclone_manager.enabled) else ""
        data["telegram_connected"] = bool(is_telegram_connected() if is_telegram_connected else False)
        data["remote_sync_interval_min"] = REMOTE_SYNC_INTERVAL_DURATION
        data["active_transfers"] = len(get_progress_snapshot())
        return data

    @app.get("/api/messages")
    async def list_messages(
        limit: int = Query(50, ge=1, le=200),
        before_id: int | None = Query(None),
        status: str | None = Query(None),
        q: str | None = Query(None),
        forward_from: str | None = Query(None),
        storage_type: str | None = Query(None),
        order: str = Query("desc", pattern="^(asc|desc)$"),
    ):
        rows = db.list_messages(
            limit=limit,
            before_id=before_id,
            status=status,
            query=q,
            forward_from=forward_from,
            storage_type=storage_type,
            order=order,
        )
        return {"messages": rows, "count": len(rows)}

    @app.get("/api/media/{message_id}/{source_message_id}")
    async def stream_media(
        message_id: int,
        source_message_id: int,
        request: Request,
        download: bool = Query(False),
    ):
        item = db.get_media_item(message_id, source_message_id)
        if not item or not item.get("file_name"):
            raise HTTPException(status_code=404, detail="Media item not found")

        file_name = item["file_name"]
        storage_type = item.get("storage_type") or STORAGE_LOCAL
        mime_type = _guess_mime(file_name, item.get("mime_type"))
        disposition = _content_disposition(file_name, download)

        if storage_type == STORAGE_RCLONE:
            if not (rclone_manager and rclone_manager.enabled):
                raise HTTPException(status_code=503, detail="rclone remote is not configured")
            rel_path = item.get("remote_path") or file_name
            upstream_url = rclone_manager.serve_url(rel_path)

            req_headers = {}
            if "range" in request.headers:
                req_headers["Range"] = request.headers["range"]

            client = httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=None))
            try:
                req = client.build_request("GET", upstream_url, headers=req_headers)
                upstream = await client.send(req, stream=True)
            except Exception as e:
                await client.aclose()
                logger.error(f"Failed to connect to internal rclone serve http: {e}")
                raise HTTPException(status_code=502, detail="Failed to reach rclone storage server")

            if upstream.status_code == 404:
                await upstream.aclose()
                await client.aclose()
                raise HTTPException(status_code=404, detail="File not found in remote storage")
            if upstream.status_code >= 400:
                code = upstream.status_code
                await upstream.aclose()
                await client.aclose()
                raise HTTPException(status_code=502, detail=f"Remote storage returned HTTP {code}")

            resp_headers = {
                "Content-Disposition": disposition,
                "Accept-Ranges": upstream.headers.get("accept-ranges", "bytes"),
                "Cache-Control": "private, max-age=86400",
            }
            for h in ("content-length", "content-range", "etag", "last-modified"):
                if h in upstream.headers:
                    resp_headers[h.title()] = upstream.headers[h]

            async def _iter_upstream():
                try:
                    async for chunk in upstream.aiter_bytes(chunk_size=64 * 1024):
                        yield chunk
                finally:
                    await upstream.aclose()
                    await client.aclose()

            return StreamingResponse(
                _iter_upstream(),
                status_code=upstream.status_code,
                media_type=mime_type,
                headers=resp_headers,
            )

        # Local file storage
        local_path = _safe_local_path(download_dir, file_name)
        if not os.path.isfile(local_path):
            raise HTTPException(status_code=404, detail="File not found on local disk")

        return FileResponse(
            local_path,
            media_type=mime_type,
            headers={
                "Content-Disposition": disposition,
                "Cache-Control": "private, max-age=86400",
            },
        )

    @app.delete("/api/media/{message_id}/{source_message_id}")
    async def delete_media(message_id: int, source_message_id: int):
        item = db.get_media_item(message_id, source_message_id)
        if not item:
            raise HTTPException(status_code=404, detail="Media item not found")

        file_name = item.get("file_name")
        storage_type = item.get("storage_type") or STORAGE_LOCAL
        file_deleted = False

        if file_name:
            if storage_type == STORAGE_RCLONE:
                if rclone_manager and rclone_manager.enabled:
                    rel_path = item.get("remote_path") or file_name
                    try:
                        file_deleted = await rclone_manager.delete_remote_file(rel_path)
                    except Exception as e:
                        raise HTTPException(status_code=502, detail=f"Failed to delete remote file: {e}")
            else:
                local_path = _safe_local_path(download_dir, file_name)
                if os.path.isfile(local_path):
                    os.remove(local_path)
                    file_deleted = True

        deleted_item, parent_deleted = db.delete_media_item(message_id, source_message_id)
        return {
            "ok": True,
            "file_deleted": file_deleted,
            "db_item_deleted": deleted_item is not None,
            "parent_message_deleted": parent_deleted,
        }

    @app.post("/api/messages/{message_id}/retry")
    async def retry_message(message_id: int):
        updated = db.request_retry(message_id)
        if not updated:
            raise HTTPException(status_code=404, detail="Message not found or already completed")

        triggered = False
        if trigger_retry:
            try:
                asyncio.create_task(trigger_retry(message_id))
                triggered = True
            except Exception as e:
                logger.warning(f"Failed to schedule immediate retry for {message_id}: {e}")

        return {"ok": True, "message_id": message_id, "triggered": triggered}

    @app.post("/api/actions/scan")
    async def action_scan():
        if not trigger_scan:
            return JSONResponse(
                status_code=503,
                content={"ok": False, "detail": "Telegram client is not connected (WebUI-only mode)"},
            )
        result = await trigger_scan()
        return {"ok": True, "result": result}

    @app.post("/api/actions/sync")
    async def action_sync(force: bool = Query(False)):
        summary = await sync_storage_with_db(
            db,
            rclone_manager=rclone_manager,
            download_dir=download_dir,
            force=force,
        )
        return {"ok": True, "summary": summary}

    @app.get("/api/progress")
    async def progress():
        return {"transfers": get_progress_snapshot()}

    @app.get("/api/events")
    async def events(request: Request):
        async def _stream():
            last_progress = None
            last_state_token = None
            idle_ticks = 0
            while True:
                if await request.is_disconnected():
                    break
                sent_any = False

                snapshot = get_progress_snapshot()
                progress_payload = json.dumps({"transfers": snapshot}, ensure_ascii=False)
                if progress_payload != last_progress or snapshot:
                    yield f"event: progress\ndata: {progress_payload}\n\n"
                    last_progress = progress_payload
                    sent_any = True

                tg_connected = bool(is_telegram_connected() if is_telegram_connected else False)
                db_rev = db.get_revision() if hasattr(db, "get_revision") else ""
                state_token = (db_rev, tg_connected)
                if last_state_token is None:
                    last_state_token = state_token
                    init_payload = json.dumps(
                        {"revision": db_rev, "telegram_connected": tg_connected},
                        ensure_ascii=False,
                    )
                    yield f"event: state\ndata: {init_payload}\n\n"
                    sent_any = True
                elif state_token != last_state_token:
                    last_state_token = state_token
                    update_payload = json.dumps(
                        {"revision": db_rev, "telegram_connected": tg_connected},
                        ensure_ascii=False,
                    )
                    yield f"event: update\ndata: {update_payload}\n\n"
                    sent_any = True

                if sent_any:
                    idle_ticks = 0
                else:
                    idle_ticks += 1
                    if idle_ticks >= 5:
                        yield ": keep-alive\n\n"
                        idle_ticks = 0
                await asyncio.sleep(1.0)

        return StreamingResponse(
            _stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    return app


async def run_webui_server(app, host=WEBUI_HOST, port=WEBUI_PORT):
    """Runs Uvicorn inside the current asyncio event loop."""
    import uvicorn

    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)
    logger.info(f"WebUI listening on http://{host}:{port}")
    await server.serve()
