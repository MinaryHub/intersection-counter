# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 빌드 스펙 (Windows / Linux 공통 1-폴더 고속 부팅 패키지)."""

from pathlib import Path
import sys
from PyInstaller.utils.hooks import collect_dynamic_libs, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
is_win = sys.platform == "win32"

datas = [
    (str(ROOT / "VERSION"), "."),
    (str(ROOT / "CHANGELOG.md"), "."),
    (str(ROOT / "README.md"), "."),
    (str(ROOT / "static"), "static"),
    (str(ROOT / "assets"), "assets"),
]

# 사전 번들된 BangDB 바이너리 및 기본 YOLOv8n ONNX 가중치 포함
bang_bin = ROOT / "bin" / ("bangdb.exe" if is_win else "bangdb")
if bang_bin.is_file():
    datas.append((str(bang_bin), "bin"))

yolo_n = ROOT / "models" / "yolov8n.onnx"
if yolo_n.is_file():
    datas.append((str(yolo_n), "models"))

binaries = []
binaries += collect_dynamic_libs("onnxruntime")

hiddenimports = [
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "multipart",
    "python_multipart",
]
hiddenimports += collect_submodules("onnxruntime")

a = Analysis(
    [str(ROOT / "app" / "launcher.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "PyQt5", "PyQt6", "PySide6", "IPython", "pytest"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="IntersectionCounter",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    icon=str(ROOT / "assets" / "app.ico") if is_win else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="IntersectionCounter",
)
