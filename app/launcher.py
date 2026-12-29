"""Windows · Linux 독립 실행형 바이너리(PyInstaller) 엔트리포인트 및 자체 검증 런처.

지원 플래그:
  IntersectionCounter                  서버 구동 + 기본 브라우저 대시보드 자동 오픈 + 무중단 워치독
  IntersectionCounter --no-browser     헤드리스 미니PC 서버 전용 구동
  IntersectionCounter --port 8080      포트 변경 구동
  IntersectionCounter --version        버전 정보 출력 후 종료
  IntersectionCounter --selftest       임시 BangDB + ONNX 검출기 + FastAPI 엔드포인트 자가 진단 후 종료 (CI 검증용)
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser

import httpx
import uvicorn

from app.main import app
from app.paths import get_resource_root, get_writable_root, is_frozen
from app.updater import RESTART_EXIT_CODE
from app.version import read_release_version


def _configure_utf8_stdio() -> None:
    """Windows 기본 콘솔/파이프(cp949·cp1252) 환경에서도 한글 로그 출력 시 UnicodeEncodeError가 발생하지 않도록 보장한다."""
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def run_selftest() -> int:
    """패키징된 바이너리가 실제 BangDB 사이드카, ONNX 모델, FastAPI 라우트를 정상 구동하는지 자가 검증한다."""
    _configure_utf8_stdio()
    ver = read_release_version(get_resource_root())
    print(f"[SELFTEST] IntersectionCounter v{ver} 자가 진단 시작...", flush=True)

    with tempfile.TemporaryDirectory(prefix="ic_selftest_", ignore_cleanup_errors=True) as tmp_dir:
        os.environ["INTERSECTION_DATA_DIR"] = str(Path(tmp_dir) / "data")
        port = _pick_free_port()
        cfg = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        server = uvicorn.Server(cfg)

        t = threading.Thread(target=server.run, daemon=True)
        t.start()

        base = f"http://127.0.0.1:{port}"
        ok = False
        try:
            with httpx.Client(timeout=10.0) as client:
                deadline = time.monotonic() + 20.0
                while time.monotonic() < deadline:
                    try:
                        r = client.get(f"{base}/api/version")
                        if r.status_code == 200:
                            ok = True
                            break
                    except Exception:
                        pass
                    time.sleep(0.15)

                if not ok:
                    print("[SELFTEST] 서버 부팅 대기 시간 초과", file=sys.stderr)
                    return 1

                # 시뮬레이터 프레임 및 스냅샷·통계·엑셀 생성 확인
                time.sleep(1.0)
                r_stats = client.get(f"{base}/api/stats")
                assert r_stats.status_code == 200, f"stats status={r_stats.status_code}"
                health = r_stats.json()["health"]
                assert health["camera_connected"] is True
                assert str(health["db_engine"]).startswith("BangDB")

                r_snap = client.get(f"{base}/api/snapshot.jpg")
                assert r_snap.status_code == 200 and len(r_snap.content) > 1000

                r_xlsx = client.get(f"{base}/api/export/xlsx")
                assert r_xlsx.status_code == 200 and len(r_xlsx.content) > 2000

                print(
                    f"[SELFTEST] 성공 — {health['db_engine']}, 해상도={health['resolution']}, 스냅샷={len(r_snap.content)}B",
                    flush=True,
                )
        finally:
            server.should_exit = True
            t.join(timeout=10.0)

    return 0


def _serve_worker(host: str, port: int, open_browser: bool) -> int:
    if open_browser:
        def _delayed_open() -> None:
            url = f"http://127.0.0.1:{port}"
            for _ in range(40):
                try:
                    with httpx.Client(timeout=1.0) as c:
                        if c.get(f"{url}/api/version").status_code == 200:
                            webbrowser.open(url)
                            return
                except Exception:
                    pass
                time.sleep(0.2)

        threading.Thread(target=_delayed_open, daemon=True).start()

    uvicorn.run(app, host=host, port=port, log_level="info")
    return 0


def main() -> int:
    _configure_utf8_stdio()
    parser = argparse.ArgumentParser(description="교차로 다방향 실시간 차량 카운팅 관제 시스템")
    parser.add_argument("--host", default="0.0.0.0", help="바인딩 호스트 (기본: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")), help="웹 대시보드 포트 (기본: 8000)")
    parser.add_argument("--no-browser", action="store_true", help="시작 시 웹 브라우저 자동 열기 생략")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--version", action="store_true", help="버전 출력 후 종료")
    parser.add_argument("--selftest", action="store_true", help="패키지 자가 진단 실행 후 종료")
    args = parser.parse_args()

    res_root = get_resource_root()
    ver = read_release_version(res_root)
    if args.version:
        print(f"IntersectionCounter {ver}")
        return 0

    if args.selftest:
        return run_selftest()

    if args.worker or not is_frozen():
        return _serve_worker(args.host, args.port, open_browser=not args.no_browser)

    # Frozen 독립 실행 모드: 부모 프로세스가 무중단 워치독 역할을 수행하여
    # 비정상 종료 또는 자동 업데이트(종료 코드 42) 시 즉시 재기동한다.
    print("==============================================================")
    print(f" 교차로 다방향 차량 카운팅 관제 시스템 v{ver}")
    print(f" 데이터 저장 경로: {get_writable_root() / 'data'}")
    print(f" 웹 관제 주소:     http://localhost:{args.port}")
    print("==============================================================", flush=True)

    first_launch = True
    while True:
        cmd = [sys.executable, "--worker", "--host", args.host, "--port", str(args.port)]
        if args.no_browser or not first_launch:
            cmd.append("--no-browser")
        first_launch = False

        try:
            proc = subprocess.Popen(cmd)
            code = proc.wait()
        except KeyboardInterrupt:
            proc.terminate()
            proc.wait(timeout=5.0)
            return 0

        if code == 0:
            return 0
        if code == RESTART_EXIT_CODE:
            print("[자동 업데이트] 패치 완료 — 새 버전으로 즉시 재기동합니다...", flush=True)
            time.sleep(1.0)
            continue
        print(f"[워치독] 서버 비정상 종료(코드 {code}) 감지 — 3초 후 자동 복구 재기동...", flush=True)
        time.sleep(3.0)


if __name__ == "__main__":
    raise SystemExit(main())
