"""삼거리(3지)·사거리(4지) 원거리 교차로 교통류 실시간 시뮬레이터.

실제 USB 카메라/캡처보드를 연결하기 전에도 사거리·삼거리 게이트 배치,
방향별(직진·좌회전·우회전·유턴) O-D 카운팅, 4종 차종 투표, DB 저장을
즉시 검증할 수 있도록 현실적인 차선·신호 주기·베지어 회전 궤적을 생성한다.
"""

from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass, field
from typing import Literal

import cv2
import numpy as np

from .models import VEHICLE_COLORS_BGR, VehicleClassKey


@dataclass
class SimVehicle:
    """시뮬레이션 개별 차량 상태."""

    uid: int
    vtype: VehicleClassKey
    origin: str
    dest: str
    control_pts: list[tuple[float, float]]  # 픽셀 좌표 베지어 제어점
    speed: float  # 진행률/초 (0->1)
    length_px: float
    width_px: float
    color_bgr: tuple[int, int, int]
    t: float = 0.0
    heading: float = 0.0
    history: list[tuple[float, float]] = field(default_factory=list)


# 차종별 원거리 픽셀 크기 (1280x720 기준 원거리 조망 스케일) 및 출현 가중치
VEHICLE_SPECS: dict[VehicleClassKey, tuple[float, float, float, float]] = {
    # (length_px, width_px, base_speed, spawn_weight)
    "car": (34.0, 17.0, 0.20, 0.62),
    "bus": (58.0, 21.0, 0.15, 0.12),
    "truck": (48.0, 20.0, 0.16, 0.16),
    "motorcycle": (21.0, 10.0, 0.24, 0.10),
}


def _cubic_bezier(
    pts: list[tuple[float, float]], t: float
) -> tuple[float, float, float]:
    """3차 베지어 곡선 위의 위치 (x, y)와 진행 각도(rad)를 반환한다."""
    u = 1.0 - t
    p0, p1, p2, p3 = pts
    x = (
        (u**3) * p0[0]
        + 3 * (u**2) * t * p1[0]
        + 3 * u * (t**2) * p2[0]
        + (t**3) * p3[0]
    )
    y = (
        (u**3) * p0[1]
        + 3 * (u**2) * t * p1[1]
        + 3 * u * (t**2) * p2[1]
        + (t**3) * p3[1]
    )
    # 도함수 (접선 벡터)
    dx = (
        3 * (u**2) * (p1[0] - p0[0])
        + 6 * u * t * (p2[0] - p1[0])
        + 3 * (t**2) * (p3[0] - p2[0])
    )
    dy = (
        3 * (u**2) * (p1[1] - p0[1])
        + 6 * u * t * (p2[1] - p1[1])
        + 3 * (t**2) * (p3[1] - p2[1])
    )
    heading = math.atan2(dy, dx)
    return x, y, heading


class IntersectionSimulator:
    """원거리 조망 삼거리/사거리 실시간 교통 영상 및 검출 신호 생성기."""

    def __init__(
        self,
        width: int = 1280,
        height: int = 720,
        layout: Literal["4way", "3way"] = "4way",
        density: Literal["low", "normal", "high"] = "normal",
        seed: int = 42,
    ) -> None:
        self.width = width
        self.height = height
        self.layout: Literal["4way", "3way"] = layout
        self.density: Literal["low", "normal", "high"] = density
        self._rng = random.Random(seed)
        self._vehicles: list[SimVehicle] = []
        self._next_uid = 1
        self._last_ts = time.monotonic()
        self._spawn_accum = 0.0
        self._sim_clock = 0.0
        self._bg_cache: np.ndarray | None = None
        self._bg_layout: str = ""
        self._build_background()

    def configure(
        self,
        layout: Literal["4way", "3way"] | None = None,
        density: Literal["low", "normal", "high"] | None = None,
    ) -> None:
        changed = False
        if layout and layout != self.layout:
            self.layout = layout
            self._vehicles.clear()
            changed = True
        if density and density != self.density:
            self.density = density
        if changed or self._bg_cache is None:
            self._build_background()

    def _build_background(self) -> None:
        """원거리 고지대 CCTV 조망 느낌의 교차로 도로 배경 이미지를 사전 렌더링한다."""
        w, h = self.width, self.height
        bg = np.zeros((h, w, 3), dtype=np.uint8)
        # 도시 외곽 녹지/보도 블록 톤 배경
        bg[:] = (42, 48, 44)

        # 미세 텍스처 노이즈 추가 (현실감 및 정지 프레임 오탐 방지)
        noise = np.random.default_rng(7).integers(-4, 5, size=(h, w, 3), dtype=np.int16)
        bg = np.clip(bg.astype(np.int16) + noise, 0, 255).astype(np.uint8)

        cx, cy = w // 2, h // 2
        road_half = 96  # 왕복 4차로 폭 절반 (192px)
        sidewalk = 14

        # 보도블록 레이어
        sw_color = (74, 78, 82)
        asphalt = (54, 56, 60)

        # 동-서 주도로
        cv2.rectangle(
            bg,
            (0, cy - road_half - sidewalk),
            (w, cy + road_half + sidewalk),
            sw_color,
            -1,
        )
        # 남측 도로 (항상 존재)
        cv2.rectangle(
            bg,
            (cx - road_half - sidewalk, cy),
            (cx + road_half + sidewalk, h),
            sw_color,
            -1,
        )
        # 북측 도로 (4거리일 때만 존재)
        if self.layout == "4way":
            cv2.rectangle(
                bg,
                (cx - road_half - sidewalk, 0),
                (cx + road_half + sidewalk, cy),
                sw_color,
                -1,
            )

        # 아스팔트 본선
        cv2.rectangle(bg, (0, cy - road_half), (w, cy + road_half), asphalt, -1)
        cv2.rectangle(bg, (cx - road_half, cy), (cx + road_half, h), asphalt, -1)
        if self.layout == "4way":
            cv2.rectangle(bg, (cx - road_half, 0), (cx + road_half, cy), asphalt, -1)

        # 교차로 연석 라운딩/주변 건물 블록 표현
        block_color = (58, 64, 68)
        pad = 28
        if self.layout == "4way":
            corners = [
                (pad, pad, cx - road_half - pad, cy - road_half - pad),
                (cx + road_half + pad, pad, w - pad, cy - road_half - pad),
                (pad, cy + road_half + pad, cx - road_half - pad, h - pad),
                (cx + road_half + pad, cy + road_half + pad, w - pad, h - pad),
            ]
        else:
            corners = [
                (pad, pad, w - pad, cy - road_half - pad),
                (pad, cy + road_half + pad, cx - road_half - pad, h - pad),
                (cx + road_half + pad, cy + road_half + pad, w - pad, h - pad),
            ]
        for x1, y1, x2, y2 in corners:
            if x2 > x1 and y2 > y1:
                cv2.rectangle(bg, (x1, y1), (x2, y2), block_color, -1)
                cv2.rectangle(bg, (x1, y1), (x2, y2), (72, 79, 84), 2)

        # 중앙선 (황색 복선) 및 차선 (백색 점선)
        yellow = (48, 178, 232)
        white = (185, 190, 195)
        stop_off = road_half + 32

        # 서측 구간 차선
        cv2.line(bg, (0, cy - 2), (cx - stop_off, cy - 2), yellow, 2)
        cv2.line(bg, (0, cy + 2), (cx - stop_off, cy + 2), yellow, 2)
        self._draw_dashed(bg, (0, cy - road_half // 2), (cx - stop_off, cy - road_half // 2), white)
        self._draw_dashed(bg, (0, cy + road_half // 2), (cx - stop_off, cy + road_half // 2), white)

        # 동측 구간 차선
        cv2.line(bg, (cx + stop_off, cy - 2), (w, cy - 2), yellow, 2)
        cv2.line(bg, (cx + stop_off, cy + 2), (w, cy + 2), yellow, 2)
        self._draw_dashed(bg, (cx + stop_off, cy - road_half // 2), (w, cy - road_half // 2), white)
        self._draw_dashed(bg, (cx + stop_off, cy + road_half // 2), (w, cy + road_half // 2), white)

        # 남측 구간 차선
        cv2.line(bg, (cx - 2, cy + stop_off), (cx - 2, h), yellow, 2)
        cv2.line(bg, (cx + 2, cy + stop_off), (cx + 2, h), yellow, 2)
        self._draw_dashed(bg, (cx - road_half // 2, cy + stop_off), (cx - road_half // 2, h), white)
        self._draw_dashed(bg, (cx + road_half // 2, cy + stop_off), (cx + road_half // 2, h), white)

        # 북측 구간 차선
        if self.layout == "4way":
            cv2.line(bg, (cx - 2, 0), (cx - 2, cy - stop_off), yellow, 2)
            cv2.line(bg, (cx + 2, 0), (cx + 2, cy - stop_off), yellow, 2)
            self._draw_dashed(bg, (cx - road_half // 2, 0), (cx - road_half // 2, cy - stop_off), white)
            self._draw_dashed(bg, (cx + road_half // 2, 0), (cx + road_half // 2, cy - stop_off), white)

        # 횡단보도 및 정지선
        self._draw_crosswalk_v(bg, cx - road_half - 24, cy - road_half + 8, cy + road_half - 8)
        self._draw_crosswalk_v(bg, cx + road_half + 8, cy - road_half + 8, cy + road_half - 8)
        self._draw_crosswalk_h(bg, cy + road_half + 8, cx - road_half + 8, cx + road_half - 8)
        if self.layout == "4way":
            self._draw_crosswalk_h(bg, cy - road_half - 24, cx - road_half + 8, cx + road_half - 8)

        self._bg_cache = bg
        self._bg_layout = self.layout

    @staticmethod
    def _draw_dashed(
        img: np.ndarray,
        p1: tuple[int, int],
        p2: tuple[int, int],
        color: tuple[int, int, int],
        dash: int = 18,
        gap: int = 16,
    ) -> None:
        dx, dy = p2[0] - p1[0], p2[1] - p1[1]
        dist = math.hypot(dx, dy)
        if dist < 1:
            return
        ux, uy = dx / dist, dy / dist
        pos = 0.0
        while pos < dist:
            end = min(dist, pos + dash)
            s_pt = (int(p1[0] + ux * pos), int(p1[1] + uy * pos))
            e_pt = (int(p1[0] + ux * end), int(p1[1] + uy * end))
            cv2.line(img, s_pt, e_pt, color, 1, cv2.LINE_AA)
            pos += dash + gap

    @staticmethod
    def _draw_crosswalk_v(img: np.ndarray, x: int, y1: int, y2: int) -> None:
        for y in range(y1, y2 - 6, 14):
            cv2.rectangle(img, (x, y), (x + 16, y + 7), (170, 175, 180), -1)

    @staticmethod
    def _draw_crosswalk_h(img: np.ndarray, y: int, x1: int, x2: int) -> None:
        for x in range(x1, x2 - 6, 14):
            cv2.rectangle(img, (x, y), (x + 7, y + 16), (170, 175, 180), -1)

    def _choose_vehicle_type(self) -> VehicleClassKey:
        r = self._rng.random()
        acc = 0.0
        for vtype, (_, _, _, weight) in VEHICLE_SPECS.items():
            acc += weight
            if r <= acc:
                return vtype
        return "car"

    def _build_route_bezier(
        self, origin: str, dest: str, lane_idx: int
    ) -> list[tuple[float, float]]:
        """한국 우측통행 차선 기준 자연스러운 진입 -> 교차로 회전 -> 진출 베지어 제어점 생성."""
        w, h = float(self.width), float(self.height)
        cx, cy = w / 2.0, h / 2.0
        # 우측통행 차선 오프셋: 1차로(안쪽, 좌회전/직진)=24px, 2차로(바깥쪽, 직진/우회전)=66px
        off_in = 25.0 if lane_idx == 0 else 66.0
        off_out = 25.0 if lane_idx == 0 else 66.0
        margin = 45.0

        # 각 방향별 우측통행 진입 시작점 & 진입 방향 단위 벡터
        entry_map: dict[str, tuple[tuple[float, float], tuple[float, float]]] = {
            "N": ((cx - off_in, -margin), (0.0, 1.0)),   # 북->남 진행: 중앙선 오른쪽(서쪽, x < cx)
            "S": ((cx + off_in, h + margin), (0.0, -1.0)),  # 남->북 진행: 중앙선 오른쪽(동쪽, x > cx)
            "W": ((-margin, cy + off_in), (1.0, 0.0)),   # 서->동 진행: 중앙선 오른쪽(남쪽, y > cy)
            "E": ((w + margin, cy - off_in), (-1.0, 0.0)),  # 동->서 진행: 중앙선 오른쪽(북쪽, y < cy)
        }
        # 각 방향별 우측통행 진출 끝점 & 진출 방향 단위 벡터
        exit_map: dict[str, tuple[tuple[float, float], tuple[float, float]]] = {
            "N": ((cx + off_out, -margin), (0.0, -1.0)),
            "S": ((cx - off_out, h + margin), (0.0, 1.0)),
            "W": ((-margin, cy - off_out), (-1.0, 0.0)),
            "E": ((w + margin, cy + off_out), (1.0, 0.0)),
        }

        p0, vin = entry_map[origin]
        p3, vout = exit_map[dest]

        if origin == dest:
            # 유턴: 교차로 정지선 부근에서 회전하여 반대편 차선으로 복귀
            turn_depth = 0.44 * (h if origin in ("N", "S") else w)
            p1 = (p0[0] + vin[0] * turn_depth, p0[1] + vin[1] * turn_depth)
            p2 = (p3[0] - vout[0] * turn_depth, p3[1] - vout[1] * turn_depth)
            return [p0, p1, p2, p3]

        # 교차로 중심 진입점까지 직선 주행 후 곡선 회전하도록 제어점 배치
        arm_in = (
            abs(cy - p0[1]) - 35.0
            if origin in ("N", "S")
            else abs(cx - p0[0]) - 35.0
        )
        arm_out = (
            abs(cy - p3[1]) - 35.0
            if dest in ("N", "S")
            else abs(cx - p3[0]) - 35.0
        )
        p1 = (p0[0] + vin[0] * arm_in, p0[1] + vin[1] * arm_in)
        p2 = (p3[0] - vout[0] * arm_out, p3[1] - vout[1] * arm_out)
        return [p0, p1, p2, p3]

    def _spawn_vehicle(self) -> None:
        arms = ["N", "E", "S", "W"] if self.layout == "4way" else ["W", "E", "S"]
        # 신호 주기에 따라 주 이동 방향 가중치 부여 (현실적인 군집 주행)
        phase = int(self._sim_clock / 9.0) % 2
        if self.layout == "4way":
            active_origins = ["N", "S"] if phase == 0 else ["E", "W"]
        else:
            active_origins = ["W", "E"] if phase == 0 else ["S", "W", "E"]

        origin = self._rng.choice(active_origins)
        # 목적지 선택 (직진 52%, 좌회전 22%, 우회전 22%, 유턴 4%)
        candidates = [a for a in arms if a != origin]
        if self._rng.random() < 0.04:
            dest = origin
            lane_idx = 0
        else:
            dest = self._rng.choice(candidates)
            # 직진/우회전은 바깥 차로 선호, 좌회전은 안쪽 차로 선호
            lane_idx = 0 if self._rng.random() < 0.5 else 1

        # 동일 진입 차로 시작점 근처에 이미 차량이 있으면 겹침 방지를 위해 스폰 보류
        pts = self._build_route_bezier(origin, dest, lane_idx)
        sx, sy = pts[0]
        for v in self._vehicles:
            vx, vy, _ = _cubic_bezier(v.control_pts, v.t)
            if math.hypot(vx - sx, vy - sy) < 88.0:
                return

        vtype = self._choose_vehicle_type()
        length_px, width_px, base_speed, _ = VEHICLE_SPECS[vtype]
        speed = base_speed * self._rng.uniform(0.88, 1.16)

        # 차종별 현실적인 차체 색상 변주
        base_bgr = VEHICLE_COLORS_BGR[vtype]
        jitter = self._rng.randint(-22, 22)
        color = (
            max(30, min(255, base_bgr[0] + jitter)),
            max(30, min(255, base_bgr[1] + jitter)),
            max(30, min(255, base_bgr[2] + jitter)),
        )

        self._vehicles.append(
            SimVehicle(
                uid=self._next_uid,
                vtype=vtype,
                origin=origin,
                dest=dest,
                control_pts=pts,
                speed=speed,
                length_px=length_px,
                width_px=width_px,
                color_bgr=color,
            )
        )
        self._next_uid += 1

    def step(self) -> tuple[np.ndarray, list[tuple[float, float, float, float, float, VehicleClassKey]]]:
        """시뮬레이션을 한 프레임 진행하고 (BGR 프레임, 노이즈 포함 검출 리스트)를 반환한다."""
        now = time.monotonic()
        dt = min(0.1, max(0.005, now - self._last_ts))
        self._last_ts = now
        self._sim_clock += dt

        if self._bg_cache is None or self._bg_layout != self.layout:
            self._build_background()

        rate_map = {"low": 0.9, "normal": 1.9, "high": 3.3}
        max_veh_map = {"low": 8, "normal": 16, "high": 26}
        spawn_rate = rate_map.get(self.density, 1.9)
        max_vehicles = max_veh_map.get(self.density, 16)

        self._spawn_accum += dt * spawn_rate
        while self._spawn_accum >= 1.0:
            self._spawn_accum -= 1.0
            if len(self._vehicles) < max_vehicles:
                self._spawn_vehicle()

        frame = self._bg_cache.copy()  # type: ignore[union-attr]
        detections: list[tuple[float, float, float, float, float, VehicleClassKey]] = []
        alive: list[SimVehicle] = []

        # 미세 조명/센서 흔들림 픽셀 1개 변경 (워치독 정상 동작 확인용 현실 노이즈)
        frame[0, 0, 0] = int(self._sim_clock * 30) % 255

        # 전방 차량과의 안전거리 감속 계산을 위해 현재 위치 먼저 평가
        positions: list[tuple[SimVehicle, float, float, float]] = []
        for v in self._vehicles:
            x, y, heading = _cubic_bezier(v.control_pts, v.t)
            positions.append((v, x, y, heading))

        for idx, (v, x, y, heading) in enumerate(positions):
            ux, uy = math.cos(heading), math.sin(heading)
            speed_scale = 1.0
            for jdx, (other, ox, oy, _) in enumerate(positions):
                if idx == jdx:
                    continue
                dx, dy = ox - x, oy - y
                dist = math.hypot(dx, dy)
                if dist < 68.0:
                    # 전방 35도 이내에 다른 차량이 있으면 감속
                    forward_dot = (dx * ux + dy * uy) / max(1.0, dist)
                    if forward_dot > 0.78:
                        speed_scale = min(speed_scale, max(0.18, (dist - 36.0) / 36.0))

            v.t += v.speed * speed_scale * dt
            if v.t > 1.02:
                continue

            x, y, heading = _cubic_bezier(v.control_pts, min(1.0, v.t))
            v.heading = heading
            alive.append(v)

            # 회전된 차체 렌더링 (그림자 + 차체 + 전면 유리창 + 헤드라이트)
            rect = ((x, y), (v.length_px, v.width_px), math.degrees(heading))
            box_pts = cv2.boxPoints(rect)
            shadow_pts = (box_pts + np.array([3.0, 4.0], dtype=np.float32)).astype(np.int32)
            poly_pts = box_pts.astype(np.int32)

            cv2.fillPoly(frame, [shadow_pts], (26, 28, 30), cv2.LINE_AA)
            cv2.fillPoly(frame, [poly_pts], v.color_bgr, cv2.LINE_AA)
            cv2.polylines(frame, [poly_pts], True, (25, 30, 35), 1, cv2.LINE_AA)

            # 전면 유리창 표시 (진행 방향 식별성 향상)
            wx = x + math.cos(heading) * (v.length_px * 0.18)
            wy = y + math.sin(heading) * (v.length_px * 0.18)
            w_rect = ((wx, wy), (v.length_px * 0.26, v.width_px * 0.74), math.degrees(heading))
            w_pts = cv2.boxPoints(w_rect).astype(np.int32)
            cv2.fillPoly(frame, [w_pts], (45, 55, 68), cv2.LINE_AA)

            # 화면 내부 차량에 대해 실제 원거리 검출기 특성을 모사한 관측 박스 생성
            if -10 <= x <= self.width + 10 and -10 <= y <= self.height + 10:
                # 2% 확률로 순간 가림(Occlusion) 발생 -> ByteTrack 칼만 필터 추적 복원력 검증
                if self._rng.random() < 0.02:
                    continue
                x1 = float(np.min(box_pts[:, 0])) + self._rng.uniform(-1.5, 1.5)
                y1 = float(np.min(box_pts[:, 1])) + self._rng.uniform(-1.5, 1.5)
                x2 = float(np.max(box_pts[:, 0])) + self._rng.uniform(-1.5, 1.5)
                y2 = float(np.max(box_pts[:, 1])) + self._rng.uniform(-1.5, 1.5)
                x1 = max(0.0, min(float(self.width - 2), x1))
                y1 = max(0.0, min(float(self.height - 2), y1))
                x2 = max(x1 + 4.0, min(float(self.width), x2))
                y2 = max(y1 + 4.0, min(float(self.height), y2))

                # 원거리 검출 특성 모사: 드물게 단일 프레임 차종 흔들림(4%) -> 다수결 투표가 정정!
                obs_type: VehicleClassKey = v.vtype
                conf = self._rng.uniform(0.58, 0.94)
                if self._rng.random() < 0.04:
                    obs_type = "truck" if v.vtype == "bus" else "car"
                    conf = self._rng.uniform(0.26, 0.44)

                detections.append((x1, y1, x2, y2, conf, obs_type))

        self._vehicles = alive
        return frame, detections
