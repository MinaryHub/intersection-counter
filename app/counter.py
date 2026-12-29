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
    """게이트 교차 추적 및 O-D 방향별·차종별 통과 이벤트 판정기."""

    def __init__(self, config: SystemConfig) -> None:
        self._config = config
        self._states: dict[int, _TrackCrossingState] = {}
        self._counted_lru: OrderedDict[int, bool] = OrderedDict()
        self._max_counted_cache = 4096

        # 사전 계산된 교차로 중심점 및(진입ID, 진출ID)->회전유형 매핑
        self.centroid: tuple[float, float] = (0.5, 0.5)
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
        if not gates:
            self.centroid = (0.5, 0.5)
            self.route_movements = {}
            return

        mids: dict[str, tuple[float, float]] = {
            g.id: (0.5 * (g.p1[0] + g.p2[0]), 0.5 * (g.p1[1] + g.p2[1]))
            for g in gates
        }
        cx = sum(m[0] for m in mids.values()) / len(mids)
        cy = sum(m[1] for m in mids.values()) / len(mids)
        self.centroid = (cx, cy)

        # 화면 좌표계(+x 우측, +y 하단)에서 atan2(y-cy, x-cx) [0, 2pi) 오름차순 = 시계방향 정렬
        ordered = sorted(
            gates,
            key=lambda g: (math.atan2(mids[g.id][1] - cy, mids[g.id][0] - cx) + 2.0 * math.pi)
            % (2.0 * math.pi),
        )
        n = len(ordered)
        idx_of = {g.id: i for i, g in enumerate(ordered)}

        # 삼거리(3지)일 때 주 직진 도로 쌍(중심 기준 가장 일직선에 가까운 두 게이트) 탐색
        straight_pair_3way: set[tuple[str, str]] = set()
        if n == 3:
            best_angle = -1.0
            best_pair: tuple[str, str] | None = None
            for i in range(3):
                for j in range(i + 1, 3):
                    gi, gj = ordered[i].id, ordered[j].id
                    vi = (mids[gi][0] - cx, mids[gi][1] - cy)
                    vj = (mids[gj][0] - cx, mids[gj][1] - cy)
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
                    # 사거리 위상 불변 판별 (한국 우측통행 기준: 원근 경사각에 100% 무관!)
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
                else:
                    # 2지 또는 5지 이상 커스텀 교차로: 진입·진출 벡터 각도 및 외적 부호 판별
                    mi = mids[g_in.id]
                    mo = mids[g_out.id]
                    uin = (cx - mi[0], cy - mi[1])
                    uout = (mo[0] - cx, mo[1] - cy)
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
        """현재 프레임 트랙 궤적을 검사하여 새로 발생한 교차로 통과 이벤트 목록을 반환한다."""
        gates = [g for g in self._config.gates if g.enabled]
        if not gates:
            return []

        gate_by_id: dict[str, GateConfig] = {g.id: g for g in gates}
        cx, cy = self.centroid
        events: list[PassageEvent] = []

        for tr in confirmed_tracks:
            tid = tr.track_id
            if tid in self._counted_lru:
                continue

            curr_pt = tr.ground_point_norm(frame_w, frame_h)
            st = self._states.get(tid)
            if st is None:
                # 트랙 최초 확정 시: trail의 첫 위치를 시작점으로 복원하여 초기 진입 교차 누락 방지!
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
            move_dx = curr_pt[0] - prev_pt[0]
            move_dy = curr_pt[1] - prev_pt[1]
            if math.hypot(move_dx, move_dy) < 1e-4:
                continue

            # 1차 패스: 진입(Entry) 게이트 교차를 먼저 반영하여 게이트 배열 순서 의존성 제거
            crossed_gates: list[tuple[GateConfig, float]] = []
            for g in gates:
                gp1 = (g.p1[0], g.p1[1])
                gp2 = (g.p2[0], g.p2[1])
                if not _segments_intersect(prev_pt, curr_pt, gp1, gp2):
                    continue
                g_mid = (0.5 * (gp1[0] + gp2[0]), 0.5 * (gp1[1] + gp2[1]))
                dot_inward = move_dx * (cx - g_mid[0]) + move_dy * (cy - g_mid[1])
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
                        # 원거리 가림 보정: 교차로 내부에서 생성되어 일정 거리 이상 주행 후 진출한 차량
                        traveled = math.hypot(
                            curr_pt[0] - st.first_pt[0], curr_pt[1] - st.first_pt[1]
                        )
                        if traveled >= 0.06 and len(gates) >= 2:
                            entry_id = self._infer_nearest_entry_gate(
                                st.first_pt, curr_pt, g.id, gates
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

        # 소멸된 트랙 상태 즉시 가비지 컬렉션 (무한 메모리 누적 차단)
        stale_ids = [tid for tid in self._states if tid not in all_known_track_ids]
        for tid in stale_ids:
            del self._states[tid]

        return events

    def _infer_nearest_entry_gate(
        self,
        first_pt: tuple[float, float],
        exit_pt: tuple[float, float],
        exit_gate_id: str,
        gates: list[GateConfig],
    ) -> str | None:
        """트랙 최초 관측 위치와 전체 주행 방향에 가장 부합하는 진입 게이트를 추정한다."""
        best_id: str | None = None
        best_score = float("inf")
        vx = exit_pt[0] - first_pt[0]
        vy = exit_pt[1] - first_pt[1]
        vnorm = max(1e-6, math.hypot(vx, vy))

        for g in gates:
            if g.id == exit_gate_id:
                continue
            gp1 = (g.p1[0], g.p1[1])
            gp2 = (g.p2[0], g.p2[1])
            dist = _point_to_segment_dist(first_pt, gp1, gp2)

            # 게이트 중점 -> 중심 방향과 차량 주행 방향의 일치도 보너스
            g_mid = (0.5 * (gp1[0] + gp2[0]), 0.5 * (gp1[1] + gp2[1]))
            ix = self.centroid[0] - g_mid[0]
            iy = self.centroid[1] - g_mid[1]
            inorm = max(1e-6, math.hypot(ix, iy))
            cos_sim = (vx * ix + vy * iy) / (vnorm * inorm)

            score = dist - 0.08 * cos_sim
            if dist <= 0.36 and score < best_score:
                best_score = score
                best_id = g.id
        return best_id

    def _mark_counted(self, track_id: int) -> None:
        self._counted_lru[track_id] = True
        while len(self._counted_lru) > self._max_counted_cache:
            self._counted_lru.popitem(last=False)
