"""소스 실행 및 PyInstaller 독립 실행 파일(Frozen) 환경별 경로 해석 유틸리티.

Windows `C:\\Program Files\\IntersectionCounter` 등 읽기 전용 경로에 설치되더라도
BangDB 데이터베이스, 백업, 업로드 영상, 추가 다운로드 모델은 사용자 쓰기 가능 경로에 안전하게 보관한다.
"""

from __future__ import annotations

import os
from pathlib import Path
import sys


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def get_resource_root() -> Path:
    """번들된 정적 리소스(static/, VERSION, 기본 bin/bangdb, 기본 models/yolov8n.onnx) 루트 경로."""
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass).resolve()
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_writable_root() -> Path:
    """런타임 쓰기 가능 데이터(data/, 추가 models/, bin/) 루트 경로."""
    env_override = os.environ.get("INTERSECTION_HOME", "").strip()
    if env_override:
        p = Path(env_override).resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p

    if not is_frozen():
        return Path(__file__).resolve().parent.parent

    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
        p = base / "IntersectionCounter"
    elif sys.platform == "darwin":
        p = Path.home() / "Library" / "Application Support" / "IntersectionCounter"
    else:
        xdg = os.environ.get("XDG_DATA_HOME", "").strip()
        base = Path(xdg) if xdg else (Path.home() / ".local" / "share")
        p = base / "IntersectionCounter"

    p.mkdir(parents=True, exist_ok=True)
    return p
