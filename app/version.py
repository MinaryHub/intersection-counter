"""애플리케이션 단일 버전 진실 공급원(SSOT) 및 Git 빌드 메타데이터 모듈."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import re
import subprocess
from typing import Any

from .paths import get_resource_root

GITHUB_REPO = "MinaryHub/intersection-counter"
BASE_DIR = get_resource_root()
VERSION_FILE = BASE_DIR / "VERSION"


def read_release_version(root_dir: Path | None = None) -> str:
    """루트 VERSION 파일에서 시맨틱 버전 문자열(예: '1.1.0')을 읽는다."""
    vfile = (Path(root_dir) / "VERSION") if root_dir is not None else VERSION_FILE
    if vfile.is_file():
        raw = vfile.read_text(encoding="utf-8").strip()
        if raw:
            return raw.lstrip("vV")
    return "1.0.0"


def parse_version_tuple(text: str) -> tuple[int, ...]:
    """'v1.2.3', '1.2.3-dirty' -> (1, 2, 3) 정수 튜플로 변환한다."""
    match = re.match(r"\s*v?(\d+(?:\.\d+)*)", text or "")
    if not match:
        return (0, 0, 0)
    return tuple(int(part) for part in match.group(1).split("."))


def is_newer_version(candidate: str, current: str | None = None) -> bool:
    """candidate 버전이 current 버전보다 상위 버전인지 비교한다."""
    curr = current if current is not None else read_release_version()
    a = parse_version_tuple(candidate)
    b = parse_version_tuple(curr)
    width = max(len(a), len(b))
    return (a + (0,) * (width - len(a))) > (b + (0,) * (width - len(b)))


@lru_cache(maxsize=1)
def get_git_metadata() -> dict[str, Any]:
    """현재 실행 디렉터리의 Git 커밋 해시, 커밋 수, 브랜치 정보를 조회한다."""
    git_dir = BASE_DIR / ".git"
    if not git_dir.exists():
        return {"is_git": False, "commit": "", "build_number": 0, "branch": ""}

    def _git(*args: str) -> str:
        try:
            res = subprocess.run(
                ["git", *args],
                cwd=str(BASE_DIR),
                capture_output=True,
                text=True,
                timeout=3.0,
                check=False,
            )
            return res.stdout.strip() if res.returncode == 0 else ""
        except Exception:
            return ""

    commit = _git("rev-parse", "--short", "HEAD")
    count_str = _git("rev-list", "--count", "HEAD")
    branch = _git("rev-parse", "--abbrev-ref", "HEAD")
    build_num = int(count_str) if count_str.isdigit() else 0
    return {
        "is_git": bool(commit),
        "commit": commit,
        "build_number": build_num,
        "branch": branch,
    }


def clear_version_cache() -> None:
    get_git_metadata.cache_clear()


def get_version_info() -> dict[str, Any]:
    """현재 버전, 빌드 번호, Git 커밋 정보를 포함한 표준 버전 사전을 반환한다."""
    ver = read_release_version()
    git_meta = get_git_metadata()
    commit = git_meta["commit"]
    build_num = git_meta["build_number"]
    display = f"v{ver}" + (f" ({commit})" if commit else "")
    return {
        "version": ver,
        "tag": f"v{ver}",
        "display_version": display,
        "repository": GITHUB_REPO,
        "repository_url": f"https://github.com/{GITHUB_REPO}",
        **git_meta,
        "build_number": build_num,
    }
