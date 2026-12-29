"""BangDB (github.com/MinaryHub/BangDB) 시계열·WAL 기반 장시간 무손실 저장소 및 엑셀/CSV 리포터.

특징:
- 사용자 개발 순수 Go 관계형·시계열 DB인 BangDB 엔진 100% 적용 (SQLite 의존성 완전 제거)
- 차량 통과 이력(`passages`)을 BangDB `USING timeseries` 테이블에 저장하여
  수 일 연속 촬영 시 열 단위 블록 압축(일반 테이블 대비 약 1/5 용량) 및 `USING TIME RANGE` 고속 스캔 활용
- 운영 로그(`system_logs`)에 BangDB 시계열 `retention = '14 days'` 자동 블록 만료 적용
- BangDB 내장 `time_bucket('15 minutes', ts_ms, 'ms')` 함수로 15분 단위 교통량을 DB 엔진 내부에서 즉시 집계
- 온라인 무중단 정기 백업(`-backup-dir`, 무결성 자동 검증) 및 WAL 크래시 자동 복구 지원
"""

from __future__ import annotations

from collections import defaultdict, deque
import csv
from datetime import datetime
import io
import json
from pathlib import Path
import threading
import time
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .bangdb_client import BangDBClient
from .models import (
    MOVEMENT_LABELS_KO,
    VEHICLE_LABELS_KO,
    PassageEvent,
    SystemConfig,
    VehicleClassKey,
)

VEHICLE_KEYS: list[VehicleClassKey] = ["car", "bus", "truck", "motorcycle"]
MOVEMENT_KEYS: list[str] = ["straight", "left", "right", "uturn"]


def _bucket_15min(ts: float) -> str:
    """초 단위 epoch 타임스탬프를 로컬 시간 기준 'YYYY-MM-DD HH:MM' (15분 단위) 문자열로 변환한다."""
    dt = datetime.fromtimestamp(ts)
    floored_min = (dt.minute // 15) * 15
    return dt.replace(minute=floored_min, second=0, microsecond=0).strftime("%Y-%m-%d %H:%M")


class TrafficDatabase:
    """BangDB(시계열 + B+Tree + WAL) 기반 스레드 안전 영구 저장소 + O(1) 실시간 통계 집계기."""

    def __init__(
        self,
        db_path: str | Path,
        preferred_port: int | None = None,
        enable_scheduled_backup: bool = False,
    ) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.client = BangDBClient(
            db_path=self.db_path,
            preferred_port=preferred_port,
            enable_scheduled_backup=enable_scheduled_backup,
        )
        self._init_schema()

        # O(1) 인메모리 집계 캐시 (현재 활성 session_name 기준)
        self._active_session: str = ""
        self._total_count: int = 0
        self._by_class: dict[str, int] = {k: 0 for k in VEHICLE_KEYS}
        self._by_movement: dict[str, int] = {k: 0 for k in MOVEMENT_KEYS}
        self._by_route: dict[str, dict[str, Any]] = {}
        self._buckets_15m: dict[str, dict[str, int]] = {}
        self._recent_events: deque[dict[str, Any]] = deque(maxlen=50)

    def _init_schema(self) -> None:
        with self._lock:
            self.client.exec(
                """
                CREATE TABLE IF NOT EXISTS system_settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS passages (
                    ts_ms INTEGER NOT NULL,
                    timestamp REAL NOT NULL,
                    iso_time TEXT NOT NULL,
                    session_name TEXT NOT NULL,
                    track_id INTEGER NOT NULL,
                    vehicle_type TEXT NOT NULL,
                    entry_gate_id TEXT NOT NULL,
                    entry_gate_name TEXT NOT NULL,
                    exit_gate_id TEXT NOT NULL,
                    exit_gate_name TEXT NOT NULL,
                    movement_type TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    dwell_time_sec REAL NOT NULL,
                    inferred_entry INTEGER NOT NULL
                ) USING timeseries WITH (time_column = ts_ms, time_unit = 'ms');
                CREATE TABLE IF NOT EXISTS system_logs (
                    ts_sec INTEGER NOT NULL,
                    level TEXT NOT NULL,
                    message TEXT NOT NULL
                ) USING timeseries WITH (time_column = ts_sec, time_unit = 's', retention = '14 days');
                """
            )

    def close(self) -> None:
        with self._lock:
            self.client.close()

    def get_engine_telemetry(self) -> dict[str, Any]:
        """대시보드 관제 표시용 BangDB 엔진 상태 및 파일 크기 정보를 반환한다."""
        total_bytes = 0
        for candidate in (
            self.db_path,
            Path(f"{self.db_path}-wal"),
        ):
            if candidate.exists():
                try:
                    total_bytes += candidate.stat().st_size
                except OSError:
                    pass
        st = self.client.stats()
        return {
            "db_engine": f"BangDB v{self.client.version}",
            "db_console_url": self.client.base_url,
            "db_size_mb": round(total_bytes / (1024 * 1024), 2),
            "db_commits": int(st.get("Commits", 0)),
            "db_wal_kb": round(float(st.get("WALBytes", 0)) / 1024.0, 1),
            "db_cache_hits": int(st.get("PageCacheHits", 0)),
            "db_restarts": self.client.restart_count,
        }

    def load_json_setting(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            rows = self.client.query(
                "SELECT value_json FROM system_settings WHERE key = ?",
                [key],
            )
        if not rows:
            return None
        try:
            val = json.loads(str(rows[0]["value_json"]))
            return val if isinstance(val, dict) else None
        except Exception:
            return None

    def save_json_setting(self, key: str, data: dict[str, Any]) -> None:
        payload = json.dumps(data, ensure_ascii=False)
        now = time.time()
        with self._lock:
            self.client.exec(
                """
                INSERT INTO system_settings(key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                """,
                [key, payload, now],
            )

    def load_system_config(self) -> SystemConfig | None:
        data = self.load_json_setting("active_config")
        if not data:
            return None
        try:
            return SystemConfig.from_dict(data)
        except Exception:
            return None

    def save_system_config(self, cfg: SystemConfig) -> None:
        self.save_json_setting("active_config", cfg.to_dict())
        if cfg.session_name != self._active_session:
            self.hydrate_session(cfg.session_name)

    def log_event(self, level: str, message: str) -> None:
        now_sec = int(time.time())
        with self._lock:
            # system_logs는 BangDB 시계열 retention = '14 days' 설정으로 오래된 블록이 자동 정리됨
            self.client.exec(
                "INSERT INTO system_logs(ts_sec, level, message) VALUES (?, ?, ?)",
                [now_sec, level, message],
            )

    def hydrate_session(self, session_name: str) -> None:
        """지정된 세션의 BangDB 시계열 레코드로부터 인메모리 누적 카운터를 1회 복원한다."""
        with self._lock:
            self._active_session = session_name
            self._total_count = 0
            self._by_class = {k: 0 for k in VEHICLE_KEYS}
            self._by_movement = {k: 0 for k in MOVEMENT_KEYS}
            self._by_route = {}
            self._buckets_15m = {}
            self._recent_events.clear()

            rows = self.client.query(
                """
                SELECT entry_gate_id, MIN(entry_gate_name) AS entry_gate_name,
                       exit_gate_id, MIN(exit_gate_name) AS exit_gate_name,
                       movement_type, vehicle_type, COUNT(*) AS cnt
                FROM passages
                WHERE session_name = ?
                GROUP BY entry_gate_id, exit_gate_id, movement_type, vehicle_type
                """,
                [session_name],
            )

            for r in rows:
                cnt = int(r["cnt"])
                vtype = str(r["vehicle_type"])
                mv = str(r["movement_type"])
                self._total_count += cnt
                if vtype in self._by_class:
                    self._by_class[vtype] += cnt
                if mv in self._by_movement:
                    self._by_movement[mv] += cnt

                rkey = f"{r['entry_gate_id']}->{r['exit_gate_id']}"
                entry = self._by_route.get(rkey)
                if entry is None:
                    entry = {
                        "route_key": rkey,
                        "entry_gate_id": r["entry_gate_id"],
                        "entry_gate_name": r["entry_gate_name"],
                        "exit_gate_id": r["exit_gate_id"],
                        "exit_gate_name": r["exit_gate_name"],
                        "movement_type": mv,
                        "movement_label": MOVEMENT_LABELS_KO.get(mv, mv),
                        "total": 0,
                        "car": 0,
                        "bus": 0,
                        "truck": 0,
                        "motorcycle": 0,
                    }
                    self._by_route[rkey] = entry
                entry["total"] += cnt
                if vtype in entry:
                    entry[vtype] += cnt

            # BangDB 내장 time_bucket 함수 + USING TIME RANGE 스캔으로 최근 24시간 15분 버킷 고속 집계
            cutoff_ms = int((time.time() - 86400.0) * 1000)
            bucket_rows = self.client.query(
                """
                SELECT time_bucket('15 minutes', ts_ms, 'ms') AS bucket_ms,
                       vehicle_type, COUNT(*) AS cnt
                FROM passages
                WHERE ts_ms >= ? AND session_name = ?
                GROUP BY bucket_ms, vehicle_type
                ORDER BY bucket_ms ASC
                """,
                [cutoff_ms, session_name],
            )
            for r in bucket_rows:
                b_sec = float(r["bucket_ms"]) / 1000.0
                bkey = _bucket_15min(b_sec)
                cnt = int(r["cnt"])
                vt = str(r["vehicle_type"])
                b = self._buckets_15m.setdefault(
                    bkey, {"total": 0, "car": 0, "bus": 0, "truck": 0, "motorcycle": 0}
                )
                b["total"] += cnt
                if vt in b:
                    b[vt] += cnt

            # 최근 통과 이벤트 50건 복원 (USING TIME RANGE 역순 스캔, 별도 정렬 불필요)
            rec_rows = self.client.query(
                """
                SELECT timestamp, iso_time, session_name, track_id, vehicle_type,
                       entry_gate_id, entry_gate_name, exit_gate_id, exit_gate_name,
                       movement_type, confidence, dwell_time_sec, inferred_entry
                FROM passages
                WHERE session_name = ?
                ORDER BY ts_ms DESC
                LIMIT 50
                """,
                [session_name],
            )
            for r in reversed(rec_rows):
                ev = PassageEvent(
                    timestamp=float(r["timestamp"]),
                    iso_time=str(r["iso_time"]),
                    session_name=str(r["session_name"]),
                    track_id=int(r["track_id"]),
                    vehicle_type=r["vehicle_type"],
                    entry_gate_id=str(r["entry_gate_id"]),
                    entry_gate_name=str(r["entry_gate_name"]),
                    exit_gate_id=str(r["exit_gate_id"]),
                    exit_gate_name=str(r["exit_gate_name"]),
                    movement_type=r["movement_type"],
                    confidence=float(r["confidence"]),
                    dwell_time_sec=float(r["dwell_time_sec"]),
                    inferred_entry=bool(r["inferred_entry"]),
                )
                self._recent_events.appendleft(ev.to_dict())

    def record_passages(self, events: list[PassageEvent]) -> None:
        """새로 발생한 통과 이벤트들을 BangDB /batch 단일 트랜잭션으로 영구 저장하고 O(1) 집계를 갱신한다."""
        if not events:
            return
        insert_sql = """
            INSERT INTO passages(
                ts_ms, timestamp, iso_time, session_name, track_id, vehicle_type,
                entry_gate_id, entry_gate_name, exit_gate_id, exit_gate_name,
                movement_type, confidence, dwell_time_sec, inferred_entry
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        stmts: list[tuple[str, list[Any] | dict[str, Any] | None]] = [
            (
                insert_sql,
                [
                    int(round(ev.timestamp * 1000)),
                    ev.timestamp,
                    ev.iso_time,
                    ev.session_name,
                    ev.track_id,
                    ev.vehicle_type,
                    ev.entry_gate_id,
                    ev.entry_gate_name,
                    ev.exit_gate_id,
                    ev.exit_gate_name,
                    ev.movement_type,
                    ev.confidence,
                    ev.dwell_time_sec,
                    1 if ev.inferred_entry else 0,
                ],
            )
            for ev in events
        ]

        with self._lock:
            self.client.batch(stmts)

            for ev in events:
                if ev.session_name != self._active_session:
                    continue
                self._total_count += 1
                self._by_class[ev.vehicle_type] = self._by_class.get(ev.vehicle_type, 0) + 1
                self._by_movement[ev.movement_type] = self._by_movement.get(ev.movement_type, 0) + 1

                rkey = f"{ev.entry_gate_id}->{ev.exit_gate_id}"
                entry = self._by_route.get(rkey)
                if entry is None:
                    entry = {
                        "route_key": rkey,
                        "entry_gate_id": ev.entry_gate_id,
                        "entry_gate_name": ev.entry_gate_name,
                        "exit_gate_id": ev.exit_gate_id,
                        "exit_gate_name": ev.exit_gate_name,
                        "movement_type": ev.movement_type,
                        "movement_label": MOVEMENT_LABELS_KO.get(ev.movement_type, ev.movement_type),
                        "total": 0,
                        "car": 0,
                        "bus": 0,
                        "truck": 0,
                        "motorcycle": 0,
                    }
                    self._by_route[rkey] = entry
                else:
                    entry["entry_gate_name"] = ev.entry_gate_name
                    entry["exit_gate_name"] = ev.exit_gate_name
                    entry["movement_type"] = ev.movement_type
                    entry["movement_label"] = MOVEMENT_LABELS_KO.get(ev.movement_type, ev.movement_type)

                entry["total"] += 1
                entry[ev.vehicle_type] = entry.get(ev.vehicle_type, 0) + 1

                bkey = _bucket_15min(ev.timestamp)
                b = self._buckets_15m.setdefault(
                    bkey, {"total": 0, "car": 0, "bus": 0, "truck": 0, "motorcycle": 0}
                )
                b["total"] += 1
                b[ev.vehicle_type] = b.get(ev.vehicle_type, 0) + 1
                if len(self._buckets_15m) > 120:
                    oldest_key = sorted(self._buckets_15m.keys())[0]
                    del self._buckets_15m[oldest_key]

                self._recent_events.appendleft(ev.to_dict())

    def reset_session_data(self, session_name: str) -> int:
        """해당 세션의 BangDB 카운팅 기록을 초기화한다."""
        with self._lock:
            res = self.client.exec(
                "DELETE FROM passages WHERE session_name = ?",
                [session_name],
            )
            deleted = int(res.get("rowsAffected", 0))
        self.hydrate_session(session_name)
        self.log_event("INFO", f"세션 '{session_name}' 데이터 초기화 완료 ({deleted}건 삭제)")
        return deleted

    def list_sessions(self) -> list[dict[str, Any]]:
        with self._lock:
            return self.client.query(
                """
                SELECT session_name, COUNT(*) AS total,
                       MIN(iso_time) AS first_time, MAX(iso_time) AS last_time
                FROM passages
                GROUP BY session_name
                ORDER BY MAX(ts_ms) DESC
                """
            )

    def get_live_summary(self) -> dict[str, Any]:
        """실시간 대시보드 푸시용 O(1) 집계 스냅샷 반환."""
        with self._lock:
            routes_sorted = sorted(
                (dict(v) for v in self._by_route.values()),
                key=lambda x: (-x["total"], x["route_key"]),
            )
            gate_totals: dict[str, dict[str, int]] = defaultdict(lambda: {"in": 0, "out": 0})
            for r in routes_sorted:
                gate_totals[r["entry_gate_id"]]["in"] += r["total"]
                gate_totals[r["exit_gate_id"]]["out"] += r["total"]

            timeline = [
                {"bucket": k, **self._buckets_15m[k]}
                for k in sorted(self._buckets_15m.keys())[-32:]
            ]
            return {
                "session_name": self._active_session,
                "total_count": self._total_count,
                "by_class": dict(self._by_class),
                "by_movement": dict(self._by_movement),
                "by_route": routes_sorted,
                "gate_totals": dict(gate_totals),
                "timeline_15m": timeline,
                "recent_events": list(self._recent_events),
            }

    def export_csv_bytes(self, session_name: str) -> bytes:
        """한국어 Excel 호환 UTF-8 BOM(utf-8-sig) CSV 바이트를 생성한다."""
        with self._lock:
            rows = self.client.query(
                """
                SELECT iso_time, session_name, track_id,
                       entry_gate_id, entry_gate_name, exit_gate_id, exit_gate_name,
                       movement_type, vehicle_type, confidence, dwell_time_sec, inferred_entry
                FROM passages
                WHERE session_name = ?
                ORDER BY ts_ms ASC
                """,
                [session_name],
            )

        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "연번",
                "통과시각",
                "세션명",
                "트랙ID",
                "진입방향ID",
                "진입방향명",
                "진출방향ID",
                "진출방향명",
                "이동경로",
                "회전유형",
                "차종",
                "신뢰도",
                "교차로체류시간(초)",
                "진입보정여부",
            ]
        )
        for idx, r in enumerate(rows, start=1):
            writer.writerow(
                [
                    idx,
                    r["iso_time"],
                    r["session_name"],
                    r["track_id"],
                    r["entry_gate_id"],
                    r["entry_gate_name"],
                    r["exit_gate_id"],
                    r["exit_gate_name"],
                    f"{r['entry_gate_name']} → {r['exit_gate_name']}",
                    MOVEMENT_LABELS_KO.get(str(r["movement_type"]), str(r["movement_type"])),
                    VEHICLE_LABELS_KO.get(str(r["vehicle_type"]), str(r["vehicle_type"])),
                    f"{float(r['confidence']):.3f}",
                    f"{float(r['dwell_time_sec']):.2f}",
                    "보정" if r["inferred_entry"] else "정규",
                ]
            )
        return buf.getvalue().encode("utf-8-sig")

    def export_xlsx_bytes(self, session_name: str) -> bytes:
        """방향별 O-D 요약 / 15분 시간대별 교통량 / 전체 원본 로그 3개 시트 엑셀 보고서를 생성한다."""
        with self._lock:
            rows = self.client.query(
                """
                SELECT timestamp, iso_time, track_id,
                       entry_gate_id, entry_gate_name, exit_gate_id, exit_gate_name,
                       movement_type, vehicle_type, confidence, dwell_time_sec, inferred_entry
                FROM passages
                WHERE session_name = ?
                ORDER BY ts_ms ASC
                """,
                [session_name],
            )

        wb = Workbook()
        header_fill = PatternFill("solid", fgColor="1E293B")
        header_font = Font(bold=True, color="FFFFFF", size=11)
        sub_fill = PatternFill("solid", fgColor="F1F5F9")
        bold_font = Font(bold=True, size=11)
        thin = Side(border_style="thin", color="CBD5E1")
        border = Border(left=thin, right=thin, top=thin, bottom=thin)
        center = Alignment(horizontal="center", vertical="center")

        # ── 시트 1: 방향별 × 차종별 교통량 요약 ──
        ws1 = wb.active
        ws1.title = "방향별_차종별_요약"
        ws1.append([f"교차로 교통량 조사 보고서 (BangDB 시계열 엔진) — {session_name}"])
        ws1["A1"].font = Font(bold=True, size=14, color="0F172A")
        ws1.append([f"생성 시각: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | 총 통과 대수: {len(rows):,}대"])
        ws1.append([])

        headers1 = [
            "진입 방향",
            "진출 방향",
            "회전 유형",
            "승용차/SUV",
            "버스",
            "화물트럭",
            "이륜차",
            "합계(대)",
            "구성비(%)",
        ]
        ws1.append(headers1)
        for col_idx in range(1, len(headers1) + 1):
            cell = ws1.cell(row=4, column=col_idx)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = center
            cell.border = border

        route_agg: dict[tuple[str, str], dict[str, Any]] = {}
        time_agg: dict[str, dict[str, int]] = {}
        grand_total = len(rows)

        for r in rows:
            key = (str(r["entry_gate_id"]), str(r["exit_gate_id"]))
            item = route_agg.get(key)
            mv_str = str(r["movement_type"])
            vt = str(r["vehicle_type"])
            if item is None:
                item = {
                    "entry_name": f"{r['entry_gate_name']} ({r['entry_gate_id']})",
                    "exit_name": f"{r['exit_gate_name']} ({r['exit_gate_id']})",
                    "movement": MOVEMENT_LABELS_KO.get(mv_str, mv_str),
                    "car": 0,
                    "bus": 0,
                    "truck": 0,
                    "motorcycle": 0,
                    "total": 0,
                }
                route_agg[key] = item
            if vt in item:
                item[vt] += 1
            item["total"] += 1

            b15 = _bucket_15min(float(r["timestamp"]))
            tb = time_agg.setdefault(
                b15,
                {
                    "car": 0,
                    "bus": 0,
                    "truck": 0,
                    "motorcycle": 0,
                    "straight": 0,
                    "left": 0,
                    "right": 0,
                    "uturn": 0,
                    "total": 0,
                },
            )
            if vt in tb:
                tb[vt] += 1
            if mv_str in tb:
                tb[mv_str] += 1
            tb["total"] += 1

        row_cursor = 5
        totals_cls = {"car": 0, "bus": 0, "truck": 0, "motorcycle": 0}
        for _, item in sorted(route_agg.items(), key=lambda kv: (-kv[1]["total"], kv[0])):
            ratio = (item["total"] / grand_total * 100.0) if grand_total > 0 else 0.0
            vals = [
                item["entry_name"],
                item["exit_name"],
                item["movement"],
                item["car"],
                item["bus"],
                item["truck"],
                item["motorcycle"],
                item["total"],
                round(ratio, 2),
            ]
            ws1.append(vals)
            for c_i in range(1, len(vals) + 1):
                c = ws1.cell(row=row_cursor, column=c_i)
                c.border = border
                if c_i >= 3:
                    c.alignment = center
            for k in totals_cls:
                totals_cls[k] += item[k]
            row_cursor += 1

        sum_vals = [
            "전체 합계",
            "-",
            "-",
            totals_cls["car"],
            totals_cls["bus"],
            totals_cls["truck"],
            totals_cls["motorcycle"],
            grand_total,
            100.0 if grand_total > 0 else 0.0,
        ]
        ws1.append(sum_vals)
        for c_i in range(1, len(sum_vals) + 1):
            c = ws1.cell(row=row_cursor, column=c_i)
            c.fill = sub_fill
            c.font = bold_font
            c.border = border
            c.alignment = center

        # ── 시트 2: 15분 시간대별 교통량 ──
        ws2 = wb.create_sheet("15분_시간대별_통계")
        headers2 = [
            "시간대 (15분 단위)",
            "승용차/SUV",
            "버스",
            "화물트럭",
            "이륜차",
            "직진",
            "좌회전",
            "우회전",
            "유턴",
            "총 통과대수",
        ]
        ws2.append(headers2)
        for c_i in range(1, len(headers2) + 1):
            c = ws2.cell(row=1, column=c_i)
            c.fill = header_fill
            c.font = header_font
            c.alignment = center
            c.border = border

        for r_idx, bkey in enumerate(sorted(time_agg.keys()), start=2):
            tb = time_agg[bkey]
            vals2 = [
                bkey,
                tb["car"],
                tb["bus"],
                tb["truck"],
                tb["motorcycle"],
                tb["straight"],
                tb["left"],
                tb["right"],
                tb["uturn"],
                tb["total"],
            ]
            ws2.append(vals2)
            for c_i in range(1, len(vals2) + 1):
                c = ws2.cell(row=r_idx, column=c_i)
                c.border = border
                c.alignment = center

        # ── 시트 3: 개별 차량 통과 원본 로그 ──
        ws3 = wb.create_sheet("전체_통과_원본로그")
        headers3 = [
            "연번",
            "통과 시각",
            "트랙 ID",
            "진입 방향",
            "진출 방향",
            "회전 유형",
            "차종",
            "검출 신뢰도",
            "체류시간(초)",
            "판정 구분",
        ]
        ws3.append(headers3)
        for c_i in range(1, len(headers3) + 1):
            c = ws3.cell(row=1, column=c_i)
            c.fill = header_fill
            c.font = header_font
            c.alignment = center

        for idx, r in enumerate(rows[:200_000], start=1):
            mv_str = str(r["movement_type"])
            vt = str(r["vehicle_type"])
            ws3.append(
                [
                    idx,
                    r["iso_time"],
                    r["track_id"],
                    f"{r['entry_gate_name']} ({r['entry_gate_id']})",
                    f"{r['exit_gate_name']} ({r['exit_gate_id']})",
                    MOVEMENT_LABELS_KO.get(mv_str, mv_str),
                    VEHICLE_LABELS_KO.get(vt, vt),
                    round(float(r["confidence"]), 3),
                    round(float(r["dwell_time_sec"]), 2),
                    "진입보정" if r["inferred_entry"] else "정규교차",
                ]
            )

        for ws in (ws1, ws2, ws3):
            for col in range(1, ws.max_column + 1):
                col_letter = get_column_letter(col)
                ws.column_dimensions[col_letter].width = 18 if col <= 2 else 14

        out = io.BytesIO()
        wb.save(out)
        return out.getvalue()
