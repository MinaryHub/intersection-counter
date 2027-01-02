"""실시간 교차로 차량 분석 메인 파이프라인 오케스트레이터.

장시간(수 시간 ~ 수 일) 연속 가동 안정성 아키텍처:
1. 무브라우저 절전 렌더링(Headless Zero-Waste): 대시보드 영상 스트림을 보고 있는 브라우저가 없을 때는
   프레임 복사·오버레이 드로잉·JPEG 압축을 완전히 생략하여 CPU 발열과 부하를 30~40% 절감한다.
2. 캡처 스레드와 추론/추적 스레드를 분리하여 USB 캡처보드 지연 및 프레임 드롭을 방지한다.
3. 주기적 메모리 가비지 컬렉션(GC), 프로세스 RSS 메모리·CPU·디스크 여유 공간 텔레메트리를 수집한다.
"""

from __future__ import annotations

import gc
import logging
from pathlib import Path
import shutil
import threading
import time
from typing import Any

import cv2
import numpy as np
import psutil

from .capture import ResilientVideoCapture, discover_usb_cameras
import os
from .counter import IntersectionCounter
from .database import TrafficDatabase
from .detector import VehicleONNXDetector, compute_effective_roi
from .models import (
    VEHICLE_COLORS_BGR,
    SystemConfig,
    VehicleClassKey,
    default_gates_for_mode,
    default_perspective_quad,
)
from .perspective import recommended_ground_anchor_y
from .tracker import ByteTracker, TrackedVehicle
from .updater import RESTART_EXIT_CODE, AutoUpdateManager
from .version import get_version_info

logger = logging.getLogger("intersection.pipeline")

CLASS_TAG_EN: dict[str, str] = {
    "car": "CAR",
    "bus": "BUS",
    "truck": "TRUCK",
    "motorcycle": "MOTO",
}

SIM_CAMERA_CHANNELS: list[tuple[str, str, float, float, float]] = [
    ("sim:0", "CAM-1 표준 고지대 (32° / -8°)", 32.0, -8.0, 0.0),
    ("sim:1", "CAM-2 좌측 코너 대각 (28° / -45°)", 28.0, -45.0, 0.0),
    ("sim:2", "CAM-3 도로 정면 종방향 (24° / -90°)", 24.0, -90.0, 0.0),
    ("sim:3", "CAM-4 우측 코너 대각 (28° / +45°)", 28.0, 45.0, 0.0),
    ("sim:4", "CAM-5 고층 급경사 (74° / 0°)", 74.0, 0.0, 0.0),
]


class IntersectionPipeline:
    """캡처 -> 검출 -> 추적 -> 방향 카운팅 -> DB 영구 저장 통합 엔진."""

    def __init__(self, base_dir: str | Path) -> None:
        self.base_dir = Path(base_dir)
        env_data_dir = os.environ.get("INTERSECTION_DATA_DIR", "").strip()
        self.data_dir = Path(env_data_dir) if env_data_dir else (self.base_dir / "data")
        self.models_dir = self.base_dir / "models"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.models_dir.mkdir(parents=True, exist_ok=True)

        self.db = TrafficDatabase(
            self.data_dir / "traffic_counts.bangdb",
            preferred_port=None if env_data_dir else 18080,
            enable_scheduled_backup=not bool(env_data_dir),
        )
        saved_cfg = self.db.load_system_config()
        if saved_cfg is None:
            saved_cfg = SystemConfig(
                session_name="교차로 교통량 조사 #1",
                intersection_mode="4way",
                gates=default_gates_for_mode("4way"),
            )
            self.db.save_system_config(saved_cfg)
        else:
            self.db.hydrate_session(saved_cfg.session_name)

        self._cfg = saved_cfg
        self._cfg_lock = threading.Lock()

        self.capture = ResilientVideoCapture(self._cfg.camera)
        self.detector = VehicleONNXDetector(self.models_dir)
        self.counter = IntersectionCounter(self._cfg)
        self.tracker = ByteTracker(
            high_thresh=self._cfg.inference.conf_threshold,
            low_thresh=self._cfg.inference.low_conf_threshold,
            max_lost_frames=self._cfg.inference.max_lost_frames,
            min_hits=self._cfg.inference.min_track_frames,
            ground_anchor_y=self._cfg.perspective.ground_anchor_y,
            homography=self.counter.homography,
            camera_roll_deg=self._cfg.perspective.camera_roll_deg,
        )
        from .paths import get_resource_root

        self.updater = AutoUpdateManager(
            root_dir=get_resource_root(),
            load_prefs_fn=lambda: self.db.load_json_setting("update_preferences"),
            save_prefs_fn=lambda d: self.db.save_json_setting("update_preferences", d),
            on_log_fn=self.db.log_event,
            request_restart_fn=self.schedule_graceful_restart,
        )

        self._running = False
        self._paused = False
        self._worker_thread: threading.Thread | None = None
        self._started_at = time.time()

        # 실시간 MJPEG 스트림 시청자 수 및 최신 인코딩 JPEG 버퍼
        self._viewer_lock = threading.Lock()
        self._viewer_count = 0
        self._jpeg_cond = threading.Condition()
        self._latest_jpeg: bytes | None = None
        self._latest_jpeg_seq: int = 0
        self._latest_raw_frame: np.ndarray | None = None

        # 실시간 트랙 스냅샷 (브라우저 HTML5 Canvas 한글 오버레이용 정규화 좌표)
        self._overlay_lock = threading.Lock()
        self._live_tracks_overlay: list[dict[str, Any]] = []
        self._effective_roi: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0)

        # 성능 및 시스템 헬스 지표
        self.infer_fps: float = 0.0
        self.infer_latency_ms: float = 0.0
        self.active_track_count: int = 0
        self.total_frames_processed: int = 0
        self._proc = psutil.Process()
        self._proc.cpu_percent(interval=None)
        self._cached_health: dict[str, Any] = {}
        self._last_health_ts: float = 0.0

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._started_at = time.time()
        vinfo = get_version_info()
        self.db.log_event(
            "INFO",
            f"분석 파이프라인 가동 시작 ({vinfo['display_version']}, 세션: {self._cfg.session_name})",
        )
        self.capture.start()
        self.updater.start()
        self._worker_thread = threading.Thread(
            target=self._process_loop, name="InferenceTrackerThread", daemon=True
        )
        self._worker_thread.start()

    def stop(self) -> None:
        if not self._running:
            return
        self._running = False
        self.updater.stop()
        self.capture.stop()
        with self._jpeg_cond:
            self._jpeg_cond.notify_all()
        if self._worker_thread and self._worker_thread.is_alive():
            self._worker_thread.join(timeout=3.0)
        self.db.log_event("INFO", "분석 파이프라인 정상 종료")
        self.db.close()

    def schedule_graceful_restart(self) -> None:
        """HTTP 응답 반환 직후 BangDB WAL을 안전하게 플러시하고 런처 재기동 코드(42)로 종료한다."""

        def _restart_worker() -> None:
            time.sleep(0.8)
            try:
                self.stop()
            finally:
                os._exit(RESTART_EXIT_CODE)

        threading.Thread(target=_restart_worker, name="UpdateRestartThread", daemon=True).start()

    def set_paused(self, paused: bool) -> None:
        self._paused = paused
        self.db.log_event("INFO", "카운팅 일시정지" if paused else "카운팅 재개")

    def get_config(self) -> SystemConfig:
        with self._cfg_lock:
            return SystemConfig.from_dict(self._cfg.to_dict())

    def apply_config(self, new_cfg: SystemConfig) -> SystemConfig:
        """운용 중 무중단으로 게이트·원근 호모그래피·ROI·카메라·추론 설정을 핫리로드하고 영구 저장한다."""
        with self._cfg_lock:
            prev_source = (
                self._cfg.camera.source_type,
                self._cfg.camera.usb_index,
                self._cfg.camera.file_path,
                self._cfg.camera.rtsp_url,
                self._cfg.camera.simulator_layout,
                round(self._cfg.camera.simulator_pitch_deg, 1),
                round(self._cfg.camera.simulator_yaw_deg, 1),
                round(self._cfg.camera.simulator_roll_deg, 1),
                round(self._cfg.camera.zoom_factor, 2),
                round(self._cfg.camera.zoom_center_x, 2),
                round(self._cfg.camera.zoom_center_y, 2),
            )
            if new_cfg.camera.source_type == "simulator":
                new_cfg.camera.simulator_pitch_deg = new_cfg.perspective.camera_pitch_deg
                new_cfg.camera.simulator_yaw_deg = new_cfg.perspective.camera_yaw_deg
                new_cfg.camera.simulator_roll_deg = new_cfg.perspective.camera_roll_deg
            new_source = (
                new_cfg.camera.source_type,
                new_cfg.camera.usb_index,
                new_cfg.camera.file_path,
                new_cfg.camera.rtsp_url,
                new_cfg.camera.simulator_layout,
                round(new_cfg.camera.simulator_pitch_deg, 1),
                round(new_cfg.camera.simulator_yaw_deg, 1),
                round(new_cfg.camera.simulator_roll_deg, 1),
                round(new_cfg.camera.zoom_factor, 2),
                round(new_cfg.camera.zoom_center_x, 2),
                round(new_cfg.camera.zoom_center_y, 2),
            )
            self._cfg = new_cfg
            self.counter.update_config(new_cfg)
            self.tracker.configure(
                high_thresh=new_cfg.inference.conf_threshold,
                low_thresh=new_cfg.inference.low_conf_threshold,
                max_lost_frames=new_cfg.inference.max_lost_frames,
                min_hits=new_cfg.inference.min_track_frames,
                ground_anchor_y=new_cfg.perspective.ground_anchor_y,
                homography=self.counter.homography,
                camera_roll_deg=new_cfg.perspective.camera_roll_deg,
            )
            if prev_source != new_source:
                self.tracker.reset()
                self.counter.reset_states()

        self.capture.update_config(new_cfg.camera)
        self.db.save_system_config(new_cfg)
        self.db.log_event(
            "INFO",
            f"설정 업데이트 적용 (모드: {new_cfg.intersection_mode}, 부각: {new_cfg.perspective.camera_pitch_deg:.0f}°, 방위각: {new_cfg.perspective.camera_yaw_deg:.0f}°, 기울기: {new_cfg.perspective.camera_roll_deg:.0f}°, 줌: {new_cfg.camera.zoom_factor:.1f}x)",
        )
        return new_cfg

    def reset_current_session(self) -> int:
        with self._cfg_lock:
            sname = self._cfg.session_name
        self.counter.reset_states()
        return self.db.reset_session_data(sname)

    def register_viewer(self) -> None:
        with self._viewer_lock:
            self._viewer_count += 1

    def unregister_viewer(self) -> None:
        with self._viewer_lock:
            self._viewer_count = max(0, self._viewer_count - 1)

    @property
    def viewer_count(self) -> int:
        with self._viewer_lock:
            return self._viewer_count

    def wait_next_jpeg(self, last_seq: int, timeout: float = 1.0) -> tuple[bytes | None, int]:
        with self._jpeg_cond:
            if self._latest_jpeg_seq == last_seq:
                self._jpeg_cond.wait(timeout=timeout)
            return self._latest_jpeg, self._latest_jpeg_seq

    def get_snapshot_jpeg(self) -> bytes | None:
        """시청자가 없던 상태에서도 즉시 정지 스냅샷 이미지를 요청할 수 있도록 지원."""
        if self._latest_jpeg is not None and self.viewer_count > 0:
            return self._latest_jpeg
        raw = self._latest_raw_frame
        if raw is None:
            cap_frame = self.capture.get_latest()
            if cap_frame is not None:
                raw = cap_frame.frame
        if raw is None:
            return None
        ok, enc = cv2.imencode(".jpg", raw, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
        return enc.tobytes() if ok else None

    def get_health_and_state(self) -> dict[str, Any]:
        """시스템 자원(CPU/RAM/디스크/가동시간/FPS) 및 실시간 원근·트랙·줌 오버레이 상태를 반환한다."""
        now = time.monotonic()
        if now - self._last_health_ts >= 1.5 or not self._cached_health:
            mem_mb = round(self._proc.memory_info().rss / (1024 * 1024), 1)
            cpu_pct = round(self._proc.cpu_percent(interval=None), 1)
            disk_usage = shutil.disk_usage(self.data_dir)
            disk_free_gb = round(disk_usage.free / (1024**3), 2)
            db_tele = self.db.get_engine_telemetry()
            self._cached_health = {
                "cpu_percent": cpu_pct,
                "memory_rss_mb": mem_mb,
                "disk_free_gb": disk_free_gb,
                **db_tele,
            }
            self._last_health_ts = now

        with self._overlay_lock:
            tracks_snapshot = list(self._live_tracks_overlay)
            eff_roi = list(self._effective_roi)

        with self._cfg_lock:
            p_cfg = self._cfg.perspective
            c_cfg = self._cfg.camera

        ust = self.updater.get_status()
        return {
            "app_version": ust["current_version"],
            "display_version": ust["version_info"]["display_version"],
            "update_available": ust["update_available"],
            "latest_version": ust["latest_version"],
            "uptime_sec": int(time.time() - self._started_at),
            "paused": self._paused,
            "camera_connected": self.capture.connected,
            "camera_status": self.capture.status_message,
            "camera_reconnects": self.capture.reconnect_count,
            "camera_zoom_factor": c_cfg.zoom_factor,
            "camera_zoom_center": [c_cfg.zoom_center_x, c_cfg.zoom_center_y],
            "active_channel_id": c_cfg.active_channel_id,
            "capture_fps": self.capture.capture_fps,
            "infer_fps": self.infer_fps,
            "infer_latency_ms": self.infer_latency_ms,
            "resolution": list(self.capture.active_resolution),
            "active_tracks": self.active_track_count,
            "inside_intersection": self.counter.active_inside_count,
            "viewer_count": self.viewer_count,
            "headless_power_save": self.viewer_count == 0,
            "effective_roi": eff_roi,
            "centroid": list(self.counter.centroid),
            "perspective_enabled": p_cfg.enabled,
            "camera_pitch_deg": p_cfg.camera_pitch_deg,
            "camera_yaw_deg": p_cfg.camera_yaw_deg,
            "camera_roll_deg": p_cfg.camera_roll_deg,
            "ground_anchor_y": p_cfg.ground_anchor_y,
            "perspective_quad": list(self.counter.effective_quad),
            "perspective_grid": list(self.counter.ground_grid_lines),
            "route_movements": dict(self.counter.route_movements),
            "live_tracks": tracks_snapshot,
            **self._cached_health,
        }

    def list_cameras(self) -> list[dict[str, Any]]:
        return discover_usb_cameras()

    def _resolve_active_channel_id(self, cfg: SystemConfig) -> str:
        src = cfg.camera.source_type
        if src == "usb":
            return f"usb:{cfg.camera.usb_index}"
        if src == "rtsp":
            return "rtsp:0"
        if src == "file":
            return "file:0"
        # 시뮬레이터: 저장된 active_channel_id가 일치하면 우선 사용, 아니면 각도가 일치하는 채널 탐색
        for cid, _, pitch, yaw, roll in SIM_CAMERA_CHANNELS:
            if (
                abs(cfg.perspective.camera_pitch_deg - pitch) <= 0.6
                and abs(cfg.perspective.camera_yaw_deg - yaw) <= 0.6
                and abs(cfg.perspective.camera_roll_deg - roll) <= 0.6
            ):
                return cid
        if cfg.camera.active_channel_id.startswith("sim:"):
            return cfg.camera.active_channel_id
        return "sim:0"

    def list_camera_channels(self) -> list[dict[str, Any]]:
        """연결된 USB 장치 · 설정된 RTSP/파일 · 5종 다각도 CCTV 시뮬레이터 채널 목록을 반환한다."""
        cfg = self.get_config()
        active_id = self._resolve_active_channel_id(cfg)
        channels: list[dict[str, Any]] = []

        for d in discover_usb_cameras():
            cid = f"usb:{d['index']}"
            channels.append(
                {
                    "id": cid,
                    "label": f"USB #{d['index']} · {d['label']}",
                    "source_type": "usb",
                    "usb_index": int(d["index"]),
                    "active": active_id == cid,
                }
            )

        if cfg.camera.rtsp_url.strip():
            channels.append(
                {
                    "id": "rtsp:0",
                    "label": f"RTSP 스트림 · {cfg.camera.rtsp_url.strip()[:36]}",
                    "source_type": "rtsp",
                    "active": active_id == "rtsp:0",
                }
            )

        if cfg.camera.file_path.strip():
            fname = os.path.basename(cfg.camera.file_path.strip())
            channels.append(
                {
                    "id": "file:0",
                    "label": f"동영상 파일 · {fname}",
                    "source_type": "file",
                    "active": active_id == "file:0",
                }
            )

        for cid, label, pitch, yaw, roll in SIM_CAMERA_CHANNELS:
            channels.append(
                {
                    "id": cid,
                    "label": label,
                    "source_type": "simulator",
                    "pitch_deg": pitch,
                    "yaw_deg": yaw,
                    "roll_deg": roll,
                    "active": active_id == cid,
                }
            )

        return channels

    def switch_camera(
        self, channel_id: str | None = None, direction: str = "next"
    ) -> dict[str, Any]:
        """원클릭으로 다음 카메라 장치/CCTV 채널로 순환 전환하거나 특정 채널로 즉시 전환한다."""
        cfg = self.get_config()
        channels = self.list_camera_channels()
        chosen: dict[str, Any] | None = None

        if channel_id and channel_id not in ("next", "prev"):
            for ch in channels:
                if ch["id"] == channel_id:
                    chosen = ch
                    break
            if chosen is None and channel_id.startswith("usb:"):
                try:
                    u_idx = int(channel_id.split(":", 1)[1])
                except ValueError:
                    u_idx = 0
                chosen = {
                    "id": f"usb:{u_idx}",
                    "label": f"USB 장치 #{u_idx}",
                    "source_type": "usb",
                    "usb_index": u_idx,
                    "active": True,
                }
            if chosen is None:
                raise ValueError(f"알 수 없는 카메라 채널입니다: {channel_id}")
        else:
            step = -1 if (channel_id == "prev" or direction == "prev") else 1
            hw_channels = [c for c in channels if c["source_type"] != "simulator"]
            sim_channels = [c for c in channels if c["source_type"] == "simulator"]
            if len(hw_channels) == 0:
                pool = sim_channels
            elif cfg.camera.source_type != "simulator" and len(hw_channels) >= 2:
                pool = hw_channels
            else:
                pool = channels
            curr_idx = next((i for i, c in enumerate(pool) if c.get("active")), -1)
            chosen = pool[(curr_idx + step) % len(pool)]

        src = chosen["source_type"]
        cfg.camera.active_channel_id = chosen["id"]
        if src == "usb":
            cfg.camera.source_type = "usb"
            cfg.camera.usb_index = int(chosen.get("usb_index", 0))
        elif src == "rtsp":
            cfg.camera.source_type = "rtsp"
        elif src == "file":
            cfg.camera.source_type = "file"
        else:
            pitch = float(chosen.get("pitch_deg", 32.0))
            yaw = float(chosen.get("yaw_deg", -8.0))
            roll = float(chosen.get("roll_deg", 0.0))
            mode = cfg.intersection_mode if cfg.intersection_mode in ("4way", "3way", "2way") else "4way"
            cfg.camera.source_type = "simulator"
            cfg.camera.simulator_layout = mode
            cfg.camera.simulator_pitch_deg = pitch
            cfg.camera.simulator_yaw_deg = yaw
            cfg.camera.simulator_roll_deg = roll
            cfg.perspective.camera_pitch_deg = pitch
            cfg.perspective.camera_yaw_deg = yaw
            cfg.perspective.camera_roll_deg = roll
            cfg.perspective.ground_anchor_y = recommended_ground_anchor_y(pitch)
            cfg.perspective.auto_quad_from_gates = True
            cfg.gates = default_gates_for_mode(
                mode,
                pitch_deg=pitch,
                yaw_deg=yaw,
                roll_deg=roll,
                zoom_factor=cfg.camera.zoom_factor,
                zoom_center_x=cfg.camera.zoom_center_x,
                zoom_center_y=cfg.camera.zoom_center_y,
            )
            cfg.perspective.quad = default_perspective_quad(
                pitch,
                yaw,
                roll,
                zoom_factor=cfg.camera.zoom_factor,
                zoom_center_x=cfg.camera.zoom_center_x,
                zoom_center_y=cfg.camera.zoom_center_y,
            )

        applied = self.apply_config(cfg)
        updated_channels = self.list_camera_channels()
        active_ch = next((c for c in updated_channels if c["id"] == chosen["id"]), {**chosen, "active": True})
        return {
            "ok": True,
            "active_channel": active_ch,
            "channels": updated_channels,
            "config": applied.to_dict(),
        }

    def set_camera_zoom(
        self,
        zoom_factor: float,
        center_x: float | None = None,
        center_y: float | None = None,
        realign_gates: bool | None = None,
    ) -> dict[str, Any]:
        """센서 크롭(실제 카메라) 또는 3D 광학 줌(시뮬레이터) 배율과 중심 좌표를 실시간 조정한다."""
        cfg = self.get_config()
        z = round(max(1.0, min(5.0, float(zoom_factor))), 3)
        if z <= 1.01:
            z = 1.0
            cx, cy = 0.5, 0.5
        else:
            cx = round(
                max(0.05, min(0.95, float(cfg.camera.zoom_center_x if center_x is None else center_x))),
                4,
            )
            cy = round(
                max(0.05, min(0.95, float(cfg.camera.zoom_center_y if center_y is None else center_y))),
                4,
            )

        cfg.camera.zoom_factor = z
        cfg.camera.zoom_center_x = cx
        cfg.camera.zoom_center_y = cy

        should_realign = (
            realign_gates is True
            or (
                realign_gates is None
                and cfg.camera.source_type == "simulator"
                and cfg.intersection_mode in ("4way", "3way", "2way")
            )
        )
        if should_realign and cfg.intersection_mode in ("4way", "3way", "2way"):
            p = cfg.perspective
            cfg.gates = default_gates_for_mode(
                cfg.intersection_mode,
                pitch_deg=p.camera_pitch_deg,
                yaw_deg=p.camera_yaw_deg,
                roll_deg=p.camera_roll_deg,
                zoom_factor=z,
                zoom_center_x=cx,
                zoom_center_y=cy,
            )
            cfg.perspective.auto_quad_from_gates = True
            cfg.perspective.quad = default_perspective_quad(
                p.camera_pitch_deg,
                p.camera_yaw_deg,
                p.camera_roll_deg,
                zoom_factor=z,
                zoom_center_x=cx,
                zoom_center_y=cy,
            )

        applied = self.apply_config(cfg)
        return {
            "ok": True,
            "zoom_factor": applied.camera.zoom_factor,
            "zoom_center": [applied.camera.zoom_center_x, applied.camera.zoom_center_y],
            "config": applied.to_dict(),
        }

    def _process_loop(self) -> None:
        last_seq = -1
        infer_count = 0
        fps_t0 = time.monotonic()
        last_gc_ts = time.monotonic()
        cached_dets: list[tuple[float, float, float, float, float, VehicleClassKey]] = []

        while self._running:
            cap_item = self.capture.get_latest()
            if cap_item is None or cap_item.seq == last_seq:
                time.sleep(0.008)
                continue

            last_seq = cap_item.seq
            self._latest_raw_frame = cap_item.frame
            fw, fh = cap_item.width, cap_item.height

            with self._cfg_lock:
                cfg = self._cfg

            eff_roi = compute_effective_roi(cfg.roi, cfg.gates)
            anchor_y = cfg.perspective.ground_anchor_y
            roll_deg = cfg.perspective.camera_roll_deg

            if self._paused:
                if self.viewer_count > 0:
                    self._encode_and_publish_jpeg(cap_item.frame, [], eff_roi, anchor_y, roll_deg)
                time.sleep(0.03)
                continue

            t_infer0 = time.perf_counter()
            run_detector_this_frame = (
                cap_item.sim_detections is not None
                or (self.total_frames_processed % max(1, cfg.inference.infer_every_n_frames) == 0)
            )

            if cap_item.sim_detections is not None:
                import math as _math

                rx1, ry1, rx2, ry2 = eff_roi[0] * fw, eff_roi[1] * fh, eff_roi[2] * fw, eff_roi[3] * fh
                rr = _math.radians(roll_deg) if abs(roll_deg) >= 0.2 else 0.0
                sr, cr = _math.sin(rr), _math.cos(rr)
                dets = []
                for d in cap_item.sim_detections:
                    cx_d = 0.5 * (d[0] + d[2])
                    cy_d = 0.5 * (d[1] + d[3])
                    off_d = (anchor_y - 0.5) * max(1.0, d[3] - d[1])
                    gx_d = cx_d - sr * off_d
                    gy_d = cy_d + cr * off_d
                    if rx1 <= gx_d <= rx2 and ry1 <= gy_d <= ry2:
                        dets.append(d)
                cached_dets = dets
            elif run_detector_this_frame:
                try:
                    dets = self.detector.detect(
                        frame_bgr=cap_item.frame,
                        preset=cfg.inference.preset,
                        roi_norm=eff_roi,
                        min_conf=cfg.inference.low_conf_threshold,
                        iou_threshold=cfg.inference.iou_threshold,
                        far_zone_boost=cfg.perspective.far_zone_boost,
                        homography=self.counter.homography,
                    )
                    cached_dets = dets
                except Exception as exc:
                    logger.exception("ONNX 검출 오류 (자동 복구 지속): %s", exc)
                    dets = cached_dets
            else:
                dets = cached_dets

            confirmed_tracks = self.tracker.update(
                detections=dets,
                timestamp=cap_item.timestamp,
                frame_w=fw,
                frame_h=fh,
            )
            events = self.counter.process_tracks(
                confirmed_tracks=confirmed_tracks,
                all_known_track_ids=self.tracker.all_known_ids,
                frame_w=fw,
                frame_h=fh,
                timestamp=cap_item.timestamp,
            )
            if events:
                self.db.record_passages(events)

            dt_ms = (time.perf_counter() - t_infer0) * 1000.0
            self.infer_latency_ms = round(0.8 * self.infer_latency_ms + 0.2 * dt_ms, 1)
            self.active_track_count = len(confirmed_tracks)
            self.total_frames_processed += 1
            infer_count += 1

            now_mono = time.monotonic()
            if now_mono - fps_t0 >= 1.0:
                self.infer_fps = round(infer_count / (now_mono - fps_t0), 1)
                infer_count = 0
                fps_t0 = now_mono

            inv_w = 1.0 / max(1.0, float(fw))
            inv_h = 1.0 / max(1.0, float(fh))
            overlay_items = []
            for tr in confirmed_tracks:
                gx, gy = tr.ground_point_norm(fw, fh, anchor_y, roll_deg)
                overlay_items.append(
                    {
                        "id": tr.track_id,
                        "vtype": tr.vehicle_type,
                        "conf": tr.avg_confidence,
                        "box": [
                            round(tr.bbox[0] * inv_w, 4),
                            round(tr.bbox[1] * inv_h, 4),
                            round(tr.bbox[2] * inv_w, 4),
                            round(tr.bbox[3] * inv_h, 4),
                        ],
                        "ground_point": [round(gx, 4), round(gy, 4)],
                        "trail": [[round(px, 4), round(py, 4)] for _, px, py in list(tr.trail)[-16:]],
                    }
                )
            with self._overlay_lock:
                self._live_tracks_overlay = overlay_items
                self._effective_roi = eff_roi

            if self.viewer_count > 0:
                self._encode_and_publish_jpeg(
                    cap_item.frame, confirmed_tracks, eff_roi, anchor_y, roll_deg
                )

            if now_mono - last_gc_ts >= 300.0:
                gc.collect()
                last_gc_ts = now_mono

    def _encode_and_publish_jpeg(
        self,
        frame_bgr: np.ndarray,
        tracks: list[TrackedVehicle],
        eff_roi: tuple[float, float, float, float],
        anchor_y: float = 0.84,
        roll_deg: float = 0.0,
    ) -> None:
        vis = frame_bgr.copy()
        fh, fw = vis.shape[:2]

        if eff_roi != (0.0, 0.0, 1.0, 1.0):
            rx1, ry1 = int(eff_roi[0] * fw), int(eff_roi[1] * fh)
            rx2, ry2 = int(eff_roi[2] * fw), int(eff_roi[3] * fh)
            cv2.rectangle(vis, (rx1, ry1), (rx2, ry2), (110, 130, 145), 1, cv2.LINE_AA)

        for tr in tracks:
            color = VEHICLE_COLORS_BGR.get(tr.vehicle_type, (240, 200, 60))
            x1, y1, x2, y2 = (
                int(round(tr.bbox[0])),
                int(round(tr.bbox[1])),
                int(round(tr.bbox[2])),
                int(round(tr.bbox[3])),
            )
            if len(tr.trail) >= 2:
                pts = np.array(
                    [[int(px * fw), int(py * fh)] for _, px, py in tr.trail],
                    dtype=np.int32,
                )
                cv2.polylines(vis, [pts], False, color, 2, cv2.LINE_AA)

            # 3D 경사 뷰 바운딩 박스 + 하단 타이어 접지 기준점(Ground Contact Point) 표시
            cv2.rectangle(vis, (x1, y1), (x2, y2), color, 2, cv2.LINE_AA)
            gx_norm, gy_norm = tr.ground_point_norm(fw, fh, anchor_y, roll_deg)
            gpx, gpy = int(round(gx_norm * fw)), int(round(gy_norm * fh))
            cv2.circle(vis, (gpx, gpy), 4, (15, 20, 25), -1, cv2.LINE_AA)
            cv2.circle(vis, (gpx, gpy), 3, color, -1, cv2.LINE_AA)

            tag = f"#{tr.track_id} {CLASS_TAG_EN.get(tr.vehicle_type, 'VEH')}"
            (tw, th), _ = cv2.getTextSize(tag, cv2.FONT_HERSHEY_SIMPLEX, 0.44, 1)
            ly = max(th + 4, y1 - 3)
            cv2.rectangle(vis, (x1, ly - th - 4), (x1 + tw + 8, ly + 2), color, -1)
            cv2.putText(
                vis,
                tag,
                (x1 + 4, ly - 2),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.44,
                (15, 20, 25),
                1,
                cv2.LINE_AA,
            )

        ok, buf = cv2.imencode(".jpg", vis, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
        if ok:
            with self._jpeg_cond:
                self._latest_jpeg = buf.tobytes()
                self._latest_jpeg_seq += 1
                self._jpeg_cond.notify_all()
