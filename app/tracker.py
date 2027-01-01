"""칼만 필터(Kalman Filter) + 2단계 매칭 ByteTrack 다중 객체 추적기.

특징:
- 원거리 소형 차량 및 저프레임 환경에서도 ID 끊김을 방지하는 IoU + 중심거리 하이브리드 매칭
- 고신뢰도(1차) + 저신뢰도(2차) ByteTrack 연관으로 순간 가림(Occlusion) 복구
- 궤적 전체에 걸친 차종 신뢰도 누적 투표(Weighted Class Voting)로 단일 프레임 오분류 제거
- 고정 크기 데크(deque)와 즉시 가비지 정리로 수 일 연속 구동 시 메모리 누수 0 보장
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import math

import numpy as np
from scipy.optimize import linear_sum_assignment

from .models import VehicleClassKey


class SimpleBoxKalman:
    """등속도 모델 [cx, cy, w, h, vx, vy, vw, vh] 선형 칼만 필터."""

    def __init__(self, x1: float, y1: float, x2: float, y2: float) -> None:
        cx = 0.5 * (x1 + x2)
        cy = 0.5 * (y1 + y2)
        w = max(4.0, x2 - x1)
        h = max(4.0, y2 - y1)

        self.x = np.array([cx, cy, w, h, 0.0, 0.0, 0.0, 0.0], dtype=np.float64)
        self.P = np.diag([16.0, 16.0, 25.0, 25.0, 144.0, 144.0, 36.0, 36.0])

        self.F = np.eye(8, dtype=np.float64)
        for i in range(4):
            self.F[i, i + 4] = 1.0

        self.H = np.zeros((4, 8), dtype=np.float64)
        for i in range(4):
            self.H[i, i] = 1.0

        self.Q = np.diag([4.0, 4.0, 4.0, 4.0, 18.0, 18.0, 4.0, 4.0])
        self.R = np.diag([9.0, 9.0, 16.0, 16.0])

    def predict(self) -> tuple[float, float, float, float]:
        self.x = self.F @ self.x
        self.x[2] = max(4.0, self.x[2])
        self.x[3] = max(4.0, self.x[3])
        self.P = self.F @ self.P @ self.F.T + self.Q
        return self.to_xyxy()

    def update(self, x1: float, y1: float, x2: float, y2: float) -> tuple[float, float, float, float]:
        z = np.array(
            [0.5 * (x1 + x2), 0.5 * (y1 + y2), max(4.0, x2 - x1), max(4.0, y2 - y1)],
            dtype=np.float64,
        )
        y = z - (self.H @ self.x)
        S = self.H @ self.P @ self.H.T + self.R
        K = self.P @ self.H.T @ np.linalg.inv(S)
        self.x = self.x + K @ y
        self.x[2] = max(4.0, self.x[2])
        self.x[3] = max(4.0, self.x[3])
        I = np.eye(8, dtype=np.float64)
        self.P = (I - K @ self.H) @ self.P
        return self.to_xyxy()

    def to_xyxy(self) -> tuple[float, float, float, float]:
        cx, cy, w, h = self.x[0], self.x[1], self.x[2], self.x[3]
        return (
            float(cx - 0.5 * w),
            float(cy - 0.5 * h),
            float(cx + 0.5 * w),
            float(cy + 0.5 * h),
        )


@dataclass
class TrackedVehicle:
    """추적 중인 개별 차량 객체."""

    track_id: int
    bbox: tuple[float, float, float, float]
    kalman: SimpleBoxKalman
    first_seen_ts: float
    last_seen_ts: float
    hits: int = 1
    age: int = 1
    time_since_update: int = 0
    class_votes: dict[VehicleClassKey, float] = field(
        default_factory=lambda: {"car": 0.0, "bus": 0.0, "truck": 0.0, "motorcycle": 0.0}
    )
    latest_conf: float = 0.0
    # 고정 상한 궤적 버퍼: (timestamp, norm_x, norm_y)
    trail: deque[tuple[float, float, float]] = field(default_factory=lambda: deque(maxlen=48))

    def add_vote(
        self,
        vtype: VehicleClassKey,
        conf: float,
        area_px: float,
        depth_scale: float = 1.0,
    ) -> None:
        # 원근 깊이 스케일로 정규화한 차체 면적 가중치 적용 (원거리 상단 차량과 근거리 하단 차량 공정 투표)
        norm_area = area_px / max(0.25, depth_scale * depth_scale)
        area_weight = min(1.6, max(0.7, math.sqrt(max(16.0, norm_area)) / 32.0))
        self.class_votes[vtype] = self.class_votes.get(vtype, 0.0) + conf * area_weight
        self.latest_conf = conf

    @property
    def vehicle_type(self) -> VehicleClassKey:
        best_cls: VehicleClassKey = "car"
        best_val = -1.0
        for k, val in self.class_votes.items():
            if val > best_val:
                best_val = val
                best_cls = k
        return best_cls

    @property
    def avg_confidence(self) -> float:
        total = sum(self.class_votes.values())
        if total <= 0 or self.hits <= 0:
            return round(self.latest_conf, 3)
        dom = self.class_votes[self.vehicle_type]
        purity = dom / total
        return round(min(0.99, max(0.25, 0.5 * self.latest_conf + 0.5 * purity)), 3)

    def ground_point_norm(
        self,
        frame_w: int,
        frame_h: int,
        anchor_y: float = 0.84,
        roll_deg: float = 0.0,
    ) -> tuple[float, float]:
        """다각도 경사·기울어진 카메라에서 3D 차체 높이 시차를 배제한 하단 타이어 접지점 정규화 좌표(0..1)."""
        x1, y1, x2, y2 = self.bbox
        ay = max(0.50, min(0.96, float(anchor_y)))
        cx_px = 0.5 * (x1 + x2)
        cy_px = 0.5 * (y1 + y2)
        bh = max(1.0, y2 - y1)
        d_px = (ay - 0.5) * bh
        if abs(roll_deg) >= 0.2:
            rr = math.radians(float(roll_deg))
            gx = (cx_px - math.sin(rr) * d_px) / max(1.0, float(frame_w))
            gy = (cy_px + math.cos(rr) * d_px) / max(1.0, float(frame_h))
        else:
            gx = cx_px / max(1.0, float(frame_w))
            gy = (cy_px + d_px) / max(1.0, float(frame_h))
        return (max(0.0, min(1.0, gx)), max(0.0, min(1.0, gy)))


def _association_cost_matrix(
    track_boxes: list[tuple[float, float, float, float]],
    det_boxes: list[tuple[float, float, float, float]],
    frame_scale: float = 1280.0,
    missed_frames: list[int] | None = None,
    anchor_y: float = 0.84,
    homography: object | None = None,
    frame_w: float = 1280.0,
    frame_h: float = 720.0,
    roll_deg: float = 0.0,
) -> np.ndarray:
    """전방위 다각도 경사 조망 접지점 거리 + 2D 사영 원근 깊이 적응형 반경 + IoU 하이브리드 매칭 비용 행렬."""
    n_t = len(track_boxes)
    n_d = len(det_boxes)
    if n_t == 0 or n_d == 0:
        return np.empty((n_t, n_d), dtype=np.float64)

    tb = np.array(track_boxes, dtype=np.float64)  # [T, 4]
    db = np.array(det_boxes, dtype=np.float64)    # [D, 4]

    tx1, ty1, tx2, ty2 = tb[:, 0:1], tb[:, 1:2], tb[:, 2:3], tb[:, 3:4]
    dx1, dy1, dx2, dy2 = db[:, 0], db[:, 1], db[:, 2], db[:, 3]

    ix1 = np.maximum(tx1, dx1)
    iy1 = np.maximum(ty1, dy1)
    ix2 = np.minimum(tx2, dx2)
    iy2 = np.minimum(ty2, dy2)

    iw = np.maximum(0.0, ix2 - ix1)
    ih = np.maximum(0.0, iy2 - iy1)
    inter = iw * ih

    t_area = np.maximum(1.0, (tx2 - tx1) * (ty2 - ty1))
    d_area = np.maximum(1.0, (dx2 - dx1) * (dy2 - dy1))
    union = t_area + d_area - inter + 1e-6
    iou = inter / union

    # 지붕 높이 시차 및 카메라 수평 기울기(Roll)를 보정한 하단 타이어 접지점(Ground Contact Point) 기준 거리
    ay = max(0.50, min(0.96, float(anchor_y)))
    td_px = (ay - 0.5) * np.maximum(1.0, ty2 - ty1)
    dd_px = (ay - 0.5) * np.maximum(1.0, dy2 - dy1)
    if abs(roll_deg) >= 0.2:
        rr = math.radians(float(roll_deg))
        sr, cr = math.sin(rr), math.cos(rr)
        tgx = 0.5 * (tx1 + tx2) - sr * td_px
        tgy = 0.5 * (ty1 + ty2) + cr * td_px
        dgx = 0.5 * (dx1 + dx2) - sr * dd_px
        dgy = 0.5 * (dy1 + dy2) + cr * dd_px
    else:
        tgx, tgy = 0.5 * (tx1 + tx2), 0.5 * (ty1 + ty2) + td_px
        dgx, dgy = 0.5 * (dx1 + dx2), 0.5 * (dy1 + dy2) + dd_px
    ground_dist = np.hypot(tgx - dgx, tgy - dgy)

    t_diag = np.hypot(tx2 - tx1, ty2 - ty1)
    d_diag = np.hypot(dx2 - dx1, dy2 - dy1)

    # 2D 사영 원근 깊이 스케일: 360° 전방위(종방향 ±90°·역방향 180°·Roll 포함)에서 소실점 원거리는 좁히고 근거리는 확장
    depth_mult = np.ones((n_t, n_d), dtype=np.float64)
    depth_fn = getattr(homography, "depth_scale_at", None)
    if callable(depth_fn) and getattr(homography, "enabled", False):
        inv_w = 1.0 / max(1.0, float(frame_w))
        inv_h = 1.0 / max(1.0, float(frame_h))
        t_scales = np.array(
            [
                max(0.60, min(1.60, float(depth_fn(float(tgy[i, 0]) * inv_h, float(tgx[i, 0]) * inv_w))))
                for i in range(n_t)
            ]
        )
        depth_mult = t_scales[:, None]

    base_scale = np.maximum(0.16 * max(320.0, frame_scale) * depth_mult, 2.6 * np.maximum(t_diag, d_diag))
    if missed_frames is not None and len(missed_frames) == n_t:
        gap_mult = 1.0 + 0.35 * np.minimum(
            4.0, np.maximum(0.0, np.array(missed_frames, dtype=np.float64)[:, None] - 1.0)
        )
        ref_scale = base_scale * gap_mult
    else:
        ref_scale = base_scale
    dist_ratio = ground_dist / ref_scale

    # 크기 비율 차이가 지나치게 큰 객체(예: 오토바이 <-> 대형버스) 오매칭 억제
    size_ratio = np.maximum(t_area / d_area, d_area / t_area)
    size_penalty = np.where(size_ratio > 6.8, 0.45, 0.0)

    cost = (1.0 - iou) * 0.45 + dist_ratio * 0.55 + size_penalty
    invalid = (dist_ratio > 1.15) & (iou < 0.05)
    cost[invalid] = 10.0
    return cost


class ByteTracker:
    """전방위 다각도 경사 뷰(Oblique View) 최적화 2단계 ByteTrack 추적기."""

    def __init__(
        self,
        high_thresh: float = 0.24,
        low_thresh: float = 0.12,
        max_lost_frames: int = 35,
        min_hits: int = 3,
        ground_anchor_y: float = 0.84,
        homography: object | None = None,
        camera_roll_deg: float = 0.0,
    ) -> None:
        self.high_thresh = high_thresh
        self.low_thresh = low_thresh
        self.max_lost_frames = max_lost_frames
        self.min_hits = min_hits
        self.ground_anchor_y = ground_anchor_y
        self.homography = homography
        self.camera_roll_deg = float(camera_roll_deg)

        self._tracks: dict[int, TrackedVehicle] = {}
        self._next_id: int = 1

    def configure(
        self,
        high_thresh: float,
        low_thresh: float,
        max_lost_frames: int,
        min_hits: int,
        ground_anchor_y: float | None = None,
        homography: object | None = None,
        camera_roll_deg: float | None = None,
    ) -> None:
        self.high_thresh = high_thresh
        self.low_thresh = low_thresh
        self.max_lost_frames = max_lost_frames
        self.min_hits = min_hits
        if ground_anchor_y is not None:
            self.ground_anchor_y = ground_anchor_y
        if homography is not None:
            self.homography = homography
        if camera_roll_deg is not None:
            self.camera_roll_deg = float(camera_roll_deg)

    def reset(self) -> None:
        self._tracks.clear()

    @property
    def all_known_ids(self) -> set[int]:
        return set(self._tracks.keys())

    def _depth_scale_for_box(
        self, x_center: float, y_foot: float, frame_w: int, frame_h: int
    ) -> float:
        depth_fn = getattr(self.homography, "depth_scale_at", None)
        if callable(depth_fn) and getattr(self.homography, "enabled", False):
            return float(
                depth_fn(
                    y_foot / max(1.0, float(frame_h)),
                    x_center / max(1.0, float(frame_w)),
                )
            )
        return 1.0

    def update(
        self,
        detections: list[tuple[float, float, float, float, float, VehicleClassKey]],
        timestamp: float,
        frame_w: int,
        frame_h: int,
    ) -> list[TrackedVehicle]:
        """현재 프레임 검출 결과로 트랙을 갱신하고 확정(confirmed) 활성 트랙 목록을 반환한다."""
        track_ids = list(self._tracks.keys())
        pred_boxes: list[tuple[float, float, float, float]] = []
        for tid in track_ids:
            tr = self._tracks[tid]
            tr.age += 1
            tr.time_since_update += 1
            tr.bbox = tr.kalman.predict()
            pred_boxes.append(tr.bbox)

        high_dets = [d for d in detections if d[4] >= self.high_thresh]
        low_dets = [d for d in detections if self.low_thresh <= d[4] < self.high_thresh]

        matched_t_idx: set[int] = set()
        matched_high_idx: set[int] = set()

        frame_scale = float(max(frame_w, frame_h))
        if track_ids and high_dets:
            missed1 = [self._tracks[tid].time_since_update for tid in track_ids]
            cost1 = _association_cost_matrix(
                pred_boxes,
                [d[:4] for d in high_dets],
                frame_scale=frame_scale,
                missed_frames=missed1,
                anchor_y=self.ground_anchor_y,
                homography=self.homography,
                frame_w=float(frame_w),
                frame_h=float(frame_h),
                roll_deg=self.camera_roll_deg,
            )
            r_ind, c_ind = linear_sum_assignment(cost1)
            for r, c in zip(r_ind, c_ind):
                if cost1[r, c] <= 0.96:
                    matched_t_idx.add(int(r))
                    matched_high_idx.add(int(c))
                    self._apply_match(self._tracks[track_ids[r]], high_dets[c], timestamp, frame_w, frame_h)

        unmatched_t_indices = [i for i in range(len(track_ids)) if i not in matched_t_idx]
        if unmatched_t_indices and low_dets:
            rem_boxes = [pred_boxes[i] for i in unmatched_t_indices]
            missed2 = [self._tracks[track_ids[i]].time_since_update for i in unmatched_t_indices]
            cost2 = _association_cost_matrix(
                rem_boxes,
                [d[:4] for d in low_dets],
                frame_scale=frame_scale,
                missed_frames=missed2,
                anchor_y=self.ground_anchor_y,
                homography=self.homography,
                frame_w=float(frame_w),
                frame_h=float(frame_h),
                roll_deg=self.camera_roll_deg,
            )
            r_ind2, c_ind2 = linear_sum_assignment(cost2)
            for r2, c2 in zip(r_ind2, c_ind2):
                if cost2[r2, c2] <= 0.92:
                    orig_t_idx = unmatched_t_indices[int(r2)]
                    matched_t_idx.add(orig_t_idx)
                    self._apply_match(
                        self._tracks[track_ids[orig_t_idx]],
                        low_dets[int(c2)],
                        timestamp,
                        frame_w,
                        frame_h,
                    )

        for d_idx, det in enumerate(high_dets):
            if d_idx in matched_high_idx:
                continue
            x1, y1, x2, y2, conf, vtype = det
            tid = self._next_id
            self._next_id += 1
            if self._next_id > 1_000_000_000:
                self._next_id = 1

            kf = SimpleBoxKalman(x1, y1, x2, y2)
            tr = TrackedVehicle(
                track_id=tid,
                bbox=(x1, y1, x2, y2),
                kalman=kf,
                first_seen_ts=timestamp,
                last_seen_ts=timestamp,
                latest_conf=conf,
            )
            area = max(16.0, (x2 - x1) * (y2 - y1))
            gx, gy = tr.ground_point_norm(frame_w, frame_h, self.ground_anchor_y, self.camera_roll_deg)
            tr.add_vote(
                vtype,
                conf,
                area,
                depth_scale=self._depth_scale_for_box(gx * frame_w, gy * frame_h, frame_w, frame_h),
            )
            tr.trail.append((timestamp, gx, gy))
            self._tracks[tid] = tr

        expired = [
            tid
            for tid, tr in self._tracks.items()
            if tr.time_since_update > self.max_lost_frames
            or (tr.hits < self.min_hits and tr.time_since_update > 4)
        ]
        for tid in expired:
            del self._tracks[tid]

        confirmed: list[TrackedVehicle] = [
            tr
            for tr in self._tracks.values()
            if (tr.hits >= self.min_hits or tr.age <= 2 and self.min_hits <= 1)
            and tr.time_since_update <= 6
        ]
        return confirmed

    def _apply_match(
        self,
        tr: TrackedVehicle,
        det: tuple[float, float, float, float, float, VehicleClassKey],
        timestamp: float,
        frame_w: int,
        frame_h: int,
    ) -> None:
        x1, y1, x2, y2, conf, vtype = det
        tr.bbox = tr.kalman.update(x1, y1, x2, y2)
        tr.hits += 1
        tr.time_since_update = 0
        tr.last_seen_ts = timestamp
        area = max(16.0, (x2 - x1) * (y2 - y1))
        gx, gy = tr.ground_point_norm(frame_w, frame_h, self.ground_anchor_y, self.camera_roll_deg)
        tr.add_vote(
            vtype,
            conf,
            area,
            depth_scale=self._depth_scale_for_box(gx * frame_w, gy * frame_h, frame_w, frame_h),
        )
        tr.trail.append((timestamp, gx, gy))
