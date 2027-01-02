"""장시간 무중단(72시간+) 카메라 캡처 모듈.

- PC 직접 연결 USB 카메라 / HDMI 캡처보드 (MJPG 고해상도 협상, 버퍼 지연 최소화)
- 녹화 동영상 파일 (MP4/AVI 반복 재생 테스트)
- RTSP/HTTP 네트워크 스트림
- 내장 삼거리/사거리 실시간 시뮬레이터

단일 최신 프레임 링버퍼(크기 1)를 사용하여 수 일 연속 구동 시에도 메모리 증가가 전혀 없으며,
프레임 멈춤(Frozen Frame) 및 USB 연결 해제 시 지수 백오프로 자동 재연결한다.
"""

from __future__ import annotations

import glob
import logging
import os
import platform
import threading
import time
from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np

from .models import CameraSourceConfig, VehicleClassKey
from .perspective import crop_zoom_window
from .simulator import IntersectionSimulator

logger = logging.getLogger("intersection.capture")


def apply_digital_zoom_bgr(
    frame: np.ndarray, zoom_factor: float, cx: float = 0.5, cy: float = 0.5
) -> np.ndarray:
    """실제 카메라(USB/RTSP/동영상) 원본 고해상도 프레임에서 중심 (cx, cy) 주변을 확대 크롭한다."""
    if zoom_factor <= 1.01 or frame is None or frame.size == 0:
        return frame
    h, w = frame.shape[:2]
    if w < 4 or h < 4:
        return frame
    u0, v0, u1, v1 = crop_zoom_window(zoom_factor, cx, cy)
    x0 = max(0, min(w - 2, int(round(u0 * w))))
    y0 = max(0, min(h - 2, int(round(v0 * h))))
    x1 = max(x0 + 2, min(w, int(round(u1 * w))))
    y1 = max(y0 + 2, min(h, int(round(v1 * h))))
    crop = frame[y0:y1, x0:x1]
    if crop.shape[0] == h and crop.shape[1] == w:
        return frame
    return cv2.resize(crop, (w, h), interpolation=cv2.INTER_LINEAR)


@dataclass
class CapturedFrame:
    """캡처 스레드가 제공하는 최신 프레임 스냅샷."""

    seq: int
    timestamp: float
    frame: np.ndarray
    width: int
    height: int
    sim_detections: list[tuple[float, float, float, float, float, VehicleClassKey]] | None = None


def discover_usb_cameras(max_index: int = 6) -> list[dict[str, Any]]:
    """현재 PC에 연결된 USB 카메라 및 HDMI 캡처보드 목록을 탐색한다."""
    devices: list[dict[str, Any]] = []
    sys_name = platform.system().lower()

    if sys_name == "linux":
        v4l_paths = sorted(glob.glob("/sys/class/video4linux/video*"))
        for vpath in v4l_paths:
            base = os.path.basename(vpath)
            if not base.startswith("video"):
                continue
            try:
                idx = int(base.replace("video", ""))
            except ValueError:
                continue
            name_file = os.path.join(vpath, "name")
            label = f"USB Camera #{idx} (/dev/{base})"
            if os.path.exists(name_file):
                try:
                    with open(name_file, encoding="utf-8", errors="ignore") as f:
                        hw_name = f.read().strip()
                    if hw_name:
                        label = f"{hw_name} (/dev/{base})"
                except OSError:
                    pass
            devices.append({"index": idx, "label": label, "device": f"/dev/{base}"})
        return devices

    # Windows / macOS: 인덱스 0..max_index-1 비차단 탐색
    backend = cv2.CAP_DSHOW if sys_name == "windows" else cv2.CAP_ANY
    for idx in range(max_index):
        cap = cv2.VideoCapture(idx, backend)
        if cap is not None and cap.isOpened():
            w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
            h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
            res_note = f" ({w}x{h})" if w > 0 and h > 0 else ""
            devices.append(
                {
                    "index": idx,
                    "label": f"USB 카메라 / 캡처보드 #{idx}{res_note}",
                    "device": str(idx),
                }
            )
            cap.release()
    return devices


class ResilientVideoCapture:
    """끊김·프레임 동결 자동 복구 기능을 갖춘 백그라운드 캡처 워커."""

    def __init__(self, config: CameraSourceConfig) -> None:
        self._cfg = config
        self._cfg_lock = threading.Lock()
        self._frame_lock = threading.Lock()

        self._latest: CapturedFrame | None = None
        self._seq = 0
        self._running = False
        self._thread: threading.Thread | None = None

        # 상태 및 진단 텔레메트리
        self.connected: bool = False
        self.status_message: str = "초기화 대기 중"
        self.reconnect_count: int = 0
        self.capture_fps: float = 0.0
        self.last_frame_ts: float = 0.0
        self.active_resolution: tuple[int, int] = (config.width, config.height)

        self._simulator = IntersectionSimulator(
            width=config.width,
            height=config.height,
            layout=config.simulator_layout,
            density=config.simulator_density,
            pitch_deg=config.simulator_pitch_deg,
            yaw_deg=config.simulator_yaw_deg,
            roll_deg=config.simulator_roll_deg,
            zoom_factor=config.zoom_factor,
            zoom_center_x=config.zoom_center_x,
            zoom_center_y=config.zoom_center_y,
        )
        self._force_reopen = threading.Event()

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(
            target=self._run_loop, name="CaptureWatchdogThread", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        self._force_reopen.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)

    def update_config(self, new_cfg: CameraSourceConfig) -> None:
        with self._cfg_lock:
            need_reopen = (
                new_cfg.source_type != self._cfg.source_type
                or new_cfg.usb_index != self._cfg.usb_index
                or new_cfg.file_path != self._cfg.file_path
                or new_cfg.rtsp_url != self._cfg.rtsp_url
                or new_cfg.width != self._cfg.width
                or new_cfg.height != self._cfg.height
                or new_cfg.use_mjpg != self._cfg.use_mjpg
            )
            self._cfg = new_cfg
            self._simulator.configure(
                layout=new_cfg.simulator_layout,
                density=new_cfg.simulator_density,
                pitch_deg=new_cfg.simulator_pitch_deg,
                yaw_deg=new_cfg.simulator_yaw_deg,
                roll_deg=new_cfg.simulator_roll_deg,
                zoom_factor=new_cfg.zoom_factor,
                zoom_center_x=new_cfg.zoom_center_x,
                zoom_center_y=new_cfg.zoom_center_y,
                width=new_cfg.width,
                height=new_cfg.height,
            )
            if need_reopen:
                self._force_reopen.set()

    def get_latest(self) -> CapturedFrame | None:
        with self._frame_lock:
            return self._latest

    def _open_cv_capture(self, cfg: CameraSourceConfig) -> cv2.VideoCapture | None:
        sys_name = platform.system().lower()
        if cfg.source_type == "usb":
            if sys_name == "windows":
                cap = cv2.VideoCapture(cfg.usb_index, cv2.CAP_DSHOW)
                if not cap.isOpened():
                    cap = cv2.VideoCapture(cfg.usb_index, cv2.CAP_MSMF)
            elif sys_name == "linux":
                cap = cv2.VideoCapture(cfg.usb_index, cv2.CAP_V4L2)
                if not cap.isOpened():
                    cap = cv2.VideoCapture(cfg.usb_index)
            else:
                cap = cv2.VideoCapture(cfg.usb_index)

            if not cap or not cap.isOpened():
                if cap:
                    cap.release()
                return None

            # 중요: USB HDMI 캡처보드는 FOURCC(MJPG)를 해상도보다 먼저 지정해야 1080p/30fps가 활성화됨
            if cfg.use_mjpg:
                cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, float(cfg.width))
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, float(cfg.height))
            cap.set(cv2.CAP_PROP_FPS, float(cfg.target_fps))
            return cap

        if cfg.source_type == "file":
            if not cfg.file_path or not os.path.isfile(cfg.file_path):
                return None
            cap = cv2.VideoCapture(cfg.file_path)
            if not cap.isOpened():
                cap.release()
                return None
            return cap

        if cfg.source_type == "rtsp":
            if not cfg.rtsp_url:
                return None
            os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp|stimeout;5000000"
            cap = cv2.VideoCapture(cfg.rtsp_url, cv2.CAP_FFMPEG)
            if not cap.isOpened():
                cap.release()
                return None
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            return cap

        return None

    def _run_loop(self) -> None:
        cap: cv2.VideoCapture | None = None
        backoff = 1.0
        fps_counter = 0
        fps_t0 = time.monotonic()

        # 프레임 동결(Freeze) 감시용 축소 썸네일
        prev_thumb: np.ndarray | None = None
        frozen_since: float | None = None
        consecutive_failures = 0

        while self._running:
            if self._force_reopen.is_set():
                self._force_reopen.clear()
                if cap is not None:
                    cap.release()
                    cap = None
                prev_thumb = None
                frozen_since = None
                consecutive_failures = 0
                backoff = 1.0

            with self._cfg_lock:
                cfg = self._cfg

            # 1) 시뮬레이터 모드
            if cfg.source_type == "simulator":
                if cap is not None:
                    cap.release()
                    cap = None
                t_start = time.monotonic()
                frame, sim_dets = self._simulator.step()
                h, w = frame.shape[:2]
                self.connected = True
                roll_part = (
                    f" · 기울기 {cfg.simulator_roll_deg:+.0f}°"
                    if abs(cfg.simulator_roll_deg) >= 0.5
                    else ""
                )
                zoom_part = f" · 줌 {cfg.zoom_factor:.1f}x" if cfg.zoom_factor > 1.01 else ""
                self.status_message = (
                    f"3D 다각도 시뮬레이터 ({cfg.simulator_layout.upper()} · 부각 {cfg.simulator_pitch_deg:.0f}° · 방위각 {cfg.simulator_yaw_deg:+.0f}°{roll_part}{zoom_part})"
                )
                self.active_resolution = (w, h)
                self._publish_frame(frame, sim_dets)

                fps_counter += 1
                now = time.monotonic()
                if now - fps_t0 >= 1.0:
                    self.capture_fps = round(fps_counter / (now - fps_t0), 1)
                    fps_counter = 0
                    fps_t0 = now

                target_dt = 1.0 / max(5, min(60, cfg.target_fps))
                elapsed = time.monotonic() - t_start
                if elapsed < target_dt:
                    time.sleep(target_dt - elapsed)
                continue

            # 2) 실제 카메라(USB/캡처보드) / 파일 / RTSP 모드
            src_desc = (
                f"USB 장치 #{cfg.usb_index}"
                if cfg.source_type == "usb"
                else (cfg.file_path if cfg.source_type == "file" else cfg.rtsp_url)
            )
            if cap is None:
                self.connected = False
                self.status_message = f"입력 소스 연결 시도 중: {src_desc}"
                cap = self._open_cv_capture(cfg)
                if cap is None:
                    self.status_message = f"연결 실패 ({src_desc}) - {backoff:.0f}초 후 자동 재시도"
                    logger.warning("카메라 오픈 실패 (%s), %.1fs 후 재연결 시도", src_desc, backoff)
                    self._interruptible_sleep(backoff)
                    backoff = min(8.0, backoff * 1.6)
                    continue

                backoff = 1.0
                consecutive_failures = 0
                prev_thumb = None
                frozen_since = None
                self.connected = True
                self.status_message = f"연결됨 ({src_desc})"
                logger.info("영상 입력 연결 완료: %s", src_desc)

            t_read = time.monotonic()
            ok, frame = cap.read()
            if not ok or frame is None or frame.size == 0:
                # 동영상 파일 끝에 도달한 경우 처음으로 루프
                if cfg.source_type == "file":
                    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                    continue

                consecutive_failures += 1
                if consecutive_failures >= 10:
                    self.connected = False
                    self.reconnect_count += 1
                    self.status_message = f"신호 끊김 감지 - 자동 재연결 중 (#{self.reconnect_count})"
                    logger.warning("연속 프레임 수신 실패 -> 캡처 장치 자동 재초기화 (#%d)", self.reconnect_count)
                    cap.release()
                    cap = None
                    self._interruptible_sleep(1.0)
                else:
                    time.sleep(0.03)
                continue

            consecutive_failures = 0

            # USB HDMI 캡처보드 프레임 멈춤(Freeze) 감시 (30프레임마다 32x18 축소 비교)
            if cfg.source_type in ("usb", "rtsp") and (self._seq % 30 == 0):
                small = cv2.resize(frame, (32, 18), interpolation=cv2.INTER_AREA)
                if prev_thumb is not None:
                    diff = float(np.mean(np.abs(small.astype(np.int16) - prev_thumb.astype(np.int16))))
                    if diff == 0.0:
                        if frozen_since is None:
                            frozen_since = time.monotonic()
                        elif time.monotonic() - frozen_since > 8.0:
                            self.reconnect_count += 1
                            self.status_message = (
                                f"캡처보드 화면 동결 감지 - 장치 자동 리셋 (#{self.reconnect_count})"
                            )
                            logger.warning("8초 이상 완전 동일 프레임(동결) 감지 -> 장치 재연결")
                            cap.release()
                            cap = None
                            frozen_since = None
                            prev_thumb = None
                            self._interruptible_sleep(1.0)
                            continue
                    else:
                        frozen_since = None
                prev_thumb = small

            if cfg.zoom_factor > 1.01:
                frame = apply_digital_zoom_bgr(
                    frame, cfg.zoom_factor, cfg.zoom_center_x, cfg.zoom_center_y
                )

            h, w = frame.shape[:2]
            self.connected = True
            zoom_note = f" · 확대 {cfg.zoom_factor:.1f}x" if cfg.zoom_factor > 1.01 else ""
            self.status_message = f"연결됨 ({src_desc}{zoom_note})"
            self.active_resolution = (w, h)
            self._publish_frame(frame, None)

            fps_counter += 1
            now = time.monotonic()
            if now - fps_t0 >= 1.0:
                self.capture_fps = round(fps_counter / (now - fps_t0), 1)
                fps_counter = 0
                fps_t0 = now

            # 동영상 파일 모드일 때는 원본/목표 FPS에 맞춰 페이싱
            if cfg.source_type == "file":
                file_fps = cap.get(cv2.CAP_PROP_FPS) or cfg.target_fps
                target_dt = 1.0 / max(5.0, min(60.0, float(file_fps)))
                elapsed = time.monotonic() - t_read
                if elapsed < target_dt:
                    time.sleep(target_dt - elapsed)

        if cap is not None:
            cap.release()

    def _publish_frame(
        self,
        frame: np.ndarray,
        sim_dets: list[tuple[float, float, float, float, float, VehicleClassKey]] | None,
    ) -> None:
        now = time.time()
        h, w = frame.shape[:2]
        with self._frame_lock:
            self._seq += 1
            self.last_frame_ts = now
            self._latest = CapturedFrame(
                seq=self._seq,
                timestamp=now,
                frame=frame,
                width=w,
                height=h,
                sim_detections=sim_dets,
            )

    def _interruptible_sleep(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while self._running and not self._force_reopen.is_set() and time.monotonic() < end:
            time.sleep(0.1)
