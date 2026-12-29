#!/usr/bin/env python3
"""Windows · Linux 독립 실행 패키지 빌더 (PyInstaller + BangDB + YOLOv8n ONNX 번들 + 자가 진단).

산출물:
  - Windows: dist/IntersectionCounter-Setup-<ver>.exe (Inno Setup 설치 시) 및 dist/IntersectionCounter-<ver>-windows-x86_64.zip
  - Linux:   dist/IntersectionCounter-<ver>-linux-<arch>.tar.gz
  - 공통:    dist/SHA256SUMS.txt
"""

from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.bangdb_client import ensure_bangdb_binary  # noqa: E402
from app.detector import MODEL_URLS  # noqa: E402
from app.version import read_release_version  # noqa: E402


for _stream in (sys.stdout, sys.stderr):
    _reconf = getattr(_stream, "reconfigure", None)
    if callable(_reconf):
        try:
            _reconf(encoding="utf-8", errors="replace")
        except Exception:
            pass


def run(*cmd: str, cwd: Path = ROOT) -> None:
    print("+", " ".join(cmd), flush=True)
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    subprocess.run(list(cmd), cwd=str(cwd), env=env, check=True)


def prepare_bundled_assets() -> None:
    """오프라인 PC에서도 설치 즉시 동작하도록 현재 OS용 BangDB 단일 바이너리와 기본 YOLOv8n 모델을 준비한다."""
    bang_bin = ensure_bangdb_binary(ROOT)
    print(f"[준비 완료] BangDB 바이너리: {bang_bin}", flush=True)

    models_dir = ROOT / "models"
    models_dir.mkdir(parents=True, exist_ok=True)
    yolo_n = models_dir / "yolov8n.onnx"
    if not yolo_n.is_file() or yolo_n.stat().st_size < 1_000_000:
        url = MODEL_URLS["yolov8n.onnx"]
        print(f"[다운로드] 기본 원거리 검출 모델: {url}", flush=True)
        urllib.request.urlretrieve(url, str(yolo_n))
    print(f"[준비 완료] ONNX 모델: {yolo_n} ({yolo_n.stat().st_size / 1e6:.1f} MB)", flush=True)


def frozen_binary() -> Path:
    if sys.platform == "win32":
        return ROOT / "dist" / "IntersectionCounter" / "IntersectionCounter.exe"
    return ROOT / "dist" / "IntersectionCounter" / "IntersectionCounter"


def write_checksums(files: list[Path]) -> Path | None:
    valid = [f for f in files if f.is_file()]
    if not valid:
        return None
    out = ROOT / "dist" / "SHA256SUMS.txt"
    lines = [f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}" for f in sorted(valid)]
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def package_platform_archives(version: str) -> list[Path]:
    dist = ROOT / "dist"
    bundle_dir = dist / "IntersectionCounter"
    made: list[Path] = []

    if sys.platform == "win32":
        # 1) 포터블 ZIP 패키지 (무설치 현장 노트북 USB 복사용)
        zip_out = dist / f"IntersectionCounter-{version}-windows-x86_64.zip"
        with zipfile.ZipFile(zip_out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in sorted(bundle_dir.rglob("*")):
                if item.is_file():
                    arc = f"IntersectionCounter/{item.relative_to(bundle_dir).as_posix()}"
                    zf.write(item, arc)
        made.append(zip_out)

        # 2) Inno Setup 설치 파일 (.exe) — ISCC가 한글 문자열을 UTF-8로 파싱하도록 UTF-8 BOM 보장
        iscc = shutil.which("iscc") or r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
        if Path(iscc).is_file():
            iss_path = ROOT / "packaging" / "windows" / "intersection_counter.iss"
            raw_iss = iss_path.read_bytes()
            if not raw_iss.startswith(b"\xef\xbb\xbf"):
                iss_path.write_bytes(b"\xef\xbb\xbf" + raw_iss)
            run(
                str(iscc),
                f"/DAppVersion={version}",
                str(iss_path),
            )
            setup_exe = dist / f"IntersectionCounter-Setup-{version}.exe"
            if setup_exe.is_file():
                made.append(setup_exe)
        else:
            print("참고: Inno Setup(iscc) 미설치로 포터블 ZIP만 생성되었습니다.", file=sys.stderr)
        return made

    arch = platform.machine().lower()
    if arch == "amd64":
        arch = "x86_64"
    tar_out = dist / f"IntersectionCounter-{version}-linux-{arch}.tar.gz"
    run("tar", "-C", str(dist), "-czf", str(tar_out), "IntersectionCounter")
    made.append(tar_out)
    return made


def main() -> int:
    parser = argparse.ArgumentParser(description="IntersectionCounter 독립 실행 패키지 빌더")
    parser.add_argument("--no-selftest", action="store_true", help="빌드 후 자가 진단 생략")
    parser.add_argument("--no-package", action="store_true", help="압축/인스톨러 생성 생략")
    args = parser.parse_args()

    version = read_release_version(ROOT)
    print(f"=== IntersectionCounter v{version} 패키징 시작 ({sys.platform}) ===", flush=True)

    prepare_bundled_assets()

    run(
        sys.executable,
        "-m",
        "PyInstaller",
        str(ROOT / "packaging" / "intersection_counter.spec"),
        "--noconfirm",
        "--clean",
        "--log-level",
        "WARN",
    )

    binary = frozen_binary()
    if not binary.is_file():
        raise SystemExit(f"패키징된 실행 파일을 찾을 수 없습니다: {binary}")

    if not args.no_selftest:
        run(str(binary), "--version")
        run(str(binary), "--selftest")

    if not args.no_package:
        made = package_platform_archives(version)
        for f in made:
            print(f"[생성 완료] {f} ({f.stat().st_size / 1e6:.1f} MB)", flush=True)
        sums = write_checksums(made)
        if sums:
            print(f"[체크섬] {sums}", flush=True)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
