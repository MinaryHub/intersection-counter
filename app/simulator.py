"""삼거리(3지)·사거리(4지) 3D 경사 조망(위에서 비스듬히 내려다보는 고지대·육교·옥상 CCTV) 실시간 시뮬레이터.

수직 탑뷰(90° 드론 뷰)가 아닌 실제 현장 경사 카메라(기본 부각 32°, 방위각 -8°, 사용자 실시간 조절 지원)의
3D 핀홀 원근 투영 모델을 사용하여:
- 원거리 상단 진입로는 좁아지며 수렴하고 근거리 하단 진입로는 넓어지는 실제 도로 원근 기하를 렌더링한다.
- 승용차/SUV·버스·화물트럭·이륜차를 실제 미터(m) 단위 3D 입체 프리즘(길이×폭×높이)으로 모델링하고
  카메라 깊이순(Painter's Algorithm)으로 투영하여 차체 높이 시차(Parallax)와 원거리/근거리 스케일 변화를 재현한다.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import random
import time
from typing import Literal

import cv2
import numpy as np

from .models import VEHICLE_COLORS_BGR, VehicleClassKey
from .perspective import PinholeObliqueCamera, ROAD_HALF_WIDTH_M, STOP_LINE_DIST_M


@dataclass
class SimVehicle3D:
    """3D 월드 지면(단위: m) 위를 주행하는 개별 시뮬레이션 차량."""

    uid: int
    vtype: VehicleClassKey
    origin: str
    dest: str
    control_pts: list[tuple[float, float]]  # 3D 지면(Z=0) 미터 좌표 베지어 제어점
    path_len_m: float
    speed_mps: float  # 실제 주행 속도 (m/s)
    length_m: float
    width_m: float
    height_m: float
    color_bgr: tuple[int, int, int]
    t: float = 0.0
    heading: float = 0.0


# 차종별 실제 물리 치수 (길이 m, 폭 m, 높이 m, 기준 속도 m/s, 출현 비율)
VEHICLE_SPECS_3D: dict[VehicleClassKey, tuple[float, float, float, float, float]] = {
    "car": (4.65, 1.88, 1.56, 11.8, 0.60),
    "bus": (11.10, 2.52, 3.25, 9.2, 0.13),
    "truck": (8.30, 2.42, 2.98, 9.8, 0.17),
    "motorcycle": (2.20, 0.86, 1.36, 12.8, 0.10),
}


def _cubic_bezier_2d(
    pts: list[tuple[float, float]], t: float
) -> tuple[float, float, float]:
    """3D 지면(Z=0) 위의 3차 베지어 위치 (X_m, Y_m)와 진행 방향 각도(rad)를 반환한다."""
    u = 1.0 - t
    p0, p1, p2, p3 = pts
    x = (
        (u**3) * p0[0]
        + 3.0 * (u**2) * t * p1[0]
        + 3.0 * u * (t**2) * p2[0]
        + (t**3) * p3[0]
    )
    y = (
        (u**3) * p0[1]
        + 3.0 * (u**2) * t * p1[1]
        + 3.0 * u * (t**2) * p2[1]
        + (t**3) * p3[1]
    )
    dx = (
        3.0 * (u**2) * (p1[0] - p0[0])
        + 6.0 * u * t * (p2[0] - p1[0])
        + 3.0 * (t**2) * (p3[0] - p2[0])
    )
    dy = (
        3.0 * (u**2) * (p1[1] - p0[1])
        + 6.0 * u * t * (p2[1] - p1[1])
        + 3.0 * (t**2) * (p3[1] - p2[1])
    )
    return x, y, math.atan2(dy, dx)


def _scale_bgr(bgr: tuple[int, int, int], factor: float) -> tuple[int, int, int]:
    return (
        max(0, min(255, int(round(bgr[0] * factor)))),
        max(0, min(255, int(round(bgr[1] * factor)))),
        max(0, min(255, int(round(bgr[2] * factor)))),
    )


class IntersectionSimulator:
    """위에서 비스듬히 내려다보는 3D 원근 교차로 실시간 교통 영상 및 검출 신호 생성기."""

    def __init__(
        self,
        width: int = 1280,
        height: int = 720,
        layout: Literal["4way", "3way", "2way"] = "4way",
        density: Literal["low", "normal", "high"] = "normal",
        pitch_deg: float = 32.0,
        yaw_deg: float = -8.0,
        roll_deg: float = 0.0,
        zoom_factor: float = 1.0,
        zoom_center_x: float = 0.5,
        zoom_center_y: float = 0.5,
        seed: int = 42,
    ) -> None:
        self.width = width
        self.height = height
        self.layout: Literal["4way", "3way", "2way"] = layout
        self.density: Literal["low", "normal", "high"] = density
        self.pitch_deg = float(pitch_deg)
        self.yaw_deg = float(yaw_deg)
        self.roll_deg = float(roll_deg)
        self.zoom_factor = max(1.0, min(5.0, float(zoom_factor)))
        self.zoom_center_x = max(0.05, min(0.95, float(zoom_center_x)))
        self.zoom_center_y = max(0.05, min(0.95, float(zoom_center_y)))

        self._rng = random.Random(seed)
        self._vehicles: list[SimVehicle3D] = []
        self._next_uid = 1
        self._last_ts = time.monotonic()
        self._spawn_accum = 0.0
        self._sim_clock = 0.0
        self._cam = PinholeObliqueCamera(
            pitch_deg=self.pitch_deg,
            yaw_deg=self.yaw_deg,
            roll_deg=self.roll_deg,
            aspect=self.width / max(1.0, float(self.height)),
            zoom_factor=self.zoom_factor,
            zoom_center_x=self.zoom_center_x,
            zoom_center_y=self.zoom_center_y,
        )
        self._bg_cache: np.ndarray | None = None
        self._bg_key: tuple[int, int, str, float, float, float, float, float, float] = (
            0, 0, "", 0.0, 0.0, 0.0, 1.0, 0.5, 0.5
        )
        self._build_background()

    def configure(
        self,
        layout: Literal["4way", "3way", "2way"] | None = None,
        density: Literal["low", "normal", "high"] | None = None,
        pitch_deg: float | None = None,
        yaw_deg: float | None = None,
        roll_deg: float | None = None,
        zoom_factor: float | None = None,
        zoom_center_x: float | None = None,
        zoom_center_y: float | None = None,
        width: int | None = None,
        height: int | None = None,
    ) -> None:
        geom_changed = False
        if width and width != self.width:
            self.width = width
            geom_changed = True
        if height and height != self.height:
            self.height = height
            geom_changed = True
        if layout and layout != self.layout:
            self.layout = layout
            self._vehicles.clear()
            geom_changed = True
        if density and density != self.density:
            self.density = density
        if pitch_deg is not None and abs(float(pitch_deg) - self.pitch_deg) >= 0.2:
            self.pitch_deg = float(pitch_deg)
            geom_changed = True
        if yaw_deg is not None and abs(float(yaw_deg) - self.yaw_deg) >= 0.2:
            self.yaw_deg = float(yaw_deg)
            geom_changed = True
        if roll_deg is not None and abs(float(roll_deg) - self.roll_deg) >= 0.2:
            self.roll_deg = float(roll_deg)
            geom_changed = True
        if zoom_factor is not None:
            zf = max(1.0, min(5.0, float(zoom_factor)))
            if abs(zf - self.zoom_factor) >= 0.01:
                self.zoom_factor = zf
                geom_changed = True
        if zoom_center_x is not None:
            zcx = max(0.05, min(0.95, float(zoom_center_x)))
            if abs(zcx - self.zoom_center_x) >= 0.005:
                self.zoom_center_x = zcx
                geom_changed = True
        if zoom_center_y is not None:
            zcy = max(0.05, min(0.95, float(zoom_center_y)))
            if abs(zcy - self.zoom_center_y) >= 0.005:
                self.zoom_center_y = zcy
                geom_changed = True

        if geom_changed or self._bg_cache is None:
            self._cam = PinholeObliqueCamera(
                pitch_deg=self.pitch_deg,
                yaw_deg=self.yaw_deg,
                roll_deg=self.roll_deg,
                aspect=self.width / max(1.0, float(self.height)),
                zoom_factor=self.zoom_factor,
                zoom_center_x=self.zoom_center_x,
                zoom_center_y=self.zoom_center_y,
            )
            self._build_background()

    def _fill_3d_poly(
        self,
        img: np.ndarray,
        pts_3d: list[tuple[float, float, float]],
        color: tuple[int, int, int],
        outline: tuple[int, int, int] | None = None,
        thickness: int = 1,
    ) -> None:
        px = self._cam.clip_polygon_px(pts_3d, self.width, self.height, z_near=1.0)
        if px is None:
            return
        poly = np.round(px).astype(np.int32)
        cv2.fillPoly(img, [poly], color, cv2.LINE_AA)
        if outline is not None:
            cv2.polylines(img, [poly], True, outline, thickness, cv2.LINE_AA)

    def _draw_3d_line(
        self,
        img: np.ndarray,
        p1: tuple[float, float, float],
        p2: tuple[float, float, float],
        color: tuple[int, int, int],
        thickness: int = 2,
    ) -> None:
        seg = self._cam.clip_segment_px(p1, p2, self.width, self.height, z_near=1.0)
        if seg is None:
            return
        cv2.line(img, seg[0], seg[1], color, thickness, cv2.LINE_AA)

    def _draw_3d_dashed_ground_line(
        self,
        img: np.ndarray,
        p1_xy: tuple[float, float],
        p2_xy: tuple[float, float],
        color: tuple[int, int, int],
        dash_m: float = 3.2,
        gap_m: float = 3.0,
    ) -> None:
        dx, dy = p2_xy[0] - p1_xy[0], p2_xy[1] - p1_xy[1]
        dist = math.hypot(dx, dy)
        if dist < 0.5:
            return
        ux, uy = dx / dist, dy / dist
        pos = 0.0
        while pos < dist:
            end = min(dist, pos + dash_m)
            s3 = (p1_xy[0] + ux * pos, p1_xy[1] + uy * pos, 0.02)
            e3 = (p1_xy[0] + ux * end, p1_xy[1] + uy * end, 0.02)
            # 원거리 상단 차선은 얇게, 근거리 하단 차선은 두껍게 원근 표현
            _, cz = self._cam.project_points_px(np.array([s3], dtype=np.float64), self.width, self.height)
            th = 2 if float(cz[0]) < 52.0 else 1
            self._draw_3d_line(img, s3, e3, color, thickness=th)
            pos += dash_m + gap_m

    def _draw_3d_prism(
        self,
        img: np.ndarray,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        z_top: float,
        top_bgr: tuple[int, int, int],
    ) -> None:
        """도로 코너의 3D 건물 기단·옥상 볼륨을 원근 투영하여 비스듬한 카메라 입체감을 부여한다."""
        b = [(x1, y1, 0.0), (x2, y1, 0.0), (x2, y2, 0.0), (x1, y2, 0.0)]
        t = [(x1, y1, z_top), (x2, y1, z_top), (x2, y2, z_top), (x1, y2, z_top)]
        sides = [
            ([b[0], b[1], t[1], t[0]], _scale_bgr(top_bgr, 0.72)),  # 남측 전면
            ([b[1], b[2], t[2], t[1]], _scale_bgr(top_bgr, 0.80)),  # 동측 측면
            ([b[2], b[3], t[3], t[2]], _scale_bgr(top_bgr, 0.68)),  # 북측 후면
            ([b[3], b[0], t[0], t[3]], _scale_bgr(top_bgr, 0.84)),  # 서측 측면
        ]
        # 카메라에서 먼 옆면부터 그린 뒤 상단 옥상면을 덮는다
        side_depths = []
        for idx, (quad, col) in enumerate(sides):
            mid = np.mean(np.array(quad, dtype=np.float64), axis=0)
            depth = float(np.dot(mid - self._cam.cam_pos, self._cam.fwd))
            side_depths.append((depth, idx, quad, col))
        for _, _, quad, col in sorted(side_depths, reverse=True):
            self._fill_3d_poly(img, quad, col, outline=_scale_bgr(top_bgr, 0.58))
        self._fill_3d_poly(img, t, top_bgr, outline=_scale_bgr(top_bgr, 1.15))

    def _build_background(self) -> None:
        """저각 폴대·육교·고층 옥상·360° 전방위·기울어진 거치대 3D 원근 교차로 배경을 사전 렌더링한다."""
        w, h = self.width, self.height
        # 하늘/원거리 대기 연무 그라데이션 (저각·Roll 회전 시 지평선 위 하늘 배경으로 자연스럽게 노출)
        y_ratio = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
        sky_top = np.array([62.0, 54.0, 44.0], dtype=np.float32)
        sky_bot = np.array([48.0, 52.0, 48.0], dtype=np.float32)
        grad = (sky_top[None, :] * (1.0 - y_ratio) + sky_bot[None, :] * y_ratio)[:, None, :]
        bg = np.broadcast_to(grad, (h, w, 3)).copy().astype(np.uint8)

        # 광역 3D 지면 평면(Z=-0.01): 저각 및 Roll 기울기 뷰에서 실제 지평선 각도를 그대로 재현
        self._fill_3d_poly(
            bg,
            [(-900.0, -900.0, -0.01), (900.0, -900.0, -0.01), (900.0, 900.0, -0.01), (-900.0, 900.0, -0.01)],
            (37, 43, 39),
        )

        noise = np.random.default_rng(11).integers(-3, 4, size=(h, w, 3), dtype=np.int16)
        bg = np.clip(bg.astype(np.int16) + noise, 0, 255).astype(np.uint8)

        rw = ROAD_HALF_WIDTH_M          # 8.6m (왕복 4차로)
        sw = rw + 2.4                   # 11.0m (보도블록 외곽)
        stop_r = STOP_LINE_DIST_M       # 15.2m (정지선 위치)
        far_ext = 105.0                 # 360° 전방위 대칭 도로 연장 길이 (m)
        near_ext = 105.0

        sw_color = (74, 79, 84)
        curb_line = (92, 98, 104)
        asphalt = (50, 53, 58)

        # 1) 3D 지면 보도블록(Z=0) 레이어
        self._fill_3d_poly(
            bg,
            [(-far_ext, -sw, 0.0), (far_ext, -sw, 0.0), (far_ext, sw, 0.0), (-far_ext, sw, 0.0)],
            sw_color,
            outline=curb_line,
        )
        if self.layout in ("4way", "3way"):
            self._fill_3d_poly(
                bg,
                [(-sw, -near_ext, 0.0), (sw, -near_ext, 0.0), (sw, sw, 0.0), (-sw, sw, 0.0)],
                sw_color,
                outline=curb_line,
            )
        if self.layout == "4way":
            self._fill_3d_poly(
                bg,
                [(-sw, 0.0, 0.0), (sw, 0.0, 0.0), (sw, far_ext, 0.0), (-sw, far_ext, 0.0)],
                sw_color,
                outline=curb_line,
            )

        # 2) 아스팔트 본선 레이어
        self._fill_3d_poly(
            bg,
            [(-far_ext, -rw, 0.01), (far_ext, -rw, 0.01), (far_ext, rw, 0.01), (-far_ext, rw, 0.01)],
            asphalt,
        )
        if self.layout in ("4way", "3way"):
            self._fill_3d_poly(
                bg,
                [(-rw, -near_ext, 0.01), (rw, -near_ext, 0.01), (rw, rw, 0.01), (-rw, rw, 0.01)],
                asphalt,
            )
        if self.layout == "4way":
            self._fill_3d_poly(
                bg,
                [(-rw, 0.0, 0.01), (rw, 0.0, 0.01), (rw, far_ext, 0.01), (-rw, far_ext, 0.01)],
                asphalt,
            )

        # 3) 주변 도시 블록 3D 입체 기단 (360° 회전 대칭 배치)
        b_col = (60, 67, 73)
        if self.layout == "4way":
            blocks = [
                (-65.0, 14.5, -14.5, 68.0, 2.4),    # 북서 블록
                (14.5, 14.5, 65.0, 68.0, 2.8),      # 북동 블록
                (-65.0, -68.0, -15.5, -15.5, 1.8),  # 남서 블록
                (15.5, -68.0, 65.0, -15.5, 1.8),    # 남동 블록
            ]
        elif self.layout == "2way":
            blocks = [
                (-65.0, 14.5, -4.0, 58.0, 2.5),     # 직선 도로 북서 연도 건물 블록
                (4.0, 14.5, 65.0, 58.0, 2.7),       # 직선 도로 북동 연도 건물 블록
                (-65.0, -58.0, -4.0, -14.8, 1.8),   # 직선 도로 남서 연도 건물 블록
                (4.0, -58.0, 65.0, -14.8, 1.8),     # 직선 도로 남동 연도 건물 블록
            ]
        else:
            blocks = [
                (-65.0, 14.5, 65.0, 58.0, 2.6),     # 삼거리 북측 연속 건물/방음벽 블록
                (-65.0, -68.0, -15.5, -15.5, 1.8),
                (15.5, -68.0, 65.0, -15.5, 1.8),
            ]
        # 먼 블록부터 렌더링
        blocks_sorted = sorted(
            blocks,
            key=lambda b: float(
                np.dot(
                    np.array([0.5 * (b[0] + b[2]), 0.5 * (b[1] + b[3]), 0.5 * b[4]]) - self._cam.cam_pos,
                    self._cam.fwd,
                )
            ),
            reverse=True,
        )
        for bx1, by1, bx2, by2, bz in blocks_sorted:
            self._draw_3d_prism(bg, bx1, by1, bx2, by2, bz, b_col)

        # 4) 황색 중앙선, 차선 점선, 원근 횡단보도/측정 가이드선, 정지선
        yellow = (46, 178, 234)
        white = (192, 198, 204)
        stripe_col = (176, 182, 188)
        lane_mid = rw * 0.5  # 4.3m

        if self.layout == "2way":
            # 양방향 교행 일직선 도로: 끊김 없는 연속 황색 중앙복선 및 양방향 점선 차선
            for dy_c in (-0.18, 0.18):
                self._draw_3d_line(bg, (-far_ext, dy_c, 0.02), (far_ext, dy_c, 0.02), yellow, 2)
            self._draw_3d_dashed_ground_line(bg, (-far_ext, -lane_mid), (far_ext, -lane_mid), white)
            self._draw_3d_dashed_ground_line(bg, (-far_ext, lane_mid), (far_ext, lane_mid), white)
            # 게이트 계측 기준점 횡단 보조 가이드선 (교차로 횡단보도 없음)
            guide_col = (135, 145, 155)
            self._draw_3d_line(bg, (-stop_r, -rw, 0.02), (-stop_r, rw, 0.02), guide_col, 1)
            self._draw_3d_line(bg, (stop_r, -rw, 0.02), (stop_r, rw, 0.02), guide_col, 1)
        else:
            # 서측 도로 (-far_ext .. -stop_r)
            for dy_c in (-0.18, 0.18):
                self._draw_3d_line(bg, (-far_ext, dy_c, 0.02), (-stop_r, dy_c, 0.02), yellow, 2)
            self._draw_3d_dashed_ground_line(bg, (-far_ext, -lane_mid), (-stop_r, -lane_mid), white)
            self._draw_3d_dashed_ground_line(bg, (-far_ext, lane_mid), (-stop_r, lane_mid), white)
            self._draw_3d_line(bg, (-stop_r, -rw, 0.02), (-stop_r, 0.0, 0.02), white, 3)

            # 동측 도로 (stop_r .. far_ext)
            for dy_c in (-0.18, 0.18):
                self._draw_3d_line(bg, (stop_r, dy_c, 0.02), (far_ext, dy_c, 0.02), yellow, 2)
            self._draw_3d_dashed_ground_line(bg, (stop_r, -lane_mid), (far_ext, -lane_mid), white)
            self._draw_3d_dashed_ground_line(bg, (stop_r, lane_mid), (far_ext, lane_mid), white)
            self._draw_3d_line(bg, (stop_r, 0.0, 0.02), (stop_r, rw, 0.02), white, 3)

            # 남측 도로 (-near_ext .. -stop_r)
            for dx_c in (-0.18, 0.18):
                self._draw_3d_line(bg, (dx_c, -near_ext, 0.02), (dx_c, -stop_r, 0.02), yellow, 2)
            self._draw_3d_dashed_ground_line(bg, (-lane_mid, -near_ext), (-lane_mid, -stop_r), white)
            self._draw_3d_dashed_ground_line(bg, (lane_mid, -near_ext), (lane_mid, -stop_r), white)
            self._draw_3d_line(bg, (0.0, -stop_r, 0.02), (rw, -stop_r, 0.02), white, 3)

            # 북측 도로 (stop_r .. far_ext) — 사거리 전용
            if self.layout == "4way":
                for dx_c in (-0.18, 0.18):
                    self._draw_3d_line(bg, (dx_c, stop_r, 0.02), (dx_c, far_ext, 0.02), yellow, 2)
                self._draw_3d_dashed_ground_line(bg, (-lane_mid, stop_r), (-lane_mid, far_ext), white)
                self._draw_3d_dashed_ground_line(bg, (lane_mid, stop_r), (lane_mid, far_ext), white)
                self._draw_3d_line(bg, (-rw, stop_r, 0.02), (0.0, stop_r, 0.02), white, 2)

            # 3D 원근 횡단보도 줄무늬 (교차로 안쪽 11.0m ~ 14.3m 구간)
            cw_in, cw_out = 11.0, 14.2
            s = -rw + 0.9
            while s <= rw - 1.4:
                # 서측·동측 횡단보도
                self._fill_3d_poly(
                    bg,
                    [(-cw_out, s, 0.02), (-cw_in, s, 0.02), (-cw_in, s + 0.85, 0.02), (-cw_out, s + 0.85, 0.02)],
                    stripe_col,
                )
                self._fill_3d_poly(
                    bg,
                    [(cw_in, s, 0.02), (cw_out, s, 0.02), (cw_out, s + 0.85, 0.02), (cw_in, s + 0.85, 0.02)],
                    stripe_col,
                )
                # 남측·북측 횡단보도
                self._fill_3d_poly(
                    bg,
                    [(s, -cw_out, 0.02), (s + 0.85, -cw_out, 0.02), (s + 0.85, -cw_in, 0.02), (s, -cw_in, 0.02)],
                    stripe_col,
                )
                if self.layout == "4way":
                    self._fill_3d_poly(
                        bg,
                        [(s, cw_in, 0.02), (s + 0.85, cw_in, 0.02), (s + 0.85, cw_out, 0.02), (s, cw_out, 0.02)],
                        stripe_col,
                    )
                s += 1.75

        # 5) 3D 가로등/신호 폴대 (수직 기둥 시차로 경사 뷰 깊이감 강화)
        if self.layout == "2way":
            poles = [
                (-26.0, 12.2),
                (0.0, 12.2),
                (26.0, 12.2),
                (-26.0, -12.2),
                (0.0, -12.2),
                (26.0, -12.2),
            ]
        else:
            poles = [(-12.2, 12.2), (12.2, 12.2), (-12.2, -12.2), (12.2, -12.2)]
        for px_m, py_m in poles:
            self._draw_3d_line(bg, (px_m, py_m, 0.0), (px_m, py_m, 6.2), (130, 138, 146), 2)
            if self.layout == "2way":
                arm_dy = -2.2 if py_m > 0 else 2.2
                self._draw_3d_line(bg, (px_m, py_m, 6.0), (px_m, py_m + arm_dy, 6.0), (145, 154, 162), 2)
            else:
                arm_dx = 2.4 if px_m < 0 else -2.4
                self._draw_3d_line(bg, (px_m, py_m, 6.0), (px_m + arm_dx, py_m, 6.0), (145, 154, 162), 2)

        self._bg_cache = bg
        self._bg_key = (
            w,
            h,
            self.layout,
            round(self.pitch_deg, 1),
            round(self.yaw_deg, 1),
            round(self.roll_deg, 1),
        )

    def _choose_vehicle_type(self) -> VehicleClassKey:
        r = self._rng.random()
        acc = 0.0
        for vtype, (_, _, _, _, weight) in VEHICLE_SPECS_3D.items():
            acc += weight
            if r <= acc:
                return vtype
        return "car"

    def _build_route_bezier_3d(
        self, origin: str, dest: str, lane_idx: int
    ) -> tuple[list[tuple[float, float]], float]:
        """한국 우측통행 기준 3D 지면(단위: m) 위 진입 -> 회전 -> 진출 베지어 제어점 및 경로 길이를 생성한다."""
        # 왕복 4차로(반폭 8.6m): 1차로 중심 2.15m, 2차로 중심 6.35m
        off_in = 2.15 if lane_idx == 0 else 6.35
        off_out = 2.15 if lane_idx == 0 else 6.35

        # 360° 전방위 시점에서도 모든 진입로가 충분한 추적 프레임 거리를 확보하도록 4방향 대칭 46m 적용
        far_d = 46.0
        near_d = 46.0
        side_d = 46.0

        # 우향 월드 좌표계 (+X=동, +Y=북): 진행 방향의 오른쪽 차선으로 진입
        entry_map: dict[str, tuple[tuple[float, float], tuple[float, float]]] = {
            "N": ((-off_in, far_d), (0.0, -1.0)),     # 북->남 진행: 서쪽(-X) 차선
            "S": ((off_in, -near_d), (0.0, 1.0)),     # 남->북 진행: 동쪽(+X) 차선
            "W": ((-side_d, -off_in), (1.0, 0.0)),    # 서->동 진행: 남쪽(-Y) 차선
            "E": ((side_d, off_in), (-1.0, 0.0)),     # 동->서 진행: 북쪽(+Y) 차선
        }
        exit_map: dict[str, tuple[tuple[float, float], tuple[float, float]]] = {
            "N": ((off_out, far_d), (0.0, 1.0)),
            "S": ((-off_out, -near_d), (0.0, -1.0)),
            "W": ((-side_d, off_out), (-1.0, 0.0)),
            "E": ((side_d, -off_out), (1.0, 0.0)),
        }

        p0, vin = entry_map[origin]
        p3, vout = exit_map[dest]

        if origin == dest:
            # 정지선 안쪽에서 유턴 후 반대 차선 복귀
            dist_to_turn = (abs(p0[1]) if origin in ("N", "S") else abs(p0[0])) - 5.0
            p1 = (p0[0] + vin[0] * dist_to_turn, p0[1] + vin[1] * dist_to_turn)
            p2 = (p3[0] - vout[0] * dist_to_turn, p3[1] - vout[1] * dist_to_turn)
            pts = [p0, p1, p2, p3]
        else:
            d_in = (abs(p0[1]) if origin in ("N", "S") else abs(p0[0])) - 5.5
            d_out = (abs(p3[1]) if dest in ("N", "S") else abs(p3[0])) - 5.5
            p1 = (p0[0] + vin[0] * d_in, p0[1] + vin[1] * d_in)
            p2 = (p3[0] - vout[0] * d_out, p3[1] - vout[1] * d_out)
            pts = [p0, p1, p2, p3]

        # 16구간 샘플링으로 실제 주행 곡선 길이(m) 계산 -> 원근 거리와 무관한 등속 물리 주행 보장
        length_m = 0.0
        prev_x, prev_y, _ = _cubic_bezier_2d(pts, 0.0)
        for k in range(1, 17):
            cx_m, cy_m, _ = _cubic_bezier_2d(pts, k / 16.0)
            length_m += math.hypot(cx_m - prev_x, cy_m - prev_y)
            prev_x, prev_y = cx_m, cy_m
        return pts, max(20.0, length_m)

    def _spawn_vehicle(self) -> None:
        if self.layout == "2way":
            arms = ["W", "E"]
            active_origins = ["W", "E"]
            origin = self._rng.choice(active_origins)
            dest = "E" if origin == "W" else "W"
            lane_idx = 0 if self._rng.random() < 0.5 else 1
        else:
            arms = ["N", "E", "S", "W"] if self.layout == "4way" else ["W", "E", "S"]
            phase = int(self._sim_clock / 9.0) % 2
            if self.layout == "4way":
                active_origins = ["N", "S"] if phase == 0 else ["E", "W"]
            else:
                active_origins = ["W", "E"] if phase == 0 else ["S", "W", "E"]

            origin = self._rng.choice(active_origins)
            candidates = [a for a in arms if a != origin]
            if self._rng.random() < 0.04:
                dest = origin
                lane_idx = 0
            else:
                dest = self._rng.choice(candidates)
                lane_idx = 0 if self._rng.random() < 0.5 else 1

        pts, path_len_m = self._build_route_bezier_3d(origin, dest, lane_idx)
        sx, sy = pts[0]
        for v in self._vehicles:
            vx, vy, _ = _cubic_bezier_2d(v.control_pts, v.t)
            if math.hypot(vx - sx, vy - sy) < 13.5:
                return

        vtype = self._choose_vehicle_type()
        len_m, wid_m, hgt_m, base_mps, _ = VEHICLE_SPECS_3D[vtype]
        speed_mps = base_mps * self._rng.uniform(0.88, 1.15)

        base_bgr = VEHICLE_COLORS_BGR[vtype]
        jitter = self._rng.randint(-22, 22)
        color = (
            max(32, min(255, base_bgr[0] + jitter)),
            max(32, min(255, base_bgr[1] + jitter)),
            max(32, min(255, base_bgr[2] + jitter)),
        )

        self._vehicles.append(
            SimVehicle3D(
                uid=self._next_uid,
                vtype=vtype,
                origin=origin,
                dest=dest,
                control_pts=pts,
                path_len_m=path_len_m,
                speed_mps=speed_mps,
                length_m=len_m,
                width_m=wid_m,
                height_m=hgt_m,
                color_bgr=color,
            )
        )
        self._next_uid += 1

    def _render_vehicle_3d(
        self,
        frame: np.ndarray,
        v: SimVehicle3D,
        x_m: float,
        y_m: float,
        heading: float,
    ) -> np.ndarray | None:
        """개별 차량을 실제 높이(Z=height_m)를 가진 3D 볼륨 박스로 원근 투영 렌더링하고 8꼭짓점 픽셀 좌표를 반환한다."""
        ch, sh = math.cos(heading), math.sin(heading)
        fx, fy = ch * (0.5 * v.length_m), sh * (0.5 * v.length_m)
        # 진행 방향의 우측 단위벡터: (sh, -ch)
        rx, ry = sh * (0.5 * v.width_m), -ch * (0.5 * v.width_m)

        # 바닥 4꼭짓점 [전좌(FL), 전우(FR), 후우(RR), 후좌(RL)]
        base_xy = [
            (x_m + fx - rx, y_m + fy - ry),
            (x_m + fx + rx, y_m + fy + ry),
            (x_m - fx + rx, y_m - fy + ry),
            (x_m - fx - rx, y_m - fy - ry),
        ]

        # 1) 지면(Z=0.03) 태양광 그림자 투영
        shadow_3d = np.array([(px + 0.85, py - 0.65, 0.03) for px, py in base_xy], dtype=np.float64)
        sh_px, sh_cz = self._cam.project_points_px(shadow_3d, self.width, self.height)
        if np.any(sh_cz <= 1.2):
            return None
        cv2.fillPoly(frame, [np.round(sh_px).astype(np.int32)], (24, 27, 30), cv2.LINE_AA)

        # 2) 3D 차체 8꼭짓점 투영 (바닥 0..3 at Z=0.12m, 지붕 4..7 at Z=v.height_m)
        z_bot = 0.12
        z_top = v.height_m
        # 승용차는 지붕 캐빈이 전후로 약간 안쪽으로 들어간 사다리꼴 형태, 버스/트럭은 직육면체 볼륨
        roof_shrink = 0.72 if v.vtype == "car" else (0.85 if v.vtype == "motorcycle" else 0.96)
        rfx, rfy = fx * roof_shrink, fy * roof_shrink
        rrx, rry = rx * (0.88 if v.vtype == "car" else 0.96), ry * (0.88 if v.vtype == "car" else 0.96)
        roof_xy = [
            (x_m + rfx - rrx, y_m + rfy - rry),
            (x_m + rfx + rrx, y_m + rfy + rry),
            (x_m - rfx + rrx, y_m - rfy + rry),
            (x_m - rfx - rrx, y_m - rfy - rry),
        ]

        verts_3d = np.array(
            [(bx, by, z_bot) for bx, by in base_xy] + [(tx, ty, z_top) for tx, ty in roof_xy],
            dtype=np.float64,
        )
        pts_px, cz = self._cam.project_points_px(verts_3d, self.width, self.height)
        if np.any(cz <= 1.2):
            return None
        ip = np.round(pts_px).astype(np.int32)

        # 측면 4개 면을 카메라 거리 역순(먼 면 -> 가까운 면)으로 그린 뒤 최상단 지붕면을 덮어 입체감 완성
        faces = [
            ([0, 1, 5, 4], _scale_bgr(v.color_bgr, 0.88)),  # 전면(Front)
            ([1, 2, 6, 5], _scale_bgr(v.color_bgr, 0.76)),  # 우측면(Right)
            ([2, 3, 7, 6], _scale_bgr(v.color_bgr, 0.68)),  # 후면(Rear)
            ([3, 0, 4, 7], _scale_bgr(v.color_bgr, 0.84)),  # 좌측면(Left)
        ]
        ordered_faces = sorted(
            faces,
            key=lambda item: float(np.mean(cz[item[0]])),
            reverse=True,
        )
        edge_col = _scale_bgr(v.color_bgr, 0.42)
        for idxs, fcol in ordered_faces:
            poly = ip[idxs]
            cv2.fillPoly(frame, [poly], fcol, cv2.LINE_AA)
            cv2.polylines(frame, [poly], True, edge_col, 1, cv2.LINE_AA)

        # 전면 유리창 하이라이트 (전면 0-1-5-4 상반부)
        ws_poly = np.array(
            [
                0.35 * pts_px[0] + 0.65 * pts_px[4],
                0.35 * pts_px[1] + 0.65 * pts_px[5],
                0.08 * pts_px[1] + 0.92 * pts_px[5],
                0.08 * pts_px[0] + 0.92 * pts_px[4],
            ],
            dtype=np.int32,
        )
        cv2.fillPoly(frame, [ws_poly], (48, 60, 74), cv2.LINE_AA)

        # 지붕(Roof: 4-5-6-7) 가장 밝은 태양광 반사톤
        roof_poly = ip[[4, 5, 6, 7]]
        cv2.fillPoly(frame, [roof_poly], _scale_bgr(v.color_bgr, 1.08), cv2.LINE_AA)
        cv2.polylines(frame, [roof_poly], True, edge_col, 1, cv2.LINE_AA)

        return pts_px

    def step(
        self,
        dt_override: float | None = None,
    ) -> tuple[np.ndarray, list[tuple[float, float, float, float, float, VehicleClassKey]]]:
        """3D 시뮬레이션을 한 프레임 진행하고 (경사 원근 BGR 프레임, 3D 실루엣 기반 2D 관측 박스)를 반환한다."""
        now = time.monotonic()
        dt = (
            float(dt_override)
            if dt_override is not None
            else min(0.1, max(0.005, now - self._last_ts))
        )
        self._last_ts = now
        self._sim_clock += dt

        cur_key = (
            self.width,
            self.height,
            self.layout,
            round(self.pitch_deg, 1),
            round(self.yaw_deg, 1),
            round(self.roll_deg, 1),
        )
        if self._bg_cache is None or self._bg_key != cur_key:
            self._build_background()

        rate_map = {"low": 0.95, "normal": 1.95, "high": 3.35}
        max_veh_map = {"low": 8, "normal": 16, "high": 26}
        spawn_rate = rate_map.get(self.density, 1.95)
        max_vehicles = max_veh_map.get(self.density, 16)

        self._spawn_accum += dt * spawn_rate
        while self._spawn_accum >= 1.0:
            self._spawn_accum -= 1.0
            if len(self._vehicles) < max_vehicles:
                self._spawn_vehicle()

        frame = self._bg_cache.copy()  # type: ignore[union-attr]
        frame[0, 0, 0] = int(self._sim_clock * 30) % 255

        # 1) 현재 3D 지면 위치 평가 및 전방 안전거리(m) 기반 차량 추종 감속
        positions: list[tuple[SimVehicle3D, float, float, float]] = []
        for v in self._vehicles:
            xm, ym, hd = _cubic_bezier_2d(v.control_pts, v.t)
            positions.append((v, xm, ym, hd))

        updated_states: list[tuple[SimVehicle3D, float, float, float, float]] = []
        alive: list[SimVehicle3D] = []
        for idx, (v, xm, ym, hd) in enumerate(positions):
            ux, uy = math.cos(hd), math.sin(hd)
            speed_scale = 1.0
            safe_gap_m = 0.5 * v.length_m + 7.5
            for jdx, (other, ox, oy, _) in enumerate(positions):
                if idx == jdx:
                    continue
                dx, dy = ox - xm, oy - ym
                dist_m = math.hypot(dx, dy)
                if dist_m < safe_gap_m + 8.0:
                    forward_dot = (dx * ux + dy * uy) / max(0.1, dist_m)
                    if forward_dot > 0.78:
                        speed_scale = min(
                            speed_scale,
                            max(0.16, (dist_m - safe_gap_m * 0.72) / max(2.0, safe_gap_m)),
                        )

            v.t += (v.speed_mps * speed_scale * dt) / v.path_len_m
            if v.t > 1.02:
                continue

            nx_m, ny_m, nhd = _cubic_bezier_2d(v.control_pts, min(1.0, v.t))
            v.heading = nhd
            alive.append(v)

            cam_depth = float(
                np.dot(
                    np.array([nx_m, ny_m, 0.5 * v.height_m], dtype=np.float64) - self._cam.cam_pos,
                    self._cam.fwd,
                )
            )
            updated_states.append((v, nx_m, ny_m, nhd, cam_depth))

        # 2) Painter's Algorithm: 카메라에서 먼(상단 원거리) 차량부터 가까운(하단 근거리) 차량 순으로 렌더링
        updated_states.sort(key=lambda item: item[4], reverse=True)

        detections: list[tuple[float, float, float, float, float, VehicleClassKey]] = []
        for v, xm, ym, hd, _ in updated_states:
            pts_px = self._render_vehicle_3d(frame, v, xm, ym, hd)
            if pts_px is None:
                continue

            x1 = float(np.min(pts_px[:, 0])) + self._rng.uniform(-1.2, 1.2)
            y1 = float(np.min(pts_px[:, 1])) + self._rng.uniform(-1.2, 1.2)
            x2 = float(np.max(pts_px[:, 0])) + self._rng.uniform(-1.2, 1.2)
            y2 = float(np.max(pts_px[:, 1])) + self._rng.uniform(-1.2, 1.2)

            if x2 < 4.0 or y2 < 4.0 or x1 > self.width - 4.0 or y1 > self.height - 4.0:
                continue
            # 2% 확률 순간 가림 시뮬레이션 -> ByteTrack 칼만 필터 복구 검증
            if self._rng.random() < 0.02:
                continue

            x1 = max(0.0, min(float(self.width - 4), x1))
            y1 = max(0.0, min(float(self.height - 4), y1))
            x2 = max(x1 + 5.0, min(float(self.width), x2))
            y2 = max(y1 + 5.0, min(float(self.height), y2))

            obs_type: VehicleClassKey = v.vtype
            conf = self._rng.uniform(0.60, 0.95)
            if self._rng.random() < 0.04:
                obs_type = "truck" if v.vtype == "bus" else "car"
                conf = self._rng.uniform(0.26, 0.44)

            detections.append((x1, y1, x2, y2, conf, obs_type))

        self._vehicles = alive
        return frame, detections
