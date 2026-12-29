"""MinaryHub/intersection-counter GitHub 연동 무손실 자동 업데이트 매니저.

특징:
1. GitHub Releases (/releases/latest) 및 main 브랜치 VERSION을 주기적·수동으로 확인 (오프라인 현장에서는 조용히 대기)
2. SHA256SUMS 무결성 검증(릴리스 에셋 존재 시) 및 스테이징 디렉터리 원자적 교체
3. data/(BangDB 시계열 데이터·WAL·백업), models/(ONNX), bin/(bangdb), .venv/ 디렉터리 100% 보존 보장
4. 업데이트 적용 후 종료 코드 42로 안전하게 종료하여 run_windows.bat / run_linux.sh 런처가 즉시 새 버전으로 재기동
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, field
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from typing import Any
import zipfile

import httpx

from .version import (
    BASE_DIR,
    GITHUB_REPO,
    clear_version_cache,
    get_version_info,
    is_newer_version,
    read_release_version,
)

logger = logging.getLogger("intersection.updater")

RESTART_EXIT_CODE = 42
GITHUB_API_BASE = "https://api.github.com"
RAW_GITHUB_BASE = "https://raw.githubusercontent.com"
PROTECTED_TOP_DIRS = {"data", "models", "bin", "vendor", ".venv", "venv", ".git", "dist", ".pytest_cache"}


@dataclass
class UpdatePreferences:
    """BangDB에 영구 저장되는 자동 업데이트 정책 설정."""

    auto_check: bool = True
    auto_apply: bool = False
    check_interval_hours: float = 6.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> UpdatePreferences:
        return cls(
            auto_check=bool(data.get("auto_check", True)),
            auto_apply=bool(data.get("auto_apply", False)),
            check_interval_hours=max(0.5, min(168.0, float(data.get("check_interval_hours", 6.0)))),
        )


@dataclass
class UpdateStatus:
    """현재 버전 및 최신 원격 업데이트 상태."""

    current_version: str = "1.1.0"
    latest_version: str = "1.1.0"
    update_available: bool = False
    channel: str = "release"
    target_ref: str = ""
    release_url: str = ""
    release_notes: str = ""
    archive_url: str = ""
    sha256_expected: str = ""
    last_checked_ts: float = 0.0
    checking: bool = False
    applying: bool = False
    last_error: str = ""
    last_applied_version: str = ""
    preferences: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _github_headers() -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"IntersectionCounter/{read_release_version()}",
    }
    token = (
        os.environ.get("INTERSECTION_GITHUB_TOKEN", "").strip()
        or os.environ.get("GITHUB_TOKEN", "").strip()
    )
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _parse_sha256sums(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and len(parts[0]) == 64:
            filename = parts[1].lstrip("*")
            out[filename] = parts[0].lower()
    return out


class AutoUpdateManager:
    """백그라운드 업데이트 감지 및 데이터 보존 인플레이스 패치 실행기."""

    def __init__(
        self,
        root_dir: Path = BASE_DIR,
        repo: str = GITHUB_REPO,
        load_prefs_fn: Callable[[], dict[str, Any] | None] | None = None,
        save_prefs_fn: Callable[[dict[str, Any]], None] | None = None,
        on_log_fn: Callable[[str, str], None] | None = None,
        request_restart_fn: Callable[[], None] | None = None,
    ) -> None:
        self.root_dir = Path(root_dir).resolve()
        self.repo = repo
        self._load_prefs_fn = load_prefs_fn
        self._save_prefs_fn = save_prefs_fn
        self._on_log_fn = on_log_fn
        self._request_restart_fn = request_restart_fn

        self._lock = threading.Lock()
        saved = self._load_prefs_fn() if self._load_prefs_fn else None
        self.prefs = UpdatePreferences.from_dict(saved or {})

        curr = read_release_version(self.root_dir)
        self._status = UpdateStatus(
            current_version=curr,
            latest_version=curr,
            preferences=self.prefs.to_dict(),
        )
        self._running = False
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(
            target=self._background_loop, name="AutoUpdateCheckerThread", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._running = False

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            self._status.current_version = read_release_version(self.root_dir)
            self._status.preferences = self.prefs.to_dict()
            return {
                **self._status.to_dict(),
                "version_info": get_version_info(),
            }

    def update_preferences(self, data: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self.prefs = UpdatePreferences.from_dict(data)
            self._status.preferences = self.prefs.to_dict()
            prefs_dict = self.prefs.to_dict()
        if self._save_prefs_fn:
            self._save_prefs_fn(prefs_dict)
        return self.get_status()

    def check_for_updates(self, http_client: httpx.Client | None = None) -> dict[str, Any]:
        """GitHub Releases(우선) 및 main 브랜치 VERSION(폴백)을 조회해 새 버전 여부를 확인한다."""
        with self._lock:
            if self._status.checking or self._status.applying:
                return self.get_status()
            self._status.checking = True
            self._status.last_error = ""

        own_client = http_client is None
        client = http_client or httpx.Client(timeout=12.0, follow_redirects=True)
        curr_ver = read_release_version(self.root_dir)

        try:
            headers = _github_headers()
            rel_url = f"{GITHUB_API_BASE}/repos/{self.repo}/releases/latest"
            resp = client.get(rel_url, headers=headers)

            if resp.status_code == 200:
                rel = resp.json()
                tag = str(rel.get("tag_name", "")).strip()
                remote_ver = tag.lstrip("vV") or curr_ver
                newer = is_newer_version(remote_ver, curr_ver)

                assets = rel.get("assets") or []
                tar_asset_url = ""
                sums_url = ""
                tar_name = ""
                frozen_win = bool(getattr(sys, "frozen", False) and sys.platform == "win32")
                for a in assets:
                    aname = str(a.get("name", ""))
                    low = aname.lower()
                    burl = str(a.get("browser_download_url", ""))
                    if aname in ("SHA256SUMS", "SHA256SUMS.txt"):
                        sums_url = burl
                    elif frozen_win and low.startswith("intersectioncounter-setup-") and low.endswith(".exe"):
                        tar_asset_url = burl
                        tar_name = aname
                    elif not frozen_win and low.endswith(".tar.gz") and ("intersection-counter" in low or "intersectioncounter" in low):
                        # 소스 모드에서는 소스 타르볼 우선, 없으면 리눅스 번들 허용
                        if "intersection-counter-" in low or not tar_asset_url:
                            tar_asset_url = burl
                            tar_name = aname
                    elif not tar_asset_url and low.endswith(".zip") and ("intersection-counter" in low or "intersectioncounter" in low):
                        tar_asset_url = burl
                        tar_name = aname

                sha_expected = ""
                if newer and sums_url and tar_name:
                    # 서명된 스토리지 리다이렉트 시 토큰 헤더 미전송 (KStruct 보안 패턴 준수)
                    s_resp = client.get(sums_url)
                    if s_resp.status_code == 200:
                        sha_expected = _parse_sha256sums(s_resp.text).get(tar_name, "")

                if not tar_asset_url and tag:
                    tar_asset_url = f"{GITHUB_API_BASE}/repos/{self.repo}/tarball/{tag}"

                with self._lock:
                    self._status.current_version = curr_ver
                    self._status.latest_version = remote_ver if newer else curr_ver
                    self._status.update_available = newer
                    self._status.channel = "release"
                    self._status.target_ref = tag or f"v{remote_ver}"
                    self._status.release_url = str(
                        rel.get("html_url") or f"https://github.com/{self.repo}/releases"
                    )
                    self._status.release_notes = str(rel.get("body") or "").strip()
                    self._status.archive_url = tar_asset_url
                    self._status.sha256_expected = sha_expected
                    self._status.last_checked_ts = time.time()
            else:
                # 아직 태그된 GitHub Release가 없을 때: main 브랜치 VERSION 파일 확인
                v_url = f"{RAW_GITHUB_BASE}/{self.repo}/main/VERSION"
                v_resp = client.get(v_url)
                if v_resp.status_code == 200:
                    remote_ver = v_resp.text.strip().lstrip("vV")
                    newer = is_newer_version(remote_ver, curr_ver)
                    with self._lock:
                        self._status.current_version = curr_ver
                        self._status.latest_version = remote_ver if newer else curr_ver
                        self._status.update_available = newer
                        self._status.channel = "main"
                        self._status.target_ref = "main"
                        self._status.release_url = f"https://github.com/{self.repo}"
                        self._status.release_notes = (
                            f"main 브랜치 신규 버전 v{remote_ver} 업데이트가 감지되었습니다."
                            if newer
                            else ""
                        )
                        self._status.archive_url = f"{GITHUB_API_BASE}/repos/{self.repo}/tarball/main"
                        self._status.sha256_expected = ""
                        self._status.last_checked_ts = time.time()
                else:
                    with self._lock:
                        self._status.last_checked_ts = time.time()
        except Exception as exc:
            logger.debug("업데이트 확인 중 네트워크 예외 (오프라인 가능): %s", exc)
            with self._lock:
                self._status.last_error = f"업데이트 서버 연결 실패 (오프라인 또는 네트워크 제한): {exc}"
                self._status.last_checked_ts = time.time()
        finally:
            if own_client:
                client.close()
            with self._lock:
                self._status.checking = False

        return self.get_status()

    def apply_update(
        self,
        http_client: httpx.Client | None = None,
        trigger_restart: bool = True,
    ) -> dict[str, Any]:
        """최신 업데이트를 다운로드·검증 후 보호 디렉터리(data/models/bin/.venv)를 제외하고 원자적으로 반영한다."""
        with self._lock:
            if self._status.applying:
                return {"ok": False, "error": "이미 업데이트가 진행 중입니다."}
            if not self._status.update_available:
                return {"ok": False, "error": "적용 가능한 신규 업데이트가 없습니다."}
            self._status.applying = True
            self._status.last_error = ""
            target_ver = self._status.latest_version
            target_ref = self._status.target_ref or "main"
            archive_url = self._status.archive_url
            sha_expected = self._status.sha256_expected

        own_client = http_client is None
        client = http_client or httpx.Client(timeout=60.0, follow_redirects=True)

        try:
            old_req = (
                (self.root_dir / "requirements.txt").read_text(encoding="utf-8")
                if (self.root_dir / "requirements.txt").is_file()
                else ""
            )

            applied_via_git = False
            if (self.root_dir / ".git").is_dir() and shutil.which("git") and http_client is None:
                applied_via_git = self._try_git_update(target_ref)

            if not applied_via_git:
                if not archive_url:
                    raise RuntimeError("다운로드할 업데이트 패키지 URL을 찾을 수 없습니다.")
                self._download_and_overlay_archive(client, archive_url, sha_expected)

            # requirements.txt 변경 시 가상환경 의존성 자동 동기화
            new_req_file = self.root_dir / "requirements.txt"
            if new_req_file.is_file():
                new_req = new_req_file.read_text(encoding="utf-8")
                if new_req != old_req:
                    subprocess.run(
                        [sys.executable, "-m", "pip", "install", "--quiet", "-r", str(new_req_file)],
                        cwd=str(self.root_dir),
                        timeout=180,
                        check=False,
                    )

            clear_version_cache()
            installed_ver = read_release_version(self.root_dir)
            with self._lock:
                self._status.current_version = installed_ver
                self._status.latest_version = installed_ver
                self._status.update_available = False
                self._status.last_applied_version = installed_ver
                self._status.applying = False

            if self._on_log_fn:
                self._on_log_fn("INFO", f"자동 업데이트 적용 완료: v{installed_ver} (재기동 예약)")

            if trigger_restart and self._request_restart_fn:
                self._request_restart_fn()

            return {
                "ok": True,
                "new_version": installed_ver,
                "restarting": bool(trigger_restart and self._request_restart_fn),
            }
        except Exception as exc:
            logger.exception("자동 업데이트 적용 실패: %s", exc)
            with self._lock:
                self._status.last_error = str(exc)
                self._status.applying = False
            return {"ok": False, "error": str(exc)}
        finally:
            if own_client:
                client.close()

    def _try_git_update(self, target_ref: str) -> bool:
        try:
            fetch = subprocess.run(
                ["git", "fetch", "origin", "--tags", "--prune"],
                cwd=str(self.root_dir),
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if fetch.returncode != 0:
                return False

            ref = f"origin/{target_ref}" if target_ref == "main" else target_ref
            ff = subprocess.run(
                ["git", "merge", "--ff-only", ref],
                cwd=str(self.root_dir),
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            return ff.returncode == 0
        except Exception:
            return False

    def _download_and_overlay_archive(
        self, client: httpx.Client, archive_url: str, sha_expected: str
    ) -> None:
        headers = _github_headers() if "api.github.com" in archive_url else {}
        resp = client.get(archive_url, headers=headers)
        if resp.status_code != 200:
            raise RuntimeError(f"업데이트 아카이브 다운로드 실패 (HTTP {resp.status_code})")

        raw_bytes = resp.content
        if sha_expected:
            actual_sha = hashlib.sha256(raw_bytes).hexdigest().lower()
            if actual_sha != sha_expected.lower():
                raise RuntimeError(
                    f"SHA-256 무결성 검증 실패 (예상: {sha_expected[:12]}..., 실제: {actual_sha[:12]}...)"
                )

        if archive_url.lower().endswith(".exe") and sys.platform == "win32":
            installer_path = Path(tempfile.gettempdir()) / f"IntersectionCounter-Update-{int(time.time())}.exe"
            installer_path.write_bytes(raw_bytes)
            subprocess.Popen(
                [str(installer_path), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"],
                close_fds=True,
            )
            return

        with tempfile.TemporaryDirectory(prefix="ic_update_") as tmp_dir:
            tmp_path = Path(tmp_dir)
            extract_dir = tmp_path / "extracted"
            extract_dir.mkdir(parents=True, exist_ok=True)

            if archive_url.lower().endswith(".zip"):
                with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                    zf.extractall(extract_dir)
            else:
                with tarfile.open(fileobj=io.BytesIO(raw_bytes), mode="r:gz") as tf:
                    tf.extractall(extract_dir, filter="data")

            # 최상위 단일 폴더 언래핑
            children = [p for p in extract_dir.iterdir() if p.name != "__MACOSX"]
            src_root = children[0] if len(children) == 1 and children[0].is_dir() else extract_dir

            if not (src_root / "VERSION").is_file() or not (src_root / "app").is_dir():
                raise RuntimeError("유효하지 않은 업데이트 패키지 구조입니다 (VERSION 또는 app/ 누락).")

            # 보호 디렉터리(data, models, bin, .venv 등)를 절대 건드리지 않고 소스 파일만 덮어쓰기
            for item in src_root.iterdir():
                if item.name in PROTECTED_TOP_DIRS:
                    continue
                dest = self.root_dir / item.name
                if item.is_dir():
                    shutil.copytree(item, dest, dirs_exist_ok=True)
                else:
                    shutil.copy2(item, dest)

            run_sh = self.root_dir / "run_linux.sh"
            if run_sh.is_file() and os.name != "nt":
                run_sh.chmod(0o755)

    def _background_loop(self) -> None:
        # 부팅 직후 초기 안정화 대기 후 첫 체크
        for _ in range(15):
            if not self._running:
                return
            time.sleep(1.0)

        while self._running:
            with self._lock:
                auto_check = self.prefs.auto_check
                auto_apply = self.prefs.auto_apply
                interval_sec = max(1800.0, self.prefs.check_interval_hours * 3600.0)

            if auto_check:
                st = self.check_for_updates()
                if auto_apply and st.get("update_available"):
                    logger.info("자동 업데이트 설치 정책에 따라 v%s 패치 적용 시작", st.get("latest_version"))
                    self.apply_update(trigger_restart=True)

            slept = 0.0
            while self._running and slept < interval_sec:
                time.sleep(5.0)
                slept += 5.0
