"""비스듬히 내려다보는 고지대·옥상·육교 경사 카메라(Oblique View) 원근 투영 및 호모그래피 보정 엔진.

탑뷰(90° 수직 부감)가 아닌 실제 현장 경사 카메라(부각 15°~70°, 대각선 방위각 회전 포함) 환경에서:
1. 차량 3D 차체 높이(버스·화물트럭 지붕 시차)로 인한 인접 차선 오검출을 막기 위해 바운딩 박스 하단 타이어 접지점(Ground Contact Point)을 추출한다.
2. 4점 원근 사각형(Perspective Quad) <-> 평면 지면 좌표계(Rectified Ground Plane) 간 3x3 호모그래피(Homography) 행렬을 계산한다.
3. 지면 좌표계에서 주행 벡터·진입/진출 법선·삼거리 직진 각도·원거리 추적 반경을 계산하여 경사 원근 왜곡에 100% 불변인 카운팅을 보장한다.
"""

from __future__ import annotations

import math
from typing import Any, Literal

import cv2
import numpy as np

STOP_LINE_DIST_M = 15.2
ROAD_HALF_WIDTH_M = 8.6


def recommended_ground_anchor_y(pitch_deg: float) -> float:
    """카메라 부각(8°~88.5°)에 따른 3D 투영 기하 기반 차량 바운딩 박스 최적 타이어 접지점 Y 비율(0..1).

    저각(10°~20°)에서는 타이어 접지점이 박스 하단(~0.93~0.95)에 위치하고,
    고층 급경사(75°~88°)로 올라갈수록 지붕과 바닥의 투영 중심이 겹치므로 박스 중앙(~0.52~0.64)으로 수렴한다.
    """
    rad = math.radians(max(8.0, min(88.5, float(pitch_deg))))
    anchor = 1.0 - (0.5 * math.sin(rad)) / (math.sin(rad) + 1.35 * math.cos(rad))
    return round(max(0.52, min(0.95, anchor)), 3)


def wrap_yaw_deg(yaw_deg: float) -> float:
    """방위각을 [-180.0, 180.0] 범위로 정규화한다 (+180.0 유지)."""
    val = float(yaw_deg)
    if abs(val - 180.0) < 1e-9:
        return 180.0
    wrapped = ((val + 180.0) % 360.0) - 180.0
    return 180.0 if abs(wrapped + 180.0) < 1e-9 and val > 0 else wrapped


def crop_zoom_window(
    zoom_factor: float, cx: float = 0.5, cy: float = 0.5
) -> tuple[float, float, float, float]:
    """정규화 좌표(0..1) 기준 확대 배율(1.0~5.0)과 중심(cx, cy)의 크롭 창 (u0, v0, u1, v1)을 반환한다."""
    z = max(1.0, min(5.0, float(zoom_factor)))
    half = 0.5 / z
    eff_cx = max(half, min(1.0 - half, float(cx)))
    eff_cy = max(half, min(1.0 - half, float(cy)))
    return (eff_cx - half, eff_cy - half, eff_cx + half, eff_cy + half)


def _clip_segment_2d_box(
    p1: tuple[float, float],
    p2: tuple[float, float],
    xmin: float,
    ymin: float,
    xmax: float,
    ymax: float,
) -> tuple[tuple[float, float], tuple[float, float]] | None:
    """Liang-Barsky 알고리즘으로 2D 선분을 직사각형 영역에 직선성(colinearity)을 유지하며 클리핑한다."""
    x0, y0 = float(p1[0]), float(p1[1])
    x1, y1 = float(p2[0]), float(p2[1])
    dx, dy = x1 - x0, y1 - y0
    t0, t1 = 0.0, 1.0

    for p, q in (
        (-dx, x0 - xmin),
        (dx, xmax - x0),
        (-dy, y0 - ymin),
        (dy, ymax - y0),
    ):
        if abs(p) < 1e-12:
            if q < 0.0:
                return None
        else:
            r = q / p
            if p < 0.0:
                if r > t1:
                    return None
                if r > t0:
                    t0 = r
            else:
                if r < t0:
                    return None
                if r < t1:
                    t1 = r

    return (
        (x0 + t0 * dx, y0 + t0 * dy),
        (x0 + t1 * dx, y0 + t1 * dy),
    )


def is_legacy_topview_gates(gates: list[Any]) -> bool:
    """이전 버전의 수직 탑뷰(90°) 기본 게이트 좌표인지 판별하여 비스듬한 원근 기본값으로 자동 마이그레이션한다."""
    if len(gates) == 4:
        pts = [(round(g.p1[0], 2), round(g.p1[1], 2), round(g.p2[0], 2), round(g.p2[1], 2)) for g in gates]
        legacy_4 = [
            (0.38, 0.22, 0.62, 0.22),
            (0.76, 0.34, 0.76, 0.66),
            (0.38, 0.78, 0.62, 0.78),
            (0.24, 0.34, 0.24, 0.66),
        ]
        return pts == legacy_4
    if len(gates) == 3:
        pts = [(round(g.p1[0], 2), round(g.p1[1], 2), round(g.p2[0], 2), round(g.p2[1], 2)) for g in gates]
        legacy_3 = [
            (0.24, 0.34, 0.24, 0.62),
            (0.76, 0.34, 0.76, 0.62),
            (0.38, 0.76, 0.62, 0.76),
        ]
        return pts == legacy_3
    return False


class PinholeObliqueCamera:
    """저각 폴대·육교·건물 옥상·고층 급경사·360° 전방위·기울어진 거치대·광학 줌까지 모사하는 3D 핀홀 카메라 모델.

    우향 직교 세계 좌표계 (단위: m):
      +X: 동측, -X: 서측
      +Y: 북측, -Y: 남측
      +Z: 지면(Z=0) 기준 수직 상방 높이
    """

    def __init__(
        self,
        pitch_deg: float = 32.0,
        yaw_deg: float = -8.0,
        distance_m: float | None = None,
        fov_v_deg: float = 39.0,
        aspect: float = 16.0 / 9.0,
        roll_deg: float = 0.0,
        zoom_factor: float = 1.0,
        zoom_center_x: float = 0.5,
        zoom_center_y: float = 0.5,
    ) -> None:
        self.pitch_deg = max(8.0, min(88.5, float(pitch_deg)))
        self.yaw_deg = wrap_yaw_deg(yaw_deg)
        self.roll_deg = max(-30.0, min(30.0, float(roll_deg)))
        self.fov_v_deg = max(6.0, min(68.0, float(fov_v_deg)))
        self.aspect = max(0.5, float(aspect))
        self.zoom_factor = max(1.0, min(5.0, float(zoom_factor)))
        self.zoom_center_x = max(0.05, min(0.95, float(zoom_center_x)))
        self.zoom_center_y = max(0.05, min(0.95, float(zoom_center_y)))
        self.u0, self.v0, self.u1, self.v1 = crop_zoom_window(
            self.zoom_factor, self.zoom_center_x, self.zoom_center_y
        )

        if distance_m is None:
            if self.pitch_deg <= 35.0:
                dist = 48.0 + max(0.0, 20.0 - self.pitch_deg) * 0.35
            else:
                dist = 48.0 + 22.0 * ((self.pitch_deg - 35.0) / 53.5)
        else:
            dist = max(24.0, float(distance_m))
        self.distance_m = dist

        pitch = math.radians(self.pitch_deg)
        yaw = math.radians(self.yaw_deg)

        # 360° 전방위 회전에 대해 대칭인 주시점 오프셋 (시선 반대 방향으로 1.2m*cos(pitch) 이동)
        t_shift = 1.2 * math.cos(pitch)
        self.target = np.array(
            [math.sin(yaw) * t_shift, -math.cos(yaw) * t_shift, 0.0],
            dtype=np.float64,
        )
        offset = self.distance_m * np.array(
            [
                math.sin(yaw) * math.cos(pitch),
                -math.cos(yaw) * math.cos(pitch),
                math.sin(pitch),
            ],
            dtype=np.float64,
        )
        self.cam_pos = self.target + offset

        fwd = self.target - self.cam_pos
        fwd /= max(1e-9, float(np.linalg.norm(fwd)))
        up_world = np.array([0.0, 0.0, 1.0], dtype=np.float64)
        right = np.cross(fwd, up_world)
        rn = float(np.linalg.norm(right))
        if rn < 1e-7:
            right = np.array([math.cos(yaw), math.sin(yaw), 0.0], dtype=np.float64)
            rn = max(1e-9, float(np.linalg.norm(right)))
        right /= rn
        up = np.cross(right, fwd)

        # 카메라 수평 기울기(Roll) 회전 적용
        if abs(self.roll_deg) >= 1e-6:
            roll = math.radians(self.roll_deg)
            cr, sr = math.cos(roll), math.sin(roll)
            right_r = right * cr + up * sr
            up_r = -right * sr + up * cr
            right, up = right_r, up_r

        self.fwd = fwd
        self.right = right
        self.up = up
        self.fy = 0.5 / math.tan(math.radians(self.fov_v_deg) * 0.5)
        self.fx = self.fy / self.aspect

    def _apply_zoom_norm(self, nx: float, ny: float) -> tuple[float, float]:
        if self.zoom_factor <= 1.0001:
            return (nx, ny)
        return (
            (nx - self.u0) * self.zoom_factor,
            (ny - self.v0) * self.zoom_factor,
        )

    def to_camera_space(self, pts_xyz: np.ndarray) -> np.ndarray:
        """3D 월드 좌표 [N, 3] -> 카메라 좌표계 [N, 3] (cx, cy, cz; cz 클리핑 없음)."""
        rel = pts_xyz.astype(np.float64) - self.cam_pos[None, :]
        cx = rel @ self.right
        cy = rel @ self.up
        cz = rel @ self.fwd
        return np.stack([cx, cy, cz], axis=1)

    def project_point(self, x_m: float, y_m: float, z_m: float = 0.0) -> tuple[float, float]:
        """3D 월드 좌표 (x, y, z) -> 정규화 화면 좌표 (nx, ny)."""
        v = np.array([x_m, y_m, z_m], dtype=np.float64) - self.cam_pos
        cz = max(0.5, float(np.dot(v, self.fwd)))
        cx = float(np.dot(v, self.right))
        cy = float(np.dot(v, self.up))
        nx = 0.5 + (cx / cz) * self.fx
        ny = 0.5 - (cy / cz) * self.fy
        nx, ny = self._apply_zoom_norm(nx, ny)
        return (float(nx), float(ny))

    def project_points_px(
        self, pts_xyz: np.ndarray, width: int, height: int
    ) -> tuple[np.ndarray, np.ndarray]:
        """다중 3D 점 배열 [N, 3] -> (픽셀 좌표 [N, 2], 실제 카메라 깊이 [N])."""
        cam = self.to_camera_space(pts_xyz)
        cz_raw = cam[:, 2]
        cz_safe = np.maximum(0.5, cz_raw)
        nx = 0.5 + (cam[:, 0] / cz_safe) * self.fx
        ny = 0.5 - (cam[:, 1] / cz_safe) * self.fy
        if self.zoom_factor > 1.0001:
            nx = (nx - self.u0) * self.zoom_factor
            ny = (ny - self.v0) * self.zoom_factor
        px = np.stack([nx * float(width), ny * float(height)], axis=1)
        return px, cz_raw

    def clip_polygon_px(
        self,
        pts_3d: list[tuple[float, float, float]],
        width: int,
        height: int,
        z_near: float = 1.0,
    ) -> np.ndarray | None:
        """Sutherland-Hodgman 3D 근평면(cz >= z_near) 클리핑 후 픽셀 다각형 [M, 2]을 반환한다."""
        if len(pts_3d) < 3:
            return None
        cam = self.to_camera_space(np.array(pts_3d, dtype=np.float64))
        clipped: list[np.ndarray] = []
        n = len(cam)
        for i in range(n):
            a = cam[i]
            b = cam[(i + 1) % n]
            a_in = float(a[2]) >= z_near
            b_in = float(b[2]) >= z_near
            if a_in and b_in:
                clipped.append(b)
            elif a_in and not b_in:
                denom = float(b[2] - a[2])
                if abs(denom) > 1e-9:
                    t = (z_near - float(a[2])) / denom
                    clipped.append(a + t * (b - a))
            elif not a_in and b_in:
                denom = float(b[2] - a[2])
                if abs(denom) > 1e-9:
                    t = (z_near - float(a[2])) / denom
                    clipped.append(a + t * (b - a))
                clipped.append(b)

        if len(clipped) < 3:
            return None

        arr = np.stack(clipped, axis=0)
        cz = np.maximum(z_near, arr[:, 2])
        nx = 0.5 + (arr[:, 0] / cz) * self.fx
        ny = 0.5 - (arr[:, 1] / cz) * self.fy
        if self.zoom_factor > 1.0001:
            nx = (nx - self.u0) * self.zoom_factor
            ny = (ny - self.v0) * self.zoom_factor
        px = np.clip(nx * float(width), -4.0 * width, 5.0 * width)
        py = np.clip(ny * float(height), -4.0 * height, 5.0 * height)
        return np.stack([px, py], axis=1)

    def clip_segment_px(
        self,
        p1: tuple[float, float, float],
        p2: tuple[float, float, float],
        width: int,
        height: int,
        z_near: float = 1.0,
    ) -> tuple[tuple[int, int], tuple[int, int]] | None:
        """3D 선분을 근평면(cz >= z_near) 및 안전 화면 영역에 클리핑해 픽셀 양 끝점을 반환한다."""
        cam = self.to_camera_space(np.array([p1, p2], dtype=np.float64))
        a, b = cam[0].copy(), cam[1].copy()
        a_in = float(a[2]) >= z_near
        b_in = float(b[2]) >= z_near
        if not a_in and not b_in:
            return None
        if not a_in:
            t = (z_near - float(a[2])) / (float(b[2] - a[2]) or 1e-9)
            a = a + t * (b - a)
        elif not b_in:
            t = (z_near - float(a[2])) / (float(b[2] - a[2]) or 1e-9)
            b = a + t * (b - a)

        anx = 0.5 + (float(a[0]) / max(z_near, float(a[2]))) * self.fx
        any_ = 0.5 - (float(a[1]) / max(z_near, float(a[2]))) * self.fy
        bnx = 0.5 + (float(b[0]) / max(z_near, float(b[2]))) * self.fx
        bny = 0.5 - (float(b[1]) / max(z_near, float(b[2]))) * self.fy
        anx, any_ = self._apply_zoom_norm(anx, any_)
        bnx, bny = self._apply_zoom_norm(bnx, bny)

        ax = anx * float(width)
        ay = any_ * float(height)
        bx = bnx * float(width)
        by = bny * float(height)

        clipped_2d = _clip_segment_2d_box(
            (ax, ay),
            (bx, by),
            -2.0 * width,
            -2.0 * height,
            3.0 * width,
            3.0 * height,
        )
        if clipped_2d is None:
            return None
        c1, c2 = clipped_2d
        return (
            (int(round(c1[0])), int(round(c1[1]))),
            (int(round(c2[0])), int(round(c2[1]))),
        )

    def default_quad_norm(self, r_m: float = STOP_LINE_DIST_M) -> list[list[float]]:
        """교차로 정지선 정사각형의 투영 4꼭짓점을 왜곡 클램핑 없이 정확한 평면 사영으로 반환한다."""
        best_out: list[list[float]] | None = None
        for scale in (1.0, 0.92, 0.84, 0.76, 0.68, 0.60, 0.52, 0.44, 0.36):
            q = r_m * scale
            corners_3d = np.array(
                [(-q, q, 0.0), (q, q, 0.0), (q, -q, 0.0), (-q, -q, 0.0)],
                dtype=np.float64,
            )
            cam = self.to_camera_space(corners_3d)
            if np.any(cam[:, 2] <= 1.2):
                continue
            pts: list[list[float]] = []
            inside = True
            for row in cam:
                nx = 0.5 + (float(row[0]) / float(row[2])) * self.fx
                ny = 0.5 - (float(row[1]) / float(row[2])) * self.fy
                nx, ny = self._apply_zoom_norm(nx, ny)
                if not (0.04 <= nx <= 0.96 and 0.04 <= ny <= 0.96):
                    inside = False
                pts.append([round(nx, 4), round(ny, 4)])
            best_out = pts
            if inside:
                return pts

        if best_out is not None:
            return [
                [round(max(0.03, min(0.97, x)), 4), round(max(0.03, min(0.97, y)), 4)]
                for x, y in best_out
            ]
        return [[0.27, 0.32], [0.66, 0.28], [0.85, 0.73], [0.20, 0.85]]

    def default_gates_raw(
        self,
        mode: Literal["4way", "3way", "2way", "custom"],
        r_m: float = STOP_LINE_DIST_M,
        w_m: float = ROAD_HALF_WIDTH_M,
    ) -> list[dict[str, Any]]:
        """전방위·저각~고층·Roll 회전·광학 줌 카메라 원근 정지선에 정확히 일치하는 기본 게이트 좌표 생성."""

        eff_r_m = (
            max(w_m + 1.15, r_m / min(1.56, self.zoom_factor**0.68))
            if self.zoom_factor > 1.05
            else r_m
        )

        def _proj_seg(
            a3: tuple[float, float, float], b3: tuple[float, float, float]
        ) -> tuple[list[float], list[float]]:
            p1 = self.project_point(*a3)
            p2 = self.project_point(*b3)
            clipped = _clip_segment_2d_box(p1, p2, 0.04, 0.04, 0.96, 0.96)
            if clipped is not None:
                c1, c2 = clipped
                return (
                    [round(c1[0], 4), round(c1[1], 4)],
                    [round(c2[0], 4), round(c2[1], 4)],
                )
            return (
                [round(max(0.04, min(0.96, p1[0])), 4), round(max(0.04, min(0.96, p1[1])), 4)],
                [round(max(0.04, min(0.96, p2[0])), 4), round(max(0.04, min(0.96, p2[1])), 4)],
            )

        w_p1, w_p2 = _proj_seg((-eff_r_m, w_m, 0.0), (-eff_r_m, -w_m, 0.0))
        e_p1, e_p2 = _proj_seg((eff_r_m, w_m, 0.0), (eff_r_m, -w_m, 0.0))

        if mode == "2way":
            return [
                {"id": "W", "name": "서측 방향", "p1": w_p1, "p2": w_p2, "color": "#38bdf8", "enabled": True},
                {"id": "E", "name": "동측 방향", "p1": e_p1, "p2": e_p2, "color": "#fbbf24", "enabled": True},
            ]

        s_p1, s_p2 = _proj_seg((-w_m, -eff_r_m, 0.0), (w_m, -eff_r_m, 0.0))

        if mode == "3way":
            return [
                {"id": "W", "name": "서측 도로", "p1": w_p1, "p2": w_p2, "color": "#38bdf8", "enabled": True},
                {"id": "E", "name": "동측 도로", "p1": e_p1, "p2": e_p2, "color": "#fbbf24", "enabled": True},
                {"id": "S", "name": "남측 도로", "p1": s_p1, "p2": s_p2, "color": "#34d399", "enabled": True},
            ]

        n_p1, n_p2 = _proj_seg((-w_m, eff_r_m, 0.0), (w_m, eff_r_m, 0.0))
        return [
            {"id": "N", "name": "북측 도로", "p1": n_p1, "p2": n_p2, "color": "#38bdf8", "enabled": True},
            {"id": "E", "name": "동측 도로", "p1": e_p1, "p2": e_p2, "color": "#fbbf24", "enabled": True},
            {"id": "S", "name": "남측 도로", "p1": s_p1, "p2": s_p2, "color": "#34d399", "enabled": True},
            {"id": "W", "name": "서측 도로", "p1": w_p1, "p2": w_p2, "color": "#fb7185", "enabled": True},
        ]


def _normalize_convex_quad(pts: np.ndarray) -> np.ndarray | None:
    """4개 꼭짓점 [4, 2]이 유효한 볼록 사각형인지 검증하고 항상 시계방향 화면 위상(det(H) > 0)으로 정규화한다."""
    if pts.shape != (4, 2) or not np.all(np.isfinite(pts)):
        return None
    q = pts.astype(np.float64).copy()
    signs: list[float] = []
    for i in range(4):
        p0 = q[i]
        p1 = q[(i + 1) % 4]
        p2 = q[(i + 2) % 4]
        cross = float((p1[0] - p0[0]) * (p2[1] - p1[1]) - (p1[1] - p0[1]) * (p2[0] - p1[0]))
        if abs(cross) < 1e-4:
            return None
        signs.append(cross)
    if not (all(s > 0 for s in signs) or all(s < 0 for s in signs)):
        return None

    area = 0.5 * abs(
        sum(
            float(q[i, 0] * q[(i + 1) % 4, 1] - q[(i + 1) % 4, 0] * q[i, 1])
            for i in range(4)
        )
    )
    if area < 0.010:
        return None

    # 화면 좌표계(+x 우, +y 하)에서 반시계방향(cross < 0)이면 P2/P4를 교환해 시계방향으로 통일
    # -> 좌/우회전 위상이 절대 거울 반전되지 않도록 보장
    if signs[0] < 0:
        q = q[[0, 3, 2, 1]]
    return q


def _is_valid_convex_quad(pts: np.ndarray) -> bool:
    """4개 꼭짓점 [4, 2]이 자기교차 없는 유효 볼록 사각형인지 검증한다."""
    return _normalize_convex_quad(pts) is not None


def derive_quad_from_gates_and_angles(
    gates: list[Any],
    pitch_deg: float = 32.0,
    yaw_deg: float = -8.0,
    roll_deg: float = 0.0,
    zoom_factor: float = 1.0,
    zoom_center_x: float = 0.5,
    zoom_center_y: float = 0.5,
) -> list[list[float]]:
    """활성 게이트 중심·등방 스케일과 카메라 부각·방위각·기울기·광학 줌을 결합해 원근 지면 기준 사각형을 산출한다."""
    cam = PinholeObliqueCamera(
        pitch_deg=pitch_deg,
        yaw_deg=yaw_deg,
        roll_deg=roll_deg,
        zoom_factor=zoom_factor,
        zoom_center_x=zoom_center_x,
        zoom_center_y=zoom_center_y,
    )
    base_quad = np.array(cam.default_quad_norm(), dtype=np.float64)
    active = [g for g in gates if getattr(g, "enabled", True)]
    if len(active) < 2:
        return [[round(float(x), 4), round(float(y), 4)] for x, y in base_quad]

    pts: list[tuple[float, float]] = []
    for g in active:
        pts.append((float(g.p1[0]), float(g.p1[1])))
        pts.append((float(g.p2[0]), float(g.p2[1])))
    arr = np.array(pts, dtype=np.float64)

    g_center = arr.mean(axis=0)
    b_center = base_quad.mean(axis=0)

    g_span = np.maximum(0.12, arr.max(axis=0) - arr.min(axis=0))
    b_span = np.maximum(0.12, base_quad.max(axis=0) - base_quad.min(axis=0))
    # 비등방 X/Y 스케일링 대신 등방 스케일(u_scale)을 사용해 원근 직각 평면 비율을 온전히 유지
    u_scale = float(np.clip(max(g_span[0] / b_span[0], g_span[1] / b_span[1]), 0.60, 1.45))

    offsets = base_quad - b_center
    # 꼭짓점을 개별 클램핑하지 않고 전체 스케일을 균일 축소하여 사영 변환 정밀도 보존
    max_s = u_scale
    for ox, oy in offsets:
        if ox > 1e-6:
            max_s = min(max_s, (0.97 - float(g_center[0])) / float(ox))
        elif ox < -1e-6:
            max_s = min(max_s, (float(g_center[0]) - 0.03) / float(-ox))
        if oy > 1e-6:
            max_s = min(max_s, (0.97 - float(g_center[1])) / float(oy))
        elif oy < -1e-6:
            max_s = min(max_s, (float(g_center[1]) - 0.03) / float(-oy))

    u_scale = max(0.25, min(u_scale, max_s))
    fitted = offsets * u_scale + g_center
    norm_q = _normalize_convex_quad(fitted)
    if norm_q is not None:
        return [[round(float(x), 4), round(float(y), 4)] for x, y in norm_q]
    return [[round(float(x), 4), round(float(y), 4)] for x, y in base_quad]


class ObliqueHomography:
    """화면 정규화 좌표(0..1) <-> 원근 보정 지면 평면(-1..1) 양방향 3x3 호모그래피 변환기."""

    def __init__(
        self,
        quad: list[list[float]] | None = None,
        enabled: bool = True,
        pitch_deg: float = 32.0,
        yaw_deg: float = -8.0,
        roll_deg: float = 0.0,
    ) -> None:
        self.enabled = enabled
        self.pitch_deg = max(8.0, min(88.5, float(pitch_deg)))
        self.yaw_deg = wrap_yaw_deg(yaw_deg)
        self.roll_deg = max(-30.0, min(30.0, float(roll_deg)))

        default_q = PinholeObliqueCamera(
            pitch_deg=self.pitch_deg,
            yaw_deg=self.yaw_deg,
            roll_deg=self.roll_deg,
        ).default_quad_norm()
        raw_q = np.array(quad if quad and len(quad) == 4 else default_q, dtype=np.float64)
        norm_q = _normalize_convex_quad(raw_q)
        if norm_q is None:
            norm_q = _normalize_convex_quad(np.array(default_q, dtype=np.float64))
            if norm_q is None:
                norm_q = np.array([[0.27, 0.32], [0.66, 0.28], [0.85, 0.73], [0.20, 0.85]], dtype=np.float64)
        self.quad: list[list[float]] = [[round(float(x), 4), round(float(y), 4)] for x, y in norm_q]

        # 정준 평면 지면 사각형: 항상 시계방향 위상(det(H) > 0)으로 원근·회전 왜곡만 제거
        dst_ground = np.array(
            [[-1.0, -1.0], [1.0, -1.0], [1.0, 1.0], [-1.0, 1.0]],
            dtype=np.float32,
        )
        src_img = norm_q.astype(np.float32)

        if self.enabled:
            self._h_img2g = cv2.getPerspectiveTransform(src_img, dst_ground).astype(np.float64)
            self._h_g2img = cv2.getPerspectiveTransform(dst_ground, src_img).astype(np.float64)
        else:
            self._h_img2g = np.array([[2.0, 0.0, -1.0], [0.0, 2.0, -1.0], [0.0, 0.0, 1.0]], dtype=np.float64)
            self._h_g2img = np.array([[0.5, 0.0, 0.5], [0.0, 0.5, 0.5], [0.0, 0.0, 1.0]], dtype=np.float64)

    def img_to_ground(self, nx: float, ny: float) -> tuple[float, float]:
        """정규화 이미지 좌표 (nx, ny) -> 원근 왜곡이 제거된 평면 도로 지면 좌표 (gx, gy)."""
        if not self.enabled:
            return (2.0 * nx - 1.0, 2.0 * ny - 1.0)
        h = self._h_img2g
        denom = h[2, 0] * nx + h[2, 1] * ny + h[2, 2]
        if abs(denom) < 1e-7:
            denom = 1e-7 if denom >= 0 else -1e-7
        gx = (h[0, 0] * nx + h[0, 1] * ny + h[0, 2]) / denom
        gy = (h[1, 0] * nx + h[1, 1] * ny + h[1, 2]) / denom
        return (float(max(-8.0, min(8.0, gx))), float(max(-8.0, min(8.0, gy))))

    def ground_to_img(self, gx: float, gy: float) -> tuple[float, float]:
        """평면 도로 지면 좌표 (gx, gy) -> 정규화 이미지 좌표 (nx, ny)."""
        if not self.enabled:
            return (0.5 * (gx + 1.0), 0.5 * (gy + 1.0))
        h = self._h_g2img
        denom = h[2, 0] * gx + h[2, 1] * gy + h[2, 2]
        if abs(denom) < 1e-7:
            denom = 1e-7 if denom >= 0 else -1e-7
        nx = (h[0, 0] * gx + h[0, 1] * gy + h[0, 2]) / denom
        ny = (h[1, 0] * gx + h[1, 1] * gy + h[1, 2]) / denom
        return (float(nx), float(ny))

    def depth_scale_at(self, ny: float, nx: float = 0.5) -> float:
        """화면 임의 위치 (nx, ny)에서의 2D 사영 호모그래피 기반 정확한 원근 픽셀 스케일 비율.

        360° 전방위 방위각(종방향 ±90°·역방향 180° 포함), 수평 기울기(Roll), 수동 4점 사각형에서도
        교차로 중앙=1.0, 소실점 원거리 방향 <1.0, 근거리 방향 >1.0을 정확히 계산한다.
        """
        if not self.enabled:
            return 1.0
        gx, gy = self.img_to_ground(float(nx), float(ny))
        w0 = float(self._h_g2img[2, 2])
        wg = float(self._h_g2img[2, 0] * gx + self._h_g2img[2, 1] * gy + w0)
        if abs(wg) < 1e-6 or (w0 * wg) <= 0.0:
            return 1.0
        return float(max(0.35, min(2.4, w0 / wg)))

    def ground_grid_lines(self, divisions: int = 4) -> list[list[list[float]]]:
        """원근 보정 사각형 내부의 3D 지면 격자선 목록 [[[x1,y1],[x2,y2]], ...] 반환 (시각화 가이드용)."""
        lines: list[list[list[float]]] = []
        steps = max(2, divisions)
        for i in range(steps + 1):
            u = -1.0 + 2.0 * (i / steps)
            p_top = self.ground_to_img(u, -1.0)
            p_bot = self.ground_to_img(u, 1.0)
            lines.append([[round(p_top[0], 4), round(p_top[1], 4)], [round(p_bot[0], 4), round(p_bot[1], 4)]])

            p_left = self.ground_to_img(-1.0, u)
            p_right = self.ground_to_img(1.0, u)
            lines.append([[round(p_left[0], 4), round(p_left[1], 4)], [round(p_right[0], 4), round(p_right[1], 4)]])
        return lines
