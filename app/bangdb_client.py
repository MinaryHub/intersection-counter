"""BangDB (github.com/MinaryHub/BangDB) Python 클라이언트 및 임베디드 사이드카 서버 매니저.

특징:
- 순수 Go 단일 바이너리 BangDB를 자동 탐색·빌드 또는 공식 GitHub Release(v0.8.104)에서 자동 준비
- stdin=DEVNULL 및 파일 기반 로그 리다이렉션으로 수 일 연속 가동 시 파이프 데드락 원천 차단
- BangDB HTTP/JSON API (/query, /exec, /batch, /health, /stats) Keep-Alive 커넥션 풀 연동
- 프로세스 비정상 종료 시 자동 재기동(WAL 크래시 자동 복구) 및 6시간 주기 무중단 온라인 백업 지원
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
import platform
import shutil
import socket
import subprocess
import threading
import time
from typing import Any
import urllib.request

import httpx

logger = logging.getLogger("intersection.bangdb")

BANGDB_RELEASE_VERSION = "0.8.104"
BANGDB_RELEASE_BASE = (
    f"https://github.com/MinaryHub/BangDB/releases/download/v{BANGDB_RELEASE_VERSION}"
)


def _detect_release_asset_name() -> str:
    sys_name = platform.system().lower()
    machine = platform.machine().lower()
    if machine in ("x86_64", "amd64"):
        arch = "amd64"
    elif machine in ("aarch64", "arm64"):
        arch = "arm64"
    else:
        raise RuntimeError(f"지원되지 않는 CPU 아키텍처입니다: {machine}")

    if sys_name == "windows":
        return f"bangdb-{BANGDB_RELEASE_VERSION}-windows-{arch}.exe"
    if sys_name == "darwin":
        return f"bangdb-{BANGDB_RELEASE_VERSION}-darwin-{arch}"
    if sys_name == "linux":
        return f"bangdb-{BANGDB_RELEASE_VERSION}-linux-{arch}"
    raise RuntimeError(f"지원되지 않는 운영체제입니다: {sys_name}")


def ensure_bangdb_binary(project_root: Path) -> Path:
    """BangDB 실행 바이너리를 탐색하고 없으면 로컬 Go 빌드 또는 공식 릴리스에서 준비한다."""
    env_bin = os.environ.get("BANGDB_BIN", "").strip()
    if env_bin and Path(env_bin).is_file():
        return Path(env_bin)

    from .paths import get_resource_root, get_writable_root

    is_win = platform.system().lower() == "windows"
    exe_name = "bangdb.exe" if is_win else "bangdb"

    # PyInstaller 번들 내부에 사전 포함된 BangDB 바이너리 우선 확인
    for cand_root in (get_resource_root(), project_root):
        cand = cand_root / "bin" / exe_name
        if cand.is_file() and cand.stat().st_size > 100_000:
            return cand

    bin_dir = get_writable_root() / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    target = bin_dir / exe_name
    if target.is_file() and target.stat().st_size > 100_000:
        return target

    # 1) vendor/BangDB 소스와 Go 툴체인이 있으면 즉시 로컬 빌드
    vendor_dir = project_root / "vendor" / "BangDB"
    go_exe = shutil.which("go")
    if go_exe and (vendor_dir / "go.mod").is_file():
        logger.info("로컬 소스에서 BangDB 바이너리 빌드 중: %s", vendor_dir)
        ldflags = f"-s -w -X github.com/knoxxr/bangdb.Version={BANGDB_RELEASE_VERSION}"
        subprocess.run(
            [go_exe, "build", "-ldflags", ldflags, "-o", str(target), "./cmd/bangdb"],
            cwd=str(vendor_dir),
            check=True,
        )
        if not is_win:
            target.chmod(0o755)
        return target

    # 2) Go 미설치 환경(현장 Windows 노트북 등): 공식 GitHub Release 단일 바이너리 다운로드
    asset = _detect_release_asset_name()
    url = f"{BANGDB_RELEASE_BASE}/{asset}"
    tmp_path = target.with_suffix(".part")
    logger.info("공식 BangDB v%s 바이너리 다운로드 중: %s", BANGDB_RELEASE_VERSION, url)
    urllib.request.urlretrieve(url, str(tmp_path))
    os.replace(tmp_path, target)
    if not is_win:
        target.chmod(0o755)
    logger.info("BangDB 바이너리 준비 완료: %s", target)
    return target


def _pick_port(preferred: int | None = None) -> int:
    if preferred is not None and preferred > 0:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", preferred))
                return preferred
            except OSError:
                pass
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class BangDBClient:
    """임베디드 BangDB 서버 프로세스 수명주기 관리 및 스레드 안전 HTTP/JSON SQL 클라이언트."""

    def __init__(
        self,
        db_path: str | Path,
        project_root: str | Path | None = None,
        preferred_port: int | None = None,
        enable_scheduled_backup: bool = False,
        cache_size: str = "64MB",
    ) -> None:
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.project_root = (
            Path(project_root).resolve()
            if project_root is not None
            else Path(__file__).resolve().parent.parent
        )
        self.preferred_port = preferred_port
        self.enable_scheduled_backup = enable_scheduled_backup
        self.cache_size = cache_size

        self._proc_lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._log_fh: Any = None
        self._closed = False
        self.port: int = 0
        self.base_url: str = ""
        self.version: str = ""
        self.restart_count: int = 0

        self._http = httpx.Client(
            timeout=httpx.Timeout(30.0, connect=5.0),
            limits=httpx.Limits(max_keepalive_connections=8, max_connections=16),
        )

        ext_url = os.environ.get("BANGDB_HTTP_URL", "").strip()
        if ext_url:
            self.base_url = ext_url.rstrip("/")
            self._wait_ready(timeout_sec=8.0)
        else:
            self._binary = ensure_bangdb_binary(self.project_root)
            self._start_daemon()

    def _start_daemon(self) -> None:
        with self._proc_lock:
            if self._closed:
                raise RuntimeError("BangDBClient is already closed")
            if self._proc is not None and self._proc.poll() is None:
                return

            self.port = _pick_port(self.preferred_port)
            self.base_url = f"http://127.0.0.1:{self.port}"
            log_path = self.db_path.parent / f"{self.db_path.name}.server.log"
            if self._log_fh is not None:
                try:
                    self._log_fh.close()
                except OSError:
                    pass
            # 파이프 버퍼 포화로 인한 장시간 구동 데드락을 막기 위해 파일 핸들로 stderr 기록
            self._log_fh = open(log_path, "ab")

            cmd = [
                str(self._binary),
                "-http",
                f"127.0.0.1:{self.port}",
                "-busy-timeout",
                "5s",
                "-query-timeout",
                "60s",
                "-cache-size",
                self.cache_size,
                "-history",
                "off",
                "-log-level",
                "warn",
            ]
            if self.enable_scheduled_backup:
                backup_dir = self.db_path.parent / "backups"
                backup_dir.mkdir(parents=True, exist_ok=True)
                cmd.extend(
                    [
                        "-backup-dir",
                        str(backup_dir),
                        "-backup-interval",
                        "6h",
                        "-backup-keep",
                        "28",
                    ]
                )
            cmd.append(str(self.db_path))

            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=self._log_fh,
                stderr=self._log_fh,
            )

        self._wait_ready(timeout_sec=10.0)
        logger.info(
            "BangDB v%s 엔진 구동 완료 (파일: %s, 웹콘솔/API: %s)",
            self.version,
            self.db_path.name,
            self.base_url,
        )

    def _wait_ready(self, timeout_sec: float = 10.0) -> None:
        deadline = time.monotonic() + timeout_sec
        last_err: Exception | None = None
        while time.monotonic() < deadline:
            if self._proc is not None and self._proc.poll() is not None:
                raise RuntimeError(
                    f"BangDB 서버 프로세스가 시작 직후 종료되었습니다 (exit={self._proc.returncode})"
                )
            try:
                resp = self._http.get(f"{self.base_url}/health")
                if resp.status_code == 200:
                    body = resp.json()
                    self.version = str(body.get("version", BANGDB_RELEASE_VERSION))
                    return
            except Exception as exc:
                last_err = exc
            time.sleep(0.04)
        raise RuntimeError(f"BangDB 서버 준비 대기 시간 초과 ({self.base_url}): {last_err}")

    def _ensure_daemon_alive(self) -> None:
        if self._closed or os.environ.get("BANGDB_HTTP_URL", "").strip():
            return
        if self._proc is None or self._proc.poll() is not None:
            self.restart_count += 1
            logger.warning("BangDB 프로세스 재기동 수행 (#%d, WAL 자동 복구)", self.restart_count)
            self._start_daemon()

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        self._ensure_daemon_alive()
        try:
            resp = self._http.post(f"{self.base_url}{path}", json=payload)
        except httpx.TransportError:
            self._ensure_daemon_alive()
            resp = self._http.post(f"{self.base_url}{path}", json=payload)

        if resp.status_code >= 400:
            try:
                err_obj = resp.json()
                msg = err_obj.get("error", resp.text)
            except Exception:
                msg = resp.text
            raise RuntimeError(f"BangDB SQL 오류 ({resp.status_code}): {msg}")
        return resp.json()

    def exec(self, sql: str, args: list[Any] | dict[str, Any] | None = None) -> dict[str, Any]:
        """DDL / INSERT / UPDATE / DELETE 문장(또는 다중 스크립트) 실행."""
        payload: dict[str, Any] = {"sql": sql}
        if args is not None:
            payload["args"] = args
        return self._post("/exec", payload)

    def batch(self, statements: list[tuple[str, list[Any] | dict[str, Any] | None]]) -> list[dict[str, Any]]:
        """여러 SQL 문장을 단일 원자적 BangDB 트랜잭션(/batch)으로 일괄 실행한다."""
        if not statements:
            return []
        req_stmts = []
        for sql, args in statements:
            item: dict[str, Any] = {"sql": sql}
            if args is not None:
                item["args"] = args
            req_stmts.append(item)
        res = self._post("/batch", {"statements": req_stmts})
        return list(res.get("results", []))

    def query(self, sql: str, args: list[Any] | dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """SELECT / EXPLAIN 질의 결과를 컬럼명 기반 dict 리스트로 반환한다."""
        payload: dict[str, Any] = {"sql": sql}
        if args is not None:
            payload["args"] = args
        data = self._post("/query", payload)
        cols: list[str] = data.get("columns") or []
        rows: list[list[Any]] = data.get("rows") or []
        return [dict(zip(cols, r)) for r in rows]

    def stats(self) -> dict[str, Any]:
        """BangDB 엔진 실시간 내부 통계(/stats: WAL 크기, 커밋 수, 캐시 적중 등) 조회."""
        try:
            self._ensure_daemon_alive()
            resp = self._http.get(f"{self.base_url}/stats")
            if resp.status_code == 200:
                return resp.json()
        except Exception:
            pass
        return {}

    def close(self) -> None:
        self._closed = True
        try:
            self._http.close()
        except Exception:
            pass
        with self._proc_lock:
            proc = self._proc
            self._proc = None
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2.0)
            if self._log_fh is not None:
                try:
                    self._log_fh.close()
                except OSError:
                    pass
                self._log_fh = None
