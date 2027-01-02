"""삼거리·사거리 방향 카운팅, 원근 불변 회전 판정, 차종 다수결 투표, 메모리 상한 및 DB 복구 단위 테스트."""

from __future__ import annotations

from pathlib import Path
import openpyxl

from app.counter import IntersectionCounter
from app.database import TrafficDatabase
from app.detector import VehicleONNXDetector, compute_effective_roi
from app.models import GateConfig, ROIConfig, SystemConfig, default_gates_for_mode
from app.tracker import ByteTracker
import numpy as np


def test_4way_all_16_movements_and_perspective_invariance() -> None:
    """사거리(4지) 전 방향 16개(직진4·좌회전4·우회전4·유턴4) 회전 분류 및 경사 원근 왜곡 불변성 검증."""
    cfg = SystemConfig(intersection_mode="4way", gates=default_gates_for_mode("4way"))
    counter = IntersectionCounter(cfg)

    expected = {
        # 북측 진입 (남향 주행): 동=좌회전, 남=직진, 서=우회전, 북=유턴
        "N->S": "straight",
        "N->E": "left",
        "N->W": "right",
        "N->N": "uturn",
        # 동측 진입 (서향 주행): 남=좌회전, 서=직진, 북=우회전, 동=유턴
        "E->W": "straight",
        "E->S": "left",
        "E->N": "right",
        "E->E": "uturn",
        # 남측 진입 (북향 주행): 서=좌회전, 북=직진, 동=우회전, 남=유턴
        "S->N": "straight",
        "S->W": "left",
        "S->E": "right",
        "S->S": "uturn",
        # 서측 진입 (동향 주행): 북=좌회전, 동=직진, 남=우회전, 서=유턴
        "W->E": "straight",
        "W->N": "left",
        "W->S": "right",
        "W->W": "uturn",
    }
    for route_key, exp_mv in expected.items():
        e_in, e_out = route_key.split("->")
        assert counter.classify_movement(e_in, e_out) == exp_mv, f"{route_key} mismatch"

    # 멀리서 낮은 각도로 비스듬히 촬영해 사다리꼴/마름모로 심하게 찌그러진 사거리 게이트 배치 테스트
    skewed_gates = [
        GateConfig(id="N", name="북", p1=[0.42, 0.36], p2=[0.54, 0.35]),
        GateConfig(id="E", name="동", p1=[0.84, 0.44], p2=[0.88, 0.53]),
        GateConfig(id="S", name="남", p1=[0.44, 0.68], p2=[0.62, 0.70]),
        GateConfig(id="W", name="서", p1=[0.12, 0.46], p2=[0.18, 0.55]),
    ]
    skewed_counter = IntersectionCounter(SystemConfig(intersection_mode="4way", gates=skewed_gates))
    for route_key, exp_mv in expected.items():
        e_in, e_out = route_key.split("->")
        assert skewed_counter.classify_movement(e_in, e_out) == exp_mv, f"Skewed {route_key} mismatch"


def test_3way_t_junction_movements() -> None:
    """삼거리(3지 T자형: 서·동 주도로 + 남측 지선) 전 방향 회전 분류 검증."""
    cfg = SystemConfig(intersection_mode="3way", gates=default_gates_for_mode("3way"))
    counter = IntersectionCounter(cfg)

    assert counter.classify_movement("W", "E") == "straight"
    assert counter.classify_movement("E", "W") == "straight"
    assert counter.classify_movement("W", "S") == "right"
    assert counter.classify_movement("E", "S") == "left"
    assert counter.classify_movement("S", "W") == "left"
    assert counter.classify_movement("S", "E") == "right"
    assert counter.classify_movement("S", "S") == "uturn"


def test_tracker_class_voting_occlusion_and_gate_counting() -> None:
    """원거리 차종 흔들림 시 다수결 투표 정정, 순간 가림 복구, 진입->진출 정확 1회 카운팅 검증."""
    cfg = SystemConfig(intersection_mode="4way", gates=default_gates_for_mode("4way"))
    tracker = ByteTracker(high_thresh=0.24, low_thresh=0.12, max_lost_frames=20, min_hits=2)
    counter = IntersectionCounter(cfg)

    fw, fh = 1000, 1000
    # 북측(y=0.12)에서 진입 -> 북측 게이트(y=0.22) 통과 -> 동측 게이트(x=0.76) 좌회전 진출
    waypoints = [
        (480, 120, "bus", 0.85),
        (480, 190, "bus", 0.82),
        (485, 260, "truck", 0.35),  # 단일 프레임 오분류 노이즈
        (510, 360, None, 0.0),      # 순간 가림(미검출 프레임) -> 칼만 필터 예측 유지!
        (580, 460, "bus", 0.16),    # 저신뢰도(0.16) 검출 -> ByteTrack 2차 매칭으로 트랙 복구!
        (690, 500, "bus", 0.88),
        (810, 510, "bus", 0.90),    # 동측 게이트(x=760) 돌파 -> 북->동(좌회전) 버스 카운트 발생!
        (880, 515, "bus", 0.89),    # 이미 카운트된 후 추가 이동 시 중복 카운트 발생 안 함 검증
    ]

    recorded = []
    ts = 1_700_000_000.0
    for cx, cy, vcls, conf in waypoints:
        ts += 0.1
        dets = []
        if vcls is not None:
            dets.append((cx - 20.0, cy - 15.0, cx + 20.0, cy + 15.0, conf, vcls))
        confirmed = tracker.update(dets, timestamp=ts, frame_w=fw, frame_h=fh)
        evs = counter.process_tracks(
            confirmed_tracks=confirmed,
            all_known_track_ids=tracker.all_known_ids,
            frame_w=fw,
            frame_h=fh,
            timestamp=ts,
        )
        recorded.extend(evs)

    assert len(recorded) == 1
    ev = recorded[0]
    assert ev.entry_gate_id == "N"
    assert ev.exit_gate_id == "E"
    assert ev.movement_type == "left"
    assert ev.vehicle_type == "bus"  # truck 노이즈에도 불구하고 bus로 정확히 확정!


def test_long_running_bounded_memory_and_bangdb_crash_recovery(tmp_path: Path) -> None:
    """수천 대 연속 통과 시 메모리 캐시 상한 유지 및 BangDB 시계열 재기동 복원·엑셀/CSV 내보내기 검증."""
    db_file = tmp_path / "test_traffic.bangdb"
    db1 = TrafficDatabase(db_file)
    cfg = SystemConfig(
        session_name="72시간_안정성_테스트",
        intersection_mode="4way",
        gates=default_gates_for_mode("4way"),
    )
    db1.save_system_config(cfg)
    counter = IntersectionCounter(cfg)

    # BangDB 시계열 스토리지 엔진(USING TIME RANGE) 쿼리 플랜 검증
    plan_rows = db1.client.query(
        "EXPLAIN SELECT * FROM passages WHERE ts_ms >= ? ORDER BY ts_ms ASC", [0]
    )
    assert any("TIME RANGE" in str(r.get("plan", "")) for r in plan_rows)

    # 4,500개 트랙 카운트 마킹 시 LRU 크기가 4,096을 절대 초과하지 않는지 검증
    for fake_tid in range(1, 4501):
        counter._mark_counted(fake_tid)
    assert len(counter._counted_lru) == 4096

    # 실제 게이트 교차 시뮬레이션으로 통과 이벤트 생성 후 BangDB 기록
    tracker = ByteTracker(min_hits=1)
    total_generated = 0
    import time as _time
    base_ts = _time.time() - 60.0
    for i in range(12):
        tracker.reset()
        vtype = ["car", "bus", "truck", "motorcycle"][i % 4]
        # 서측(x=150, y=520) -> 동측(x=850, y=520) 직진 통과
        for step_x in (150, 280, 500, 720, 840):
            base_ts += 0.1
            confirmed = tracker.update(
                [(step_x - 15.0, 505.0, step_x + 15.0, 525.0, 0.85, vtype)],
                timestamp=base_ts,
                frame_w=1000,
                frame_h=1000,
            )
            evs = counter.process_tracks(
                confirmed, tracker.all_known_ids, 1000, 1000, base_ts
            )
            if evs:
                db1.record_passages(evs)
                total_generated += len(evs)

    assert total_generated == 12
    db1.close()

    # 프로세스 재시작 시뮬레이션: 새 BangDB 인스턴스 오픈 후 기존 세션 복원 검증
    db2 = TrafficDatabase(db_file)
    tele = db2.get_engine_telemetry()
    assert tele["db_engine"].startswith("BangDB")

    restored_cfg = db2.load_system_config()
    assert restored_cfg is not None
    assert restored_cfg.session_name == "72시간_안정성_테스트"
    db2.hydrate_session(restored_cfg.session_name)

    summary = db2.get_live_summary()
    assert summary["total_count"] == 12
    assert summary["by_class"] == {"car": 3, "bus": 3, "truck": 3, "motorcycle": 3}
    assert summary["by_movement"]["straight"] == 12
    assert sum(b["total"] for b in summary["timeline_15m"]) == 12

    # CSV(UTF-8 BOM) 및 XLSX(3개 시트) 내보내기 무결성 검증
    csv_bytes = db2.export_csv_bytes(restored_cfg.session_name)
    assert csv_bytes.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM 포함 확인
    csv_text = csv_bytes.decode("utf-8-sig")
    assert "승용차/SUV" in csv_text and "서측 도로 → 동측 도로" in csv_text

    xlsx_bytes = db2.export_xlsx_bytes(restored_cfg.session_name)
    import io
    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes))
    assert wb.sheetnames == ["방향별_차종별_요약", "15분_시간대별_통계", "전체_통과_원본로그"]
    assert wb["전체_통과_원본로그"].max_row == 13  # 헤더 1행 + 데이터 12행
    db2.close()


def test_onnx_detector_and_smart_roi() -> None:
    """실제 YOLOv8 ONNX 모델 추론(단일 ROI 및 2-Tile 초원거리 분할 모드) 정상 구동 검증."""
    gates = default_gates_for_mode("4way")
    roi = compute_effective_roi(ROIConfig(enabled=True, auto_from_gates=True, padding=0.12), gates)
    assert 0.05 < roi[0] < 0.25 and 0.75 < roi[2] < 0.95

    models_dir = Path(__file__).resolve().parent.parent / "models"
    det = VehicleONNXDetector(models_dir)
    dummy_img = np.full((720, 1280, 3), 120, dtype=np.uint8)

    res_fast = det.detect(dummy_img, preset="fast_640", roi_norm=roi)
    res_tiled = det.detect(dummy_img, preset="accurate_960", roi_norm=roi)
    assert isinstance(res_fast, list)
    assert isinstance(res_tiled, list)


def test_steep_oblique_3way_homography_rectification() -> None:
    """낮은 부각(20°)과 큰 대각선 방위각(-36°)의 비스듬한 카메라에서도 호모그래피 지면 보정으로 삼거리 회전이 정확히 판별되는지 검증."""
    from app.models import PerspectiveConfig, default_perspective_quad

    pitch, yaw = 20.0, -36.0
    gates = default_gates_for_mode("3way", pitch_deg=pitch, yaw_deg=yaw)
    persp = PerspectiveConfig(
        enabled=True,
        camera_pitch_deg=pitch,
        camera_yaw_deg=yaw,
        quad=default_perspective_quad(pitch, yaw),
        auto_quad_from_gates=False,
    )
    cfg = SystemConfig(intersection_mode="3way", gates=gates, perspective=persp)
    counter = IntersectionCounter(cfg)

    assert counter.classify_movement("W", "E") == "straight"
    assert counter.classify_movement("E", "W") == "straight"
    assert counter.classify_movement("W", "S") == "right"
    assert counter.classify_movement("E", "S") == "left"
    assert counter.classify_movement("S", "W") == "left"
    assert counter.classify_movement("S", "E") == "right"


def test_oblique_3d_tall_bus_height_parallax_ground_anchor() -> None:
    """비스듬한 뷰에서 대형 버스의 3D 지붕 상단(y1)이 북측 게이트 위로 솟아오르더라도 하단 타이어 접지점(0.86)으로 오카운팅 없이 서->동 직진 판정되는지 검증."""
    from app.models import PerspectiveConfig

    cfg = SystemConfig(
        intersection_mode="4way",
        gates=default_gates_for_mode("4way", pitch_deg=32.0, yaw_deg=-8.0),
        perspective=PerspectiveConfig(camera_pitch_deg=32.0, camera_yaw_deg=-8.0, ground_anchor_y=0.86),
    )
    counter = IntersectionCounter(cfg)
    tracker = ByteTracker(
        min_hits=2,
        ground_anchor_y=cfg.perspective.ground_anchor_y,
        homography=counter.homography,
    )

    fw, fh = 1000, 1000
    # 타이어 접지점 y2 ≈ 500(동서 본선)을 주행하지만, 3D 버스 차체 높이가 커서 지붕 y1 = 230(북측 게이트 y≈300 상단 침범!)인 시나리오
    events = []
    ts = 1_710_000_000.0
    for cx in (160.0, 290.0, 430.0, 560.0, 690.0, 820.0):
        ts += 0.12
        tall_bus_box = (cx - 42.0, 230.0, cx + 42.0, 515.0, 0.91, "bus")
        confirmed = tracker.update([tall_bus_box], timestamp=ts, frame_w=fw, frame_h=fh)
        events.extend(counter.process_tracks(confirmed, tracker.all_known_ids, fw, fh, ts))

    assert len(events) == 1
    assert events[0].entry_gate_id == "W"
    assert events[0].exit_gate_id == "E"
    assert events[0].movement_type == "straight"
    assert events[0].vehicle_type == "bus"


def test_3d_oblique_simulator_perspective_scale_and_counting() -> None:
    """3D 경사 조망 시뮬레이터에서 원거리(상단) 차량이 근거리(하단) 차량보다 원근 축소되어 투영되고 실제 O-D 카운트가 집계되는지 검증."""
    from app.models import PerspectiveConfig, default_perspective_quad
    from app.simulator import IntersectionSimulator

    pitch, yaw = 30.0, -18.0
    sim = IntersectionSimulator(width=1280, height=720, layout="4way", density="high", pitch_deg=pitch, yaw_deg=yaw)
    cfg = SystemConfig(
        intersection_mode="4way",
        gates=default_gates_for_mode("4way", pitch_deg=pitch, yaw_deg=yaw),
        perspective=PerspectiveConfig(
            camera_pitch_deg=pitch,
            camera_yaw_deg=yaw,
            quad=default_perspective_quad(pitch, yaw),
        ),
    )
    counter = IntersectionCounter(cfg)
    tracker = ByteTracker(min_hits=2, ground_anchor_y=cfg.perspective.ground_anchor_y, homography=counter.homography)

    # 고정 dt_override=0.09초로 180스텝(16.2초 분량) 결정론적 전진 시뮬레이션 수행
    total_events = 0
    far_heights: list[float] = []
    near_heights: list[float] = []
    sim_ts = 1_720_000_000.0
    for _ in range(180):
        sim_ts += 0.09
        frame, dets = sim.step(dt_override=0.09)
        assert frame.shape == (720, 1280, 3)
        for x1, y1, x2, y2, _, vcls in dets:
            if vcls == "car":
                if y2 < 290:
                    far_heights.append(y2 - y1)
                elif y2 > 500:
                    near_heights.append(y2 - y1)
        confirmed = tracker.update(dets, timestamp=sim_ts, frame_w=1280, frame_h=720)
        evs = counter.process_tracks(confirmed, tracker.all_known_ids, 1280, 720, sim_ts)
        total_events += len(evs)

    assert total_events >= 4
    assert far_heights and near_heights
    # 비스듬한 원근 투영에 의해 근거리 승용차 픽셀 높이가 원거리 승용차보다 뚜렷하게 커야 함
    assert float(np.mean(near_heights)) > float(np.mean(far_heights)) * 1.35


def test_2way_bidirectional_straight_road_oblique_counting() -> None:
    """양방향 교행 일직선 도로(2way) 모드에서 2개 게이트 직진/유턴 분류 및 양방향 동시 통과 카운팅 검증."""
    from app.models import PerspectiveConfig, default_perspective_quad
    from app.simulator import IntersectionSimulator

    pitch, yaw = 30.0, -14.0
    gates = default_gates_for_mode("2way", pitch_deg=pitch, yaw_deg=yaw)
    assert len(gates) == 2
    assert {g.id for g in gates} == {"W", "E"}

    cfg = SystemConfig(
        intersection_mode="2way",
        gates=gates,
        perspective=PerspectiveConfig(
            camera_pitch_deg=pitch,
            camera_yaw_deg=yaw,
            quad=default_perspective_quad(pitch, yaw),
        ),
    )
    counter = IntersectionCounter(cfg)
    assert counter.classify_movement("W", "E") == "straight"
    assert counter.classify_movement("E", "W") == "straight"
    assert counter.classify_movement("W", "W") == "uturn"
    assert counter.classify_movement("E", "E") == "uturn"

    # 2-게이트 좁은 세로 스팬에서도 유효 ROI가 최소 0.22 이상으로 확장되는지 검증
    roi = compute_effective_roi(ROIConfig(enabled=True, auto_from_gates=True, padding=0.10), gates)
    assert (roi[2] - roi[0]) >= 0.22
    assert (roi[3] - roi[1]) >= 0.22

    # 3D 경사 조망 양방향 직선 도로 시뮬레이터에서 동향(W->E) 및 서향(E->W) 양방향 통과 검증
    sim = IntersectionSimulator(width=1280, height=720, layout="2way", density="high", pitch_deg=pitch, yaw_deg=yaw)
    tracker = ByteTracker(min_hits=2, ground_anchor_y=cfg.perspective.ground_anchor_y, homography=counter.homography)

    events = []
    sim_ts = 1_730_000_000.0
    for _ in range(180):
        sim_ts += 0.09
        frame, dets = sim.step(dt_override=0.09)
        assert frame.shape == (720, 1280, 3)
        confirmed = tracker.update(dets, timestamp=sim_ts, frame_w=1280, frame_h=720)
        events.extend(counter.process_tracks(confirmed, tracker.all_known_ids, 1280, 720, sim_ts))

    we_events = [e for e in events if e.entry_gate_id == "W" and e.exit_gate_id == "E"]
    ew_events = [e for e in events if e.entry_gate_id == "E" and e.exit_gate_id == "W"]
    assert len(we_events) >= 2
    assert len(ew_events) >= 2
    assert all(e.movement_type == "straight" for e in we_events + ew_events)


def test_diverse_camera_angles_360_yaw_low_high_pitch_and_roll_invariance() -> None:
    """저각(12°)~고층(82°), 360° 전방위 방위각(±90° 종방향·+165° 역방향), Roll 기울기(+16°), 반시계 수동 사각형까지 O-D 분류 불변성 검증."""
    from app.models import PerspectiveConfig, default_perspective_quad

    expected_4way = {
        "N->S": "straight", "N->E": "left", "N->W": "right", "N->N": "uturn",
        "E->W": "straight", "E->S": "left", "E->N": "right", "E->E": "uturn",
        "S->N": "straight", "S->W": "left", "S->E": "right", "S->S": "uturn",
        "W->E": "straight", "W->N": "left", "W->S": "right", "W->W": "uturn",
    }
    expected_3way = {
        "W->E": "straight", "E->W": "straight",
        "W->S": "right", "E->S": "left",
        "S->W": "left", "S->E": "right", "S->S": "uturn",
    }
    expected_2way = {
        "W->E": "straight", "E->W": "straight",
        "W->W": "uturn", "E->E": "uturn",
    }

    angles = [
        (12.0, -10.0, 0.0),   # 매우 낮은 폴대·노변 시점
        (26.0, -48.0, 0.0),   # 좌측 코너 대각선
        (26.0, 52.0, 0.0),    # 우측 코너 대각선
        (24.0, -90.0, 0.0),   # 도로 정면 종방향 (서->동 정면 주시)
        (24.0, 90.0, 0.0),    # 도로 반대 종방향 (동->서 정면 주시)
        (28.0, 165.0, 0.0),   # 180° 반대편 역방향 촬영
        (82.0, 15.0, 0.0),    # 고층 건물 급경사 준수직 뷰
        (26.0, -20.0, 16.0),  # 수평 기울어진 거치대(Roll +16°)
    ]

    for pitch, yaw, roll in angles:
        quad = default_perspective_quad(pitch, yaw, roll)
        for mode, expected in (("4way", expected_4way), ("3way", expected_3way), ("2way", expected_2way)):
            gates = default_gates_for_mode(mode, pitch_deg=pitch, yaw_deg=yaw, roll_deg=roll)
            cfg = SystemConfig(
                intersection_mode=mode,
                gates=gates,
                perspective=PerspectiveConfig(
                    enabled=True,
                    camera_pitch_deg=pitch,
                    camera_yaw_deg=yaw,
                    camera_roll_deg=roll,
                    quad=quad,
                    auto_quad_from_gates=False,
                ),
            )
            counter = IntersectionCounter(cfg)
            for route_key, exp_mv in expected.items():
                e_in, e_out = route_key.split("->")
                assert counter.classify_movement(e_in, e_out) == exp_mv, (
                    f"Angle ({pitch}, {yaw}, {roll}) mode={mode} route={route_key} failed"
                )

    # 사용자가 수동 4점 사각형을 반시계방향(거울 반전 순서)으로 입력해도 자동 정규화되어 좌/우회전이 뒤집히지 않는지 검증
    base_quad = default_perspective_quad(28.0, -45.0, 0.0)
    ccw_quad = [base_quad[0], base_quad[3], base_quad[2], base_quad[1]]
    cfg_ccw = SystemConfig(
        intersection_mode="4way",
        gates=default_gates_for_mode("4way", pitch_deg=28.0, yaw_deg=-45.0, roll_deg=0.0),
        perspective=PerspectiveConfig(
            enabled=True,
            camera_pitch_deg=28.0,
            camera_yaw_deg=-45.0,
            quad=ccw_quad,
            auto_quad_from_gates=False,
        ),
    )
    counter_ccw = IntersectionCounter(cfg_ccw)
    for route_key, exp_mv in expected_4way.items():
        e_in, e_out = route_key.split("->")
        assert counter_ccw.classify_movement(e_in, e_out) == exp_mv


def test_end_to_end_simulator_counting_across_diverse_angles() -> None:
    """저각·종방향(-90°)·역방향 기울어짐(+145°/Roll+12°)·고층 급경사(76°) 전 시나리오에서 3D 시뮬레이터->추적->카운팅 종단간 정상 작동 검증."""
    from app.models import PerspectiveConfig, default_perspective_quad
    from app.perspective import recommended_ground_anchor_y
    from app.simulator import IntersectionSimulator

    scenarios = [
        (15.0, -12.0, 0.0, "4way"),   # 낮은 폴대·육교 사거리
        (24.0, -90.0, 0.0, "2way"),   # 도로 정면 종방향 양방향 직선 도로
        (28.0, 145.0, 12.0, "3way"),  # 역방향 + 수평 기울어진 삼거리
        (76.0, 35.0, 0.0, "4way"),    # 고층 건물 급경사 사거리
    ]

    for idx, (pitch, yaw, roll, mode) in enumerate(scenarios):
        sim = IntersectionSimulator(
            width=1280,
            height=720,
            layout=mode,
            density="high",
            pitch_deg=pitch,
            yaw_deg=yaw,
            roll_deg=roll,
            seed=100 + idx,
        )
        anchor = recommended_ground_anchor_y(pitch)
        cfg = SystemConfig(
            intersection_mode=mode,
            gates=default_gates_for_mode(mode, pitch_deg=pitch, yaw_deg=yaw, roll_deg=roll),
            perspective=PerspectiveConfig(
                enabled=True,
                camera_pitch_deg=pitch,
                camera_yaw_deg=yaw,
                camera_roll_deg=roll,
                ground_anchor_y=anchor,
                quad=default_perspective_quad(pitch, yaw, roll),
            ),
        )
        counter = IntersectionCounter(cfg)
        tracker = ByteTracker(
            min_hits=2,
            ground_anchor_y=anchor,
            homography=counter.homography,
            camera_roll_deg=roll,
        )

        events = []
        sim_ts = 1_740_000_000.0 + idx * 1000.0
        for _ in range(180):
            sim_ts += 0.09
            frame, dets = sim.step(dt_override=0.09)
            assert frame.shape == (720, 1280, 3)
            confirmed = tracker.update(dets, timestamp=sim_ts, frame_w=1280, frame_h=720)
            events.extend(counter.process_tracks(confirmed, tracker.all_known_ids, 1280, 720, sim_ts))

        assert len(events) >= 3, (
            f"Scenario ({pitch}, {yaw}, {roll}, {mode}) produced only {len(events)} events"
        )


def test_digital_crop_zoom_and_optical_simulator_zoom() -> None:
    """센서 디지털 크롭 확대(apply_digital_zoom_bgr) 및 3D 광학 줌 시뮬레이터 카운팅 정확도 검증."""
    from app.capture import apply_digital_zoom_bgr
    from app.models import CameraSourceConfig, PerspectiveConfig, default_perspective_quad
    from app.perspective import crop_zoom_window, recommended_ground_anchor_y
    from app.simulator import IntersectionSimulator

    # 1) 정규화 크롭 윈도우 경계 및 배율 검증
    u0, v0, u1, v1 = crop_zoom_window(2.0, 0.5, 0.5)
    assert abs((u1 - u0) - 0.5) < 1e-6 and abs((v1 - v0) - 0.5) < 1e-6
    assert abs(u0 - 0.25) < 1e-6 and abs(v0 - 0.25) < 1e-6

    # 경계 클램핑 검증 (코너 중심 요청 시 0..1 밖으로 벗어나지 않음)
    cu0, cv0, cu1, cv1 = crop_zoom_window(2.0, 0.05, 0.95)
    assert cu0 >= 0.0 and cv1 <= 1.0 and abs((cu1 - cu0) - 0.5) < 1e-6

    # 2) 실제 카메라 프레임 디지털 크롭 확대 시 중앙 마커 영역 픽셀 확대 검증
    img = np.zeros((360, 640, 3), dtype=np.uint8)
    img[160:200, 300:340] = (0, 255, 255)  # 중앙 40x40 노란 사각형
    zoomed = apply_digital_zoom_bgr(img, zoom_factor=2.0, cx=0.5, cy=0.5)
    assert zoomed.shape == img.shape
    raw_bright = int(np.count_nonzero(img[:, :, 2] > 200))
    zoom_bright = int(np.count_nonzero(zoomed[:, :, 2] > 200))
    assert zoom_bright >= int(raw_bright * 3.5)  # 2x 확대 -> 면적 약 4배 증가

    # 3) 3D 광학 줌(1.6x) 시뮬레이터 + 동기화 게이트 카운팅 정확도 검증
    zf = 1.6
    pitch, yaw, roll = 32.0, -8.0, 0.0
    sim = IntersectionSimulator(
        width=1280,
        height=720,
        layout="4way",
        density="high",
        pitch_deg=pitch,
        yaw_deg=yaw,
        roll_deg=roll,
        zoom_factor=zf,
        seed=77,
    )
    anchor = recommended_ground_anchor_y(pitch)
    cfg = SystemConfig(
        intersection_mode="4way",
        gates=default_gates_for_mode("4way", pitch_deg=pitch, yaw_deg=yaw, roll_deg=roll, zoom_factor=zf),
        perspective=PerspectiveConfig(
            enabled=True,
            camera_pitch_deg=pitch,
            camera_yaw_deg=yaw,
            camera_roll_deg=roll,
            ground_anchor_y=anchor,
            quad=default_perspective_quad(pitch, yaw, roll, zoom_factor=zf),
        ),
        camera=CameraSourceConfig(zoom_factor=zf),
    )
    counter = IntersectionCounter(cfg)
    tracker = ByteTracker(
        min_hits=2,
        ground_anchor_y=anchor,
        homography=counter.homography,
        camera_roll_deg=roll,
    )

    events = []
    sim_ts = 1_750_000_000.0
    for _ in range(180):
        sim_ts += 0.09
        frame, dets = sim.step(dt_override=0.09)
        assert frame.shape == (720, 1280, 3)
        confirmed = tracker.update(dets, timestamp=sim_ts, frame_w=1280, frame_h=720)
        events.extend(counter.process_tracks(confirmed, tracker.all_known_ids, 1280, 720, sim_ts))

    assert len(events) >= 3, f"Optical zoomed simulator produced only {len(events)} events"
