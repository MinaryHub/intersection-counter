"""FastAPI 실시간 웹 관제 서버 및 REST / MJPEG / WebSocket 엔드포인트."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import logging
import os
from pathlib import Path
import re
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, File, HTTPException, Query, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .models import IntersectionMode, SystemConfig, default_gates_for_mode
from .paths import get_resource_root, get_writable_root
from .pipeline import IntersectionPipeline
from .version import get_version_info, read_release_version

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("intersection.server")

RESOURCE_DIR = get_resource_root()
WRITABLE_DIR = get_writable_root()
STATIC_DIR = RESOURCE_DIR / "static"
UPLOAD_DIR = WRITABLE_DIR / "data" / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

_pipeline: IntersectionPipeline | None = None


def get_pipeline() -> IntersectionPipeline:
    if _pipeline is None:
        raise RuntimeError("Pipeline is not initialized")
    return _pipeline


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _pipeline
    _pipeline = IntersectionPipeline(WRITABLE_DIR)
    _pipeline.start()
    logger.info(
        "교차로 실시간 차량 카운팅 서버 시작 완료 (v%s, Data: %s)",
        read_release_version(),
        WRITABLE_DIR,
    )
    try:
        yield
    finally:
        if _pipeline is not None:
            _pipeline.stop()
            _pipeline = None


app = FastAPI(
    title="교차로 원거리 다방향 차량 카운팅 시스템",
    version=read_release_version(),
    lifespan=lifespan,
)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", include_in_schema=False)
async def root_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/favicon.ico", include_in_schema=False)
async def favicon_ico() -> FileResponse:
    ico_path = STATIC_DIR / "favicon.ico"
    if ico_path.is_file():
        return FileResponse(ico_path, media_type="image/x-icon")
    return FileResponse(STATIC_DIR / "favicon.svg", media_type="image/svg+xml")


@app.get("/manifest.webmanifest", include_in_schema=False)
async def web_manifest() -> FileResponse:
    return FileResponse(STATIC_DIR / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/api/config")
async def api_get_config() -> dict[str, Any]:
    p = get_pipeline()
    return p.get_config().to_dict()


@app.put("/api/config")
async def api_update_config(payload: dict[str, Any]) -> dict[str, Any]:
    p = get_pipeline()
    try:
        new_cfg = SystemConfig.from_dict(payload)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"잘못된 설정 형식입니다: {exc}") from exc
    applied = p.apply_config(new_cfg)
    return {"ok": True, "config": applied.to_dict()}


@app.post("/api/preset/{mode}")
async def api_apply_preset(
    mode: IntersectionMode,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if mode not in ("4way", "3way", "2way"):
        raise HTTPException(status_code=400, detail="지원되는 프리셋은 '4way', '3way', '2way'입니다.")
    from .models import default_perspective_quad
    from .perspective import recommended_ground_anchor_y, wrap_yaw_deg

    p = get_pipeline()
    cfg = p.get_config()
    if payload:
        if "camera_pitch_deg" in payload:
            cfg.perspective.camera_pitch_deg = max(8.0, min(88.5, float(payload["camera_pitch_deg"])))
            cfg.perspective.ground_anchor_y = recommended_ground_anchor_y(cfg.perspective.camera_pitch_deg)
        if "camera_yaw_deg" in payload:
            cfg.perspective.camera_yaw_deg = wrap_yaw_deg(float(payload["camera_yaw_deg"]))
        if "camera_roll_deg" in payload:
            cfg.perspective.camera_roll_deg = max(-30.0, min(30.0, float(payload["camera_roll_deg"])))
        elif "camera_pitch_deg" in payload or "camera_yaw_deg" in payload:
            cfg.perspective.camera_roll_deg = 0.0

    pitch = cfg.perspective.camera_pitch_deg
    yaw = cfg.perspective.camera_yaw_deg
    roll = cfg.perspective.camera_roll_deg
    zf = cfg.camera.zoom_factor
    zcx = cfg.camera.zoom_center_x
    zcy = cfg.camera.zoom_center_y
    cfg.intersection_mode = mode
    cfg.gates = default_gates_for_mode(
        mode,
        pitch_deg=pitch,
        yaw_deg=yaw,
        roll_deg=roll,
        zoom_factor=zf,
        zoom_center_x=zcx,
        zoom_center_y=zcy,
    )
    cfg.perspective.auto_quad_from_gates = True
    cfg.perspective.quad = default_perspective_quad(
        pitch,
        yaw,
        roll,
        zoom_factor=zf,
        zoom_center_x=zcx,
        zoom_center_y=zcy,
    )
    cfg.camera.simulator_pitch_deg = pitch
    cfg.camera.simulator_yaw_deg = yaw
    cfg.camera.simulator_roll_deg = roll
    cfg.movement_overrides = {}
    if cfg.camera.source_type == "simulator":
        cfg.camera.simulator_layout = mode
    applied = p.apply_config(cfg)
    return {"ok": True, "config": applied.to_dict()}


@app.post("/api/pause")
async def api_set_pause(payload: dict[str, Any]) -> dict[str, Any]:
    p = get_pipeline()
    paused = bool(payload.get("paused", False))
    p.set_paused(paused)
    return {"ok": True, "paused": paused}


@app.post("/api/reset")
async def api_reset_session() -> dict[str, Any]:
    p = get_pipeline()
    deleted = p.reset_current_session()
    return {"ok": True, "deleted_rows": deleted}


@app.get("/api/cameras")
async def api_list_cameras() -> dict[str, Any]:
    p = get_pipeline()
    cams = await asyncio.to_thread(p.list_cameras)
    return {"cameras": cams}


@app.get("/api/camera/channels")
async def api_list_camera_channels() -> dict[str, Any]:
    p = get_pipeline()
    channels = await asyncio.to_thread(p.list_camera_channels)
    return {"channels": channels}


@app.post("/api/camera/switch")
async def api_switch_camera(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    p = get_pipeline()
    body = payload or {}
    try:
        return await asyncio.to_thread(
            p.switch_camera,
            body.get("channel_id"),
            str(body.get("direction", "next")),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/camera/zoom")
async def api_set_camera_zoom(payload: dict[str, Any]) -> dict[str, Any]:
    p = get_pipeline()
    try:
        zoom_factor = float(payload.get("zoom_factor", 1.0))
        cx = payload.get("zoom_center_x")
        cy = payload.get("zoom_center_y")
        realign = payload.get("realign_gates")
        return await asyncio.to_thread(
            p.set_camera_zoom,
            zoom_factor,
            None if cx is None else float(cx),
            None if cy is None else float(cy),
            None if realign is None else bool(realign),
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"잘못된 줌 요청입니다: {exc}") from exc


@app.post("/api/upload-video")
async def api_upload_video(file: UploadFile = File(...)) -> dict[str, Any]:
    if not file.filename:
        raise HTTPException(status_code=400, detail="파일명이 없습니다.")
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", os.path.basename(file.filename))
    if not safe_name.lower().endswith((".mp4", ".avi", ".mov", ".mkv", ".webm")):
        safe_name += ".mp4"
    dest = UPLOAD_DIR / safe_name

    with open(dest, "wb") as out_f:
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            out_f.write(chunk)

    p = get_pipeline()
    cfg = p.get_config()
    cfg.camera.source_type = "file"
    cfg.camera.file_path = str(dest)
    applied = p.apply_config(cfg)
    return {"ok": True, "file_path": str(dest), "config": applied.to_dict()}


@app.get("/api/stats")
async def api_get_stats() -> dict[str, Any]:
    p = get_pipeline()
    return {
        "summary": p.db.get_live_summary(),
        "health": p.get_health_and_state(),
    }


@app.get("/api/sessions")
async def api_list_sessions() -> dict[str, Any]:
    p = get_pipeline()
    return {"sessions": p.db.list_sessions(), "active": p.get_config().session_name}


@app.get("/api/snapshot.jpg")
async def api_snapshot() -> Response:
    p = get_pipeline()
    jpg = await asyncio.to_thread(p.get_snapshot_jpeg)
    if jpg is None:
        raise HTTPException(status_code=503, detail="아직 수신된 카메라 프레임이 없습니다.")
    return Response(content=jpg, media_type="image/jpeg")


@app.get("/api/stream.mjpg")
async def api_mjpeg_stream() -> StreamingResponse:
    p = get_pipeline()

    async def frame_generator():
        p.register_viewer()
        last_seq = -1
        try:
            while True:
                jpg, seq = await asyncio.to_thread(p.wait_next_jpeg, last_seq, 0.8)
                if jpg is not None and seq != last_seq:
                    last_seq = seq
                    yield (
                        b"--frame\r\n"
                        b"Content-Type: image/jpeg\r\n"
                        b"Content-Length: " + str(len(jpg)).encode("ascii") + b"\r\n\r\n"
                        + jpg
                        + b"\r\n"
                    )
                else:
                    await asyncio.sleep(0.04)
        except asyncio.CancelledError:
            pass
        finally:
            p.unregister_viewer()

    return StreamingResponse(
        frame_generator(),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
    )


@app.websocket("/ws/live")
async def ws_live_telemetry(websocket: WebSocket) -> None:
    await websocket.accept()
    p = get_pipeline()
    try:
        while True:
            payload = {
                "summary": p.db.get_live_summary(),
                "health": p.get_health_and_state(),
            }
            await websocket.send_json(payload)
            await asyncio.sleep(0.35)
    except (WebSocketDisconnect, asyncio.CancelledError):
        return
    except Exception:
        return


@app.get("/api/export/csv")
async def api_export_csv(session: str | None = Query(default=None)) -> Response:
    p = get_pipeline()
    target_session = session or p.get_config().session_name
    data = await asyncio.to_thread(p.db.export_csv_bytes, target_session)
    encoded_name = quote(f"{target_session}_교통량조사.csv")
    return Response(
        content=data,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{encoded_name}",
        },
    )


@app.get("/api/export/xlsx")
async def api_export_xlsx(session: str | None = Query(default=None)) -> Response:
    p = get_pipeline()
    target_session = session or p.get_config().session_name
    data = await asyncio.to_thread(p.db.export_xlsx_bytes, target_session)
    encoded_name = quote(f"{target_session}_교통량보고서.xlsx")
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{encoded_name}",
        },
    )


@app.get("/api/version")
async def api_get_version() -> dict[str, Any]:
    p = get_pipeline()
    return {
        **get_version_info(),
        "bangdb_version": p.db.client.version,
        "update": p.updater.get_status(),
    }


@app.get("/api/update/status")
async def api_update_status() -> dict[str, Any]:
    p = get_pipeline()
    return p.updater.get_status()


@app.post("/api/update/check")
async def api_update_check() -> dict[str, Any]:
    p = get_pipeline()
    status = await asyncio.to_thread(p.updater.check_for_updates)
    return {"ok": True, "status": status}


@app.put("/api/update/preferences")
async def api_update_preferences(payload: dict[str, Any]) -> dict[str, Any]:
    p = get_pipeline()
    status = await asyncio.to_thread(p.updater.update_preferences, payload)
    return {"ok": True, "status": status}


@app.post("/api/update/apply")
async def api_update_apply() -> dict[str, Any]:
    p = get_pipeline()
    result = await asyncio.to_thread(p.updater.apply_update, None, True)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=str(result.get("error", "업데이트 실패")))
    return result

