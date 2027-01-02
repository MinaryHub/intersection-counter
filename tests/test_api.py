"""FastAPI REST · MJPEG 스냅샷 · 프리셋 전환 · 버전/업데이트 · 파비콘 · 엑셀/CSV 다운로드 통합 테스트."""

from __future__ import annotations

from pathlib import Path
import time
from fastapi.testclient import TestClient
import pytest

from app.main import app


def test_api_end_to_end_flow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INTERSECTION_DATA_DIR", str(tmp_path / "test_data"))

    with TestClient(app) as client:
        # 1) 메인 대시보드 HTML 및 아이콘/매니페스트 로드
        r_html = client.get("/")
        assert r_html.status_code == 200
        assert "교차로 다방향 교통량 관제 시스템" in r_html.text

        r_fav = client.get("/favicon.ico")
        assert r_fav.status_code == 200
        assert len(r_fav.content) > 500

        r_man = client.get("/manifest.webmanifest")
        assert r_man.status_code == 200
        assert "icons" in r_man.json()

        from app.version import read_release_version

        expected_ver = read_release_version()

        # 2) 버전 및 자동 업데이트 설정 API 검증
        r_ver = client.get("/api/version")
        assert r_ver.status_code == 200
        vdata = r_ver.json()
        assert vdata["version"] == expected_ver
        assert vdata["repository"] == "MinaryHub/intersection-counter"

        r_pref = client.put(
            "/api/update/preferences",
            json={"auto_check": True, "auto_apply": False, "check_interval_hours": 6.0},
        )
        assert r_pref.status_code == 200
        assert r_pref.json()["ok"] is True

        # 3) 기본 설정 조회 및 고속 시뮬레이션 구동
        r_cfg = client.get("/api/config")
        assert r_cfg.status_code == 200
        cfg = r_cfg.json()
        cfg["camera"]["source_type"] = "simulator"
        cfg["camera"]["simulator_density"] = "high"
        r_put = client.put("/api/config", json=cfg)
        assert r_put.status_code == 200

        time.sleep(1.2)

        # 4) 실시간 통계 및 경사 원근 호모그래피 헬스 조회
        r_stats = client.get("/api/stats")
        assert r_stats.status_code == 200
        payload = r_stats.json()
        assert "summary" in payload and "health" in payload
        assert payload["health"]["camera_connected"] is True
        assert payload["health"]["app_version"] == expected_ver
        assert payload["health"]["perspective_enabled"] is True
        assert 8.0 <= payload["health"]["camera_pitch_deg"] <= 88.5
        assert "camera_roll_deg" in payload["health"]
        assert len(payload["health"]["perspective_quad"]) == 4

        # 5) 정지 스냅샷 JPEG 확인
        r_snap = client.get("/api/snapshot.jpg")
        assert r_snap.status_code == 200
        assert r_snap.headers["content-type"] == "image/jpeg"
        assert len(r_snap.content) > 2000

        # 6) 다양한 카메라 각도(삼거리 대각선 · 양방향 직선 종방향+기울기 · 고층 역방향 사거리) 프리셋 전환 검증
        r_3w = client.post("/api/preset/3way", json={"camera_pitch_deg": 28.0, "camera_yaw_deg": -22.0})
        assert r_3w.status_code == 200
        cfg_3w = r_3w.json()["config"]
        assert len(cfg_3w["gates"]) == 3
        assert cfg_3w["perspective"]["camera_pitch_deg"] == 28.0
        assert cfg_3w["perspective"]["camera_yaw_deg"] == -22.0

        r_2w = client.post(
            "/api/preset/2way",
            json={"camera_pitch_deg": 24.0, "camera_yaw_deg": -90.0, "camera_roll_deg": 10.0},
        )
        assert r_2w.status_code == 200
        cfg_2w = r_2w.json()["config"]
        assert len(cfg_2w["gates"]) == 2
        assert cfg_2w["intersection_mode"] == "2way"
        assert cfg_2w["camera"]["simulator_layout"] == "2way"
        assert cfg_2w["perspective"]["camera_pitch_deg"] == 24.0
        assert cfg_2w["perspective"]["camera_yaw_deg"] == -90.0
        assert cfg_2w["perspective"]["camera_roll_deg"] == 10.0

        r_4w_steep = client.post(
            "/api/preset/4way",
            json={"camera_pitch_deg": 74.0, "camera_yaw_deg": 135.0, "camera_roll_deg": 0.0},
        )
        assert r_4w_steep.status_code == 200
        cfg_4w_steep = r_4w_steep.json()["config"]
        assert len(cfg_4w_steep["gates"]) == 4
        assert cfg_4w_steep["perspective"]["camera_pitch_deg"] == 74.0
        assert cfg_4w_steep["perspective"]["camera_yaw_deg"] == 135.0
        assert cfg_4w_steep["perspective"]["camera_roll_deg"] == 0.0

        r_4w = client.post("/api/preset/4way", json={"camera_pitch_deg": 32.0, "camera_yaw_deg": -8.0})
        assert r_4w.status_code == 200
        assert len(r_4w.json()["config"]["gates"]) == 4

        # 6.5) 카메라 채널 목록 조회, 원클릭 전환(next / 특정 채널) 및 센서·광학 줌 API 검증
        r_ch = client.get("/api/camera/channels")
        assert r_ch.status_code == 200
        ch_list = r_ch.json()["channels"]
        assert len(ch_list) >= 5
        assert any(c["id"] == "sim:0" for c in ch_list)

        r_sw_next = client.post("/api/camera/switch", json={"direction": "next"})
        assert r_sw_next.status_code == 200
        sw_next = r_sw_next.json()
        assert sw_next["ok"] is True
        assert sw_next["active_channel"]["id"] == "sim:1"
        assert sw_next["config"]["perspective"]["camera_yaw_deg"] == -45.0

        r_sw_explicit = client.post("/api/camera/switch", json={"channel_id": "sim:2"})
        assert r_sw_explicit.status_code == 200
        sw_exp = r_sw_explicit.json()
        assert sw_exp["active_channel"]["id"] == "sim:2"
        assert sw_exp["config"]["perspective"]["camera_yaw_deg"] == -90.0

        r_zoom_on = client.post(
            "/api/camera/zoom",
            json={"zoom_factor": 1.8, "zoom_center_x": 0.5, "zoom_center_y": 0.48},
        )
        assert r_zoom_on.status_code == 200
        z_on = r_zoom_on.json()
        assert z_on["ok"] is True
        assert z_on["zoom_factor"] == 1.8
        assert z_on["config"]["camera"]["zoom_factor"] == 1.8

        time.sleep(0.3)
        r_snap_zoom = client.get("/api/snapshot.jpg")
        assert r_snap_zoom.status_code == 200
        assert len(r_snap_zoom.content) > 2000

        r_zoom_off = client.post("/api/camera/zoom", json={"zoom_factor": 1.0})
        assert r_zoom_off.status_code == 200
        assert r_zoom_off.json()["zoom_factor"] == 1.0

        # 7) CSV 및 XLSX 다운로드 확인
        r_csv = client.get("/api/export/csv")
        assert r_csv.status_code == 200
        assert r_csv.content.startswith(b"\xef\xbb\xbf")

        r_xlsx = client.get("/api/export/xlsx")
        assert r_xlsx.status_code == 200
        assert len(r_xlsx.content) > 3000
