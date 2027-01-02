"""삼거리(3지)·사거리(4지)·다지 교차로 방향별(O-D) 및 회전유형 카운팅 엔진.

핵심 설계:
1. 각 도로 가지(Arm)에 배치된 게이트 선분과 교차로 중심(Centroid)의 기하 관계로부터
   단일 게이트 선분만으로도 진입(Entry)과 진출(Exit) 방향을 자동 구분한다.
2. 원근 왜곡(멀리서 비스듬히 촬영)에 강인한 위상(Topological) 시계방향 정렬 알고리즘으로
   사거리(4지)와 삼거리(3지)의 직진·좌회전·우회전·유턴을 정확히 자동 분류한다.
3. 원거리 가림(Occlusion)으로 진입 게이트 선분 교차를 놓친 차량도 교차로 내부 주행 후
   진출 게이트를 명확히 통과하면 초기 출현 위치·방향 벡터로 진입 게이트를 보정(옵션)한다.
4. LRU 상한 캐시로 며칠간 수백만 대를 카운팅해도 메모리 사용량이 일정하게 유지된다.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
import math

from .models import GateConfig, MovementKey, PassageEvent, SystemConfig
from .perspective import ObliqueHomography, derive_quad_from_gates_and_angles
from .tracker import TrackedVehicle


def _segments_intersect(
    a1: tuple[float, float],
    a2: tuple[float, float],
    b1: tuple[float, float],
    b2: tuple[float, float],
) -> bool:
    """2D 선분 a1-a2와 선분 b1-b2의 교차 여부를 판별한다."""

    def ccw(p1: tuple[float, float], p2: tuple[float, float], p3: tuple[float, float]) -> float:
        return (p2[0] - p1[0]) * (p3[1] - p1[1]) - (p2[1] - p1[1]) * (p3[0] - p1[0])

    # 바운딩 박스 빠른 기각(Broad-phase rejection)
    if (
        max(a1[0], a2[0]) < min(b1[0], b2[0]) - 1e-7
        or min(a1[0], a2[0]) > max(b1[0], b2[0]) + 1e-7
        or max(a1[1], a2[1]) < min(b1[1], b2[1]) - 1e-7
        or min(a1[1], a2[1]) > max(b1[1], b2[1]) + 1e-7
    ):
        return False

    d1 = ccw(a1, a2, b1)
    d2 = ccw(a1, a2, b2)
    d3 = ccw(b1, b2, a1)
    d4 = ccw(b1, b2, a2)

    if ((d1 > 0 and d2 < 0) or (d1 < 0 and d2 > 0)) and (
        (d3 > 0 and d4 < 0) or (d3 < 0 and d4 > 0)
    ):
        return True

    # 끝점 접촉 예외 처리
    eps = 1e-9
    if abs(d1) <= eps and min(a1[0], a2[0]) <= b1[0] <= max(a1[0], a2[0]) and min(a1[1], a2[1]) <= b1[1] <= max(a1[1], a2[1]):
        return True
    if abs(d2) <= eps and min(a1[0], a2[0]) <= b2[0] <= max(a1[0], a2[0]) and min(a1[1], a2[1]) <= b2[1] <= max(a1[1], a2[1]):
        return True
    if abs(d3) <= eps and min(b1[0], b2[0]) <= a1[0] <= max(b1[0], b2[0]) and min(b1[1], b2[1]) <= a1[1] <= max(b1[1], b2[1]):
        return True
    if abs(d4) <= eps and min(b1[0], b2[0]) <= a2[0] <= max(b1[0], b2[0]) and min(b1[1], b2[1]) <= a2[1] <= max(b1[1], b2[1]):
        return True
    return False


def _point_to_segment_dist(
    pt: tuple[float, float], s1: tuple[float, float], s2: tuple[float, float]
) -> float:
    dx, dy = s2[0] - s1[0], s2[1] - s1[1]
    l2 = dx * dx + dy * dy
    if l2 <= 1e-9:
        return math.hypot(pt[0] - s1[0], pt[1] - s1[1])
    t = max(0.0, min(1.0, ((pt[0] - s1[0]) * dx + (pt[1] - s1[1]) * dy) / l2))
    proj_x = s1[0] + t * dx
    proj_y = s1[1] + t * dy
    return math.hypot(pt[0] - proj_x, pt[1] - proj_y)


@dataclass
class _TrackCrossingState:
    first_pt: tuple[float, float]
    first_ts: float
    last_pt: tuple[float, float]
    entry_gate_id: str | None = None
    entry_ts: float | None = None
    counted: bool = False


class IntersectionCounter:
    """비스듬히 내려다보는 경사 조망(Oblique View) 호모그래피 지면 보정 기반 O-D 카운팅 엔진."""

    def __init__(self, config: SystemConfig) -> None:
        self._config = config
        self._states: dict[int, _TrackCrossingState] = {}
        self._counted_lru: OrderedDict[int, bool] = OrderedDict()
        self._max_counted_cache = 4096

        # 사전 계산된 교차로 중심점(화면/지면) 및 (진입ID, 진출ID)->회전유형 매핑
        self.centroid: tuple[float, float] = (0.5, 0.5)
        self.ground_centroid: tuple[float, float] = (0.0, 0.0)
        self.homography: ObliqueHomography = ObliqueHomography()
        self.effective_quad: list[list[float]] = []
        self.ground_grid_lines: list[list[list[float]]] = []
        self.route_movements: dict[str, MovementKey] = {}
        self._rebuild_geometry()

    def update_config(self, config: SystemConfig) -> None:
        self._config = config
        self._rebuild_geometry()

    def reset_states(self) -> None:
        self._states.clear()
        self._counted_lru.clear()

    @property
    def active_inside_count(self) -> int:
        """현재 진입 게이트를 통과해 교차로 내부에 머물고 있는 차량 수."""
        return sum(
            1
            for st in self._states.values()
            if st.entry_gate_id is not None and not st.counted
        )

    def _rebuild_geometry(self) -> None:
        gates = [g for g in self._config.gates if g.enabled]
        p_cfg = self._config.perspective
        c_cfg = self._config.camera
        eff_zoom = c_cfg.zoom_factor if c_cfg.source_type == "simulator" else 1.0
        quad = (
            derive_quad_from_gates_and_angles(
                gates,
                pitch_deg=p_cfg.camera_pitch_deg,
                yaw_deg=p_cfg.camera_yaw_deg,
                roll_deg=p_cfg.camera_roll_deg,
                zoom_factor=eff_zoom,
                zoom_center_x=c_cfg.zoom_center_x,
                zoom_center_y=c_cfg.zoom_center_y,
            )
            if p_cfg.auto_quad_from_gates
            else p_cfg.quad
        )
        self.homography = ObliqueHomography(
            quad=quad,
            enabled=p_cfg.enabled,
            pitch_deg=p_cfg.camera_pitch_deg,
            yaw_deg=p_cfg.camera_yaw_deg,
            roll_deg=p_cfg.camera_roll_deg,
        )
        self.effective_quad = self.homography.quad
        self.ground_grid_lines = (
            self.homography.ground_grid_lines(4) if p_cfg.show_ground_grid else []
        )

        if not gates:
            self.centroid = (0.5, 0.5)
            self.ground_centroid = (0.0, 0.0)
            self.route_movements = {}
            return

        img_mids: dict[str, tuple[float, float]] = {
            g.id: (0.5 * (g.p1[0] + g.p2[0]), 0.5 * (g.p1[1] + g.p2[1]))
            for g in gates
        }
        cx = sum(m[0] for m in img_mids.values()) / len(img_mids)
        cy = sum(m[1] for m in img_mids.values()) / len(img_mids)
        self.centroid = (cx, cy)

        # 비스듬한 원근 왜곡을 제거한 호모그래피 지면 평면 좌표로 게이트 중점·교차로 중심 변환
        ground_mids: dict[str, tuple[float, float]] = {
            gid: self.homography.img_to_ground(pt[0], pt[1])
            for gid, pt in img_mids.items()
        }
        gcx = sum(m[0] for m in ground_mids.values()) / len(ground_mids)
        gcy = sum(m[1] for m in ground_mids.values()) / len(ground_mids)
        self.ground_centroid = (gcx, gcy)

        # 보정된 지면 좌표계(+gx 동측, +gy 남측)에서 atan2 오름차순 = 시계방향 위상 정렬
        ordered = sorted(
            gates,
            key=lambda g: (
                math.atan2(ground_mids[g.id][1] - gcy, ground_mids[g.id][0] - gcx)
                + 2.0 * math.pi
            )
            % (2.0 * math.pi),
        )
        n = len(ordered)
        idx_of = {g.id: i for i, g in enumerate(ordered)}

        # 삼거리(3지)일 때 주 직진 도로 쌍 탐색: 호모그래피 지면 보정 덕분에 급경사 대각선 뷰에서도 실제 직선 도로(~180°)를 정확히 복원!
        straight_pair_3way: set[tuple[str, str]] = set()
        if n == 3:
            best_angle = -1.0
            best_pair: tuple[str, str] | None = None
            for i in range(3):
                for j in range(i + 1, 3):
                    gi, gj = ordered[i].id, ordered[j].id
                    vi = (ground_mids[gi][0] - gcx, ground_mids[gi][1] - gcy)
                    vj = (ground_mids[gj][0] - gcx, ground_mids[gj][1] - gcy)
                    ni = math.hypot(vi[0], vi[1])
                    nj = math.hypot(vj[0], vj[1])
                    if ni > 1e-6 and nj > 1e-6:
                        cos_a = max(-1.0, min(1.0, (vi[0] * vj[0] + vi[1] * vj[1]) / (ni * nj)))
                        ang_deg = math.degrees(math.acos(cos_a))
                        if ang_deg > best_angle:
                            best_angle = ang_deg
                            best_pair = (gi, gj)
            if best_pair and best_angle >= self._config.inference.collinear_angle_deg:
                straight_pair_3way.add((best_pair[0], best_pair[1]))
                straight_pair_3way.add((best_pair[1], best_pair[0]))

        movements: dict[str, MovementKey] = {}
        for g_in in ordered:
            for g_out in ordered:
                key = f"{g_in.id}->{g_out.id}"
                if key in self._config.movement_overrides:
                    movements[key] = self._config.movement_overrides[key]
                    continue

                if g_in.id == g_out.id:
                    movements[key] = "uturn"
                    continue

                if n == 4:
                    delta = (idx_of[g_out.id] - idx_of[g_in.id]) % 4
                    if delta == 1:
                        movements[key] = "left"
                    elif delta == 2:
                        movements[key] = "straight"
                    else:
                        movements[key] = "right"
                elif n == 3:
                    if (g_in.id, g_out.id) in straight_pair_3way:
                        movements[key] = "straight"
                    else:
                        delta = (idx_of[g_out.id] - idx_of[g_in.id]) % 3
                        movements[key] = "left" if delta == 1 else "right"
                elif n == 2:
                    # 양방향 교행 일직선 도로: 반대편 게이트 통과는 완만한 곡선 구간 포함 항상 직진으로 판정
                    movements[key] = "straight"
                else:
                    mi = ground_mids[g_in.id]
                    mo = ground_mids[g_out.id]
                    uin = (gcx - mi[0], gcy - mi[1])
                    uout = (mo[0] - gcx, mo[1] - gcy)
                    lin = max(1e-6, math.hypot(uin[0], uin[1]))
                    lout = max(1e-6, math.hypot(uout[0], uout[1]))
                    uin = (uin[0] / lin, uin[1] / lin)
                    uout = (uout[0] / lout, uout[1] / lout)
                    dot_v = max(-1.0, min(1.0, uin[0] * uout[0] + uin[1] * uout[1]))
                    ang = math.degrees(math.acos(dot_v))
                    if ang <= 38.0:
                        movements[key] = "straight"
                    else:
                        cross_v = uin[0] * uout[1] - uin[1] * uout[0]
                        movements[key] = "left" if cross_v < 0 else "right"

        self.route_movements = movements

    def classify_movement(self, entry_id: str, exit_id: str) -> MovementKey:
        return self.route_movements.get(f"{entry_id}->{exit_id}", "straight")

    def process_tracks(
        self,
        confirmed_tracks: list[TrackedVehicle],
        all_known_track_ids: set[int],
        frame_w: int,
        frame_h: int,
        timestamp: float,
    ) -> list[PassageEvent]:
        """차량 하단 타이어 접지점 궤적과 호모그래피 지면 게이트 법선 벡터로 교차로 통과 이벤트를 판정한다."""
        gates = [g for g in self._config.gates if g.enabled]
        if not gates:
            return []

        gate_by_id: dict[str, GateConfig] = {g.id: g for g in gates}
        gcx, gcy = self.ground_centroid
        anchor_y = self._config.perspective.ground_anchor_y
        roll_deg = self._config.perspective.camera_roll_deg
        events: list[PassageEvent] = []

        # 각 게이트 선분의 지면 평면 기준 내향 단위 법선 벡터 사전 계산 (비대칭·곡선·사선 게이트 정확 판정)
        gate_inward_normals: dict[str, tuple[float, float]] = {}
        for g in gates:
            gp1_g = self.homography.img_to_ground(g.p1[0], g.p1[1])
            gp2_g = self.homography.img_to_ground(g.p2[0], g.p2[1])
            gm_g = (0.5 * (gp1_g[0] + gp2_g[0]), 0.5 * (gp1_g[1] + gp2_g[1]))
            to_c = (gcx - gm_g[0], gcy - gm_g[1])
            sx, sy = gp2_g[0] - gp1_g[0], gp2_g[1] - gp1_g[1]
            slen = math.hypot(sx, sy)
            if slen > 1e-6:
                nx_g, ny_g = -sy / slen, sx / slen
                if nx_g * to_c[0] + ny_g * to_c[1] < 0.0:
                    nx_g, ny_g = -nx_g, -ny_g
                gate_inward_normals[g.id] = (nx_g, ny_g)
            else:
                clen = max(1e-6, math.hypot(to_c[0], to_c[1]))
                gate_inward_normals[g.id] = (to_c[0] / clen, to_c[1] / clen)

        for tr in confirmed_tracks:
            tid = tr.track_id
            if tid in self._counted_lru:
                continue

            curr_pt = tr.ground_point_norm(frame_w, frame_h, anchor_y, roll_deg)
            st = self._states.get(tid)
            if st is None:
                if tr.trail:
                    first_ts, fx, fy = tr.trail[0]
                    first_pt = (fx, fy)
                else:
                    first_ts = tr.first_seen_ts
                    first_pt = curr_pt
                st = _TrackCrossingState(
                    first_pt=first_pt,
                    first_ts=first_ts,
                    last_pt=first_pt,
                )
                self._states[tid] = st

            if st.counted:
                continue

            prev_pt = st.last_pt
            if math.hypot(curr_pt[0] - prev_pt[0], curr_pt[1] - prev_pt[1]) < 1e-4:
                continue

            prev_gpt = self.homography.img_to_ground(prev_pt[0], prev_pt[1])
            curr_gpt = self.homography.img_to_ground(curr_pt[0], curr_pt[1])
            g_move_dx = curr_gpt[0] - prev_gpt[0]
            g_move_dy = curr_gpt[1] - prev_gpt[1]

            # 1차 패스: 사영 불변인 선분 교차 검사 후, 보정된 지면 평면의 게이트 내향 법선으로 진입(Inward) 판정
            crossed_gates: list[tuple[GateConfig, float]] = []
            for g in gates:
                gp1 = (g.p1[0], g.p1[1])
                gp2 = (g.p2[0], g.p2[1])
                if not _segments_intersect(prev_pt, curr_pt, gp1, gp2):
                    continue
                n_in = gate_inward_normals[g.id]
                dot_inward = g_move_dx * n_in[0] + g_move_dy * n_in[1]
                crossed_gates.append((g, dot_inward))
                if dot_inward > 0 and st.entry_gate_id is None:
                    st.entry_gate_id = g.id
                    st.entry_ts = timestamp

            # 2차 패스: 진출(Exit) 게이트 교차 판정 및 O-D 이벤트 발행
            for g, dot_inward in crossed_gates:
                if dot_inward < 0:
                    entry_id = st.entry_gate_id
                    inferred = False

                    if entry_id is None and self._config.inference.allow_entry_inference:
                        first_gpt = self.homography.img_to_ground(st.first_pt[0], st.first_pt[1])
                        traveled_ground = math.hypot(
                            curr_gpt[0] - first_gpt[0], curr_gpt[1] - first_gpt[1]
                        )
                        if traveled_ground >= 0.22 and len(gates) >= 2:
                            entry_id = self._infer_nearest_entry_gate(
                                first_gpt, curr_gpt, g.id, gates
                            )
                            inferred = entry_id is not None

                    if entry_id is not None and entry_id in gate_by_id:
                        entry_gate = gate_by_id[entry_id]
                        mv = self.classify_movement(entry_id, g.id)
                        t0 = st.entry_ts if st.entry_ts is not None else st.first_ts
                        dwell = round(max(0.1, timestamp - t0), 2)
                        iso_str = datetime.fromtimestamp(timestamp, tz=timezone.utc).astimezone().isoformat(
                            timespec="seconds"
                        )

                        ev = PassageEvent(
                            timestamp=timestamp,
                            iso_time=iso_str,
                            session_name=self._config.session_name,
                            track_id=tid,
                            vehicle_type=tr.vehicle_type,
                            entry_gate_id=entry_gate.id,
                            entry_gate_name=entry_gate.name,
                            exit_gate_id=g.id,
                            exit_gate_name=g.name,
                            movement_type=mv,
                            confidence=tr.avg_confidence,
                            dwell_time_sec=dwell,
                            inferred_entry=inferred,
                        )
                        events.append(ev)
                        st.counted = True
                        self._mark_counted(tid)
                        break

            st.last_pt = curr_pt

        stale_ids = [tid for tid in self._states if tid not in all_known_track_ids]
        for tid in stale_ids:
            del self._states[tid]

        return events

    def _infer_nearest_entry_gate(
        self,
        first_gpt: tuple[float, float],
        exit_gpt: tuple[float, float],
        exit_gate_id: str,
        gates: list[GateConfig],
    ) -> str | None:
        """호모그래피 지면 평면 위에서 최초 관측 위치와 주행 벡터에 가장 부합하는 진입 게이트를 추정한다."""
        best_id: str | None = None
        best_score = float("inf")
        vx = exit_gpt[0] - first_gpt[0]
        vy = exit_gpt[1] - first_gpt[1]
        vnorm = max(1e-6, math.hypot(vx, vy))
        gcx, gcy = self.ground_centroid

        for g in gates:
            if g.id == exit_gate_id:
                continue
            gp1 = self.homography.img_to_ground(g.p1[0], g.p1[1])
            gp2 = self.homography.img_to_ground(g.p2[0], g.p2[1])
            dist = _point_to_segment_dist(first_gpt, gp1, gp2)

            g_mid = (0.5 * (gp1[0] + gp2[0]), 0.5 * (gp1[1] + gp2[1]))
            ix = gcx - g_mid[0]
            iy = gcy - g_mid[1]
            inorm = max(1e-6, math.hypot(ix, iy))
            cos_sim = (vx * ix + vy * iy) / (vnorm * inorm)

            score = dist - 0.25 * cos_sim
            if dist <= 1.45 and score < best_score:
                best_score = score
                best_id = g.id
        return best_id

    def _mark_counted(self, track_id: int) -> None:
        self._counted_lru[track_id] = True
        while len(self._counted_lru) > self._max_counted_cache:
            self._counted_lru.popitem(last=False)
