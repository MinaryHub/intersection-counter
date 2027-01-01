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
    """카메라 부각(내려다보는 각도)에 따른 차량 바운딩 박스 내 최적 타이어 접지점 Y 비율(0..1)."""
    clamped = max(15.0, min(75.0, float(pitch_deg)))
    return round(max(0.74, min(0.93, 0.96 - 0.003 * clamped)), 3)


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
    """실제 건물 옥상·육교·폴대 설치 CCTV를 모사하는 3D 핀홀 경사 카메라 투영 모델.

    우향 직교 세계 좌표계 (단위: m):
      +X: 동측(화면 우측), -X: 서측(화면 좌측)
      +Y: 북측(화면 상단 원거리), -Y: 남측(화면 하단 근거리)
      +Z: 지면(Z=0) 기준 수직 상방 높이
    """

    def __init__(
        self,
        pitch_deg: float = 32.0,
        yaw_deg: float = -8.0,
        distance_m: float = 48.0,
        fov_v_deg: float = 39.0,
        aspect: float = 16.0 / 9.0,
    ) -> None:
        self.pitch_deg = max(15.0, min(72.0, float(pitch_deg)))
        self.yaw_deg = max(-60.0, min(60.0, float(yaw_deg)))
        self.distance_m = max(24.0, float(distance_m))
        self.fov_v_deg = max(20.0, min(65.0, float(fov_v_deg)))
        self.aspect = max(0.5, float(aspect))

        pitch = math.radians(self.pitch_deg)
        yaw = math.radians(self.yaw_deg)

        # 원거리·근거리 진입로가 16:9 화면 안에 균형 있게 들어오도록 주시점을 소폭 남측(-1.2m)에 배치
        self.target = np.array([0.0, -1.2, 0.0], dtype=np.float64)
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
        fwd /= np.linalg.norm(fwd)
        up_world = np.array([0.0, 0.0, 1.0], dtype=np.float64)
        right = np.cross(fwd, up_world)
        right /= max(1e-9, float(np.linalg.norm(right)))
        up = np.cross(right, fwd)

        self.fwd = fwd
        self.right = right
        self.up = up
        self.fy = 0.5 / math.tan(math.radians(self.fov_v_deg) * 0.5)
        self.fx = self.fy / self.aspect

    def project_point(self, x_m: float, y_m: float, z_m: float = 0.0) -> tuple[float, float]:
        """3D 월드 좌표 (x, y, z) -> 정규화 화면 좌표 (nx, ny)."""
        v = np.array([x_m, y_m, z_m], dtype=np.float64) - self.cam_pos
        cz = max(0.5, float(np.dot(v, self.fwd)))
        cx = float(np.dot(v, self.right))
        cy = float(np.dot(v, self.up))
        nx = 0.5 + (cx / cz) * self.fx
        ny = 0.5 - (cy / cz) * self.fy
        return (float(nx), float(ny))

    def project_points_px(
        self, pts_xyz: np.ndarray, width: int, height: int
    ) -> tuple[np.ndarray, np.ndarray]:
        """다중 3D 점 배열 [N, 3] -> (픽셀 좌표 [N, 2], 카메라 깊이 [N])."""
        rel = pts_xyz.astype(np.float64) - self.cam_pos[None, :]
        cz = np.maximum(0.5, rel @ self.fwd)
        cx = rel @ self.right
        cy = rel @ self.up
        nx = 0.5 + (cx / cz) * self.fx
        ny = 0.5 - (cy / cz) * self.fy
        px = np.stack([nx * float(width), ny * float(height)], axis=1)
        return px, cz

    def default_quad_norm(self, r_m: float = STOP_LINE_DIST_M) -> list[list[float]]:
        """교차로 정지선 사각형 [NW(원거리 좌상), NE(원거리 우상), SE(근거리 우하), SW(근거리 좌하)] 정규화 좌표."""
        corners_3d = [
            (-r_m, r_m, 0.0),
            (r_m, r_m, 0.0),
            (r_m, -r_m, 0.0),
            (-r_m, -r_m, 0.0),
        ]
        out: list[list[float]] = []
        for x, y, z in corners_3d:
            nx, ny = self.project_point(x, y, z)
            out.append([round(max(0.03, min(0.97, nx)), 4), round(max(0.03, min(0.97, ny)), 4)])
        return out

    def default_gates_raw(
        self,
        mode: Literal["4way", "3way", "2way", "custom"],
        r_m: float = STOP_LINE_DIST_M,
        w_m: float = ROAD_HALF_WIDTH_M,
    ) -> list[dict[str, Any]]:
        """비스듬한 카메라 원근 투영 정지선에 정확히 일치하는 양방향 직선·삼거리·사거리 기본 게이트 좌표 생성."""

        def _clamped(pt: tuple[float, float]) -> list[float]:
            return [round(max(0.03, min(0.97, pt[0])), 4), round(max(0.03, min(0.97, pt[1])), 4)]

        w_p1 = _clamped(self.project_point(-r_m, w_m, 0.0))
        w_p2 = _clamped(self.project_point(-r_m, -w_m, 0.0))
        e_p1 = _clamped(self.project_point(r_m, w_m, 0.0))
        e_p2 = _clamped(self.project_point(r_m, -w_m, 0.0))

        if mode == "2way":
            return [
                {"id": "W", "name": "서측 방향", "p1": w_p1, "p2": w_p2, "color": "#38bdf8", "enabled": True},
                {"id": "E", "name": "동측 방향", "p1": e_p1, "p2": e_p2, "color": "#fbbf24", "enabled": True},
            ]

        s_p1 = _clamped(self.project_point(-w_m, -r_m, 0.0))
        s_p2 = _clamped(self.project_point(w_m, -r_m, 0.0))

        if mode == "3way":
            return [
                {"id": "W", "name": "서측 도로", "p1": w_p1, "p2": w_p2, "color": "#38bdf8", "enabled": True},
                {"id": "E", "name": "동측 도로", "p1": e_p1, "p2": e_p2, "color": "#fbbf24", "enabled": True},
                {"id": "S", "name": "남측 도로", "p1": s_p1, "p2": s_p2, "color": "#34d399", "enabled": True},
            ]

        n_p1 = _clamped(self.project_point(-w_m, r_m, 0.0))
        n_p2 = _clamped(self.project_point(w_m, r_m, 0.0))
        return [
            {"id": "N", "name": "북측 도로", "p1": n_p1, "p2": n_p2, "color": "#38bdf8", "enabled": True},
            {"id": "E", "name": "동측 도로", "p1": e_p1, "p2": e_p2, "color": "#fbbf24", "enabled": True},
            {"id": "S", "name": "남측 도로", "p1": s_p1, "p2": s_p2, "color": "#34d399", "enabled": True},
            {"id": "W", "name": "서측 도로", "p1": w_p1, "p2": w_p2, "color": "#fb7185", "enabled": True},
        ]


def _is_valid_convex_quad(pts: np.ndarray) -> bool:
    """4개 꼭짓점 [4, 2]가 자기교차 없는 볼록 사각형이고 충분한 면적을 가지는지 검증한다."""
    if pts.shape != (4, 2) or not np.all(np.isfinite(pts)):
        return False
    signs: list[float] = []
    for i in range(4):
        p0 = pts[i]
        p1 = pts[(i + 1) % 4]
        p2 = pts[(i + 2) % 4]
        cross = float((p1[0] - p0[0]) * (p2[1] - p1[1]) - (p1[1] - p0[1]) * (p2[0] - p1[0]))
        if abs(cross) < 1e-4:
            return False
        signs.append(cross)
    if not (all(s > 0 for s in signs) or all(s < 0 for s in signs)):
        return False
    area = 0.5 * abs(
        sum(
            float(pts[i, 0] * pts[(i + 1) % 4, 1] - pts[(i + 1) % 4, 0] * pts[i, 1])
            for i in range(4)
        )
    )
    return area >= 0.015


def derive_quad_from_gates_and_angles(
    gates: list[Any],
    pitch_deg: float = 32.0,
    yaw_deg: float = -8.0,
) -> list[list[float]]:
    """활성 게이트들의 중심·스케일과 카메라 부각/방위각을 결합해 원근 지면 기준 사각형을 자동 산출한다."""
    cam = PinholeObliqueCamera(pitch_deg=pitch_deg, yaw_deg=yaw_deg)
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
    scale = np.clip(g_span / b_span, 0.55, 1.55)

    fitted = (base_quad - b_center) * scale + g_center
    fitted[:, 0] = np.clip(fitted[:, 0], 0.02, 0.98)
    fitted[:, 1] = np.clip(fitted[:, 1], 0.02, 0.98)
    if _is_valid_convex_quad(fitted):
        return [[round(float(x), 4), round(float(y), 4)] for x, y in fitted]
    return [[round(float(x), 4), round(float(y), 4)] for x, y in base_quad]


class ObliqueHomography:
    """화면 정규화 좌표(0..1) <-> 원근 보정 지면 평면(-1..1) 양방향 3x3 호모그래피 변환기."""

    def __init__(
        self,
        quad: list[list[float]] | None = None,
        enabled: bool = True,
        pitch_deg: float = 32.0,
        yaw_deg: float = -8.0,
    ) -> None:
        self.enabled = enabled
        self.pitch_deg = pitch_deg
        self.yaw_deg = yaw_deg

        default_q = PinholeObliqueCamera(pitch_deg=pitch_deg, yaw_deg=yaw_deg).default_quad_norm()
        raw_q = np.array(quad if quad and len(quad) == 4 else default_q, dtype=np.float64)
        if not _is_valid_convex_quad(raw_q):
            raw_q = np.array(default_q, dtype=np.float64)
        self.quad: list[list[float]] = [[round(float(x), 4), round(float(y), 4)] for x, y in raw_q]

        # 정준 평면 지면 사각형: 화면 좌상/우상/우하/좌하와 동일한 시계방향 위상을 유지하면서 원근·경사 왜곡만 제거
        dst_ground = np.array(
            [[-1.0, -1.0], [1.0, -1.0], [1.0, 1.0], [-1.0, 1.0]],
            dtype=np.float32,
        )
        src_img = raw_q.astype(np.float32)

        if self.enabled:
            self._h_img2g = cv2.getPerspectiveTransform(src_img, dst_ground).astype(np.float64)
            self._h_g2img = cv2.getPerspectiveTransform(dst_ground, src_img).astype(np.float64)
        else:
            # 비활성화 시 단순 중심 기준 정규화 선형 매핑 [-1, 1]
            self._h_img2g = np.array([[2.0, 0.0, -1.0], [0.0, 2.0, -1.0], [0.0, 0.0, 1.0]], dtype=np.float64)
            self._h_g2img = np.array([[0.5, 0.0, 0.5], [0.0, 0.5, 0.5], [0.0, 0.0, 1.0]], dtype=np.float64)

        # 상단(원거리) 대비 하단(근거리)의 원근 스케일 비율 사전 계산
        top_w = float(np.linalg.norm(raw_q[1] - raw_q[0]))
        bot_w = float(np.linalg.norm(raw_q[2] - raw_q[3]))
        self._top_y = float(0.5 * (raw_q[0, 1] + raw_q[1, 1]))
        self._bot_y = max(self._top_y + 0.1, float(0.5 * (raw_q[2, 1] + raw_q[3, 1])))
        self._foreshorten_ratio = max(1.0, min(4.5, bot_w / max(0.05, top_w)))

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

    def depth_scale_at(self, ny: float) -> float:
        """화면 세로 위치 ny(0=상단 원거리, 1=하단 근거리)에서의 상대적 원근 픽셀 스케일 계수.

        교차로 중앙에서 ~1.0, 상단 원거리에서 ~0.55..0.75, 하단 근거리에서 ~1.35..1.85를 반환한다.
        """
        if not self.enabled:
            return 1.0
        alpha = (float(ny) - self._top_y) / max(0.1, self._bot_y - self._top_y)
        alpha = max(-0.35, min(1.35, alpha))
        # top_scale * ratio == bot_scale, 중앙(alpha=0.5)에서 1.0이 되도록 정규화
        mid_factor = 0.5 * (1.0 + self._foreshorten_ratio)
        raw = 1.0 + alpha * (self._foreshorten_ratio - 1.0)
        return float(max(0.38, min(2.2, raw / max(0.5, mid_factor))))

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
