#!/usr/bin/env python3
"""버전 관리 및 배포 패키지 생성 CLI 도구.

사용 예:
  python scripts/version_tool.py show
  python scripts/version_tool.py bump patch   # 1.1.0 -> 1.1.1 (VERSION & CHANGELOG.md 갱신)
  python scripts/version_tool.py bump minor   # 1.1.0 -> 1.2.0
  python scripts/version_tool.py bump major   # 1.1.0 -> 2.0.0
  python scripts/version_tool.py package      # dist/ 릴리스 압축본(.zip, .tar.gz) + SHA256SUMS 생성
"""

from __future__ import annotations

import argparse
from datetime import date
import hashlib
import json
from pathlib import Path
import sys
import tarfile
import zipfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.version import get_version_info, parse_version_tuple, read_release_version  # noqa: E402

EXCLUDE_TOP = {
    ".git",
    ".venv",
    "venv",
    "data",
    "bin",
    "vendor",
    "dist",
    "build",
    "artifacts",
    "release_out",
    ".pytest_cache",
    "__pycache__",
}
EXCLUDE_SUFFIXES = {".onnx", ".aar", ".jks", ".keystore", ".part", ".pyc", ".pyo"}


for _stream in (sys.stdout, sys.stderr):
    _reconf = getattr(_stream, "reconfigure", None)
    if callable(_reconf):
        try:
            _reconf(encoding="utf-8", errors="replace")
        except Exception:
            pass


def cmd_show() -> None:
    print(json.dumps(get_version_info(), ensure_ascii=False, indent=2))


def cmd_bump(part: str, custom_note: str) -> str:
    curr = read_release_version()
    nums = list(parse_version_tuple(curr))
    while len(nums) < 3:
        nums.append(0)
    major, minor, patch = nums[0], nums[1], nums[2]

    if part == "major":
        major, minor, patch = major + 1, 0, 0
    elif part == "minor":
        minor, patch = minor + 1, 0
    elif part == "patch":
        patch += 1
    else:
        # 직접 버전 지정 (예: set 1.2.3)
        parsed = parse_version_tuple(part)
        if len(parsed) < 2:
            raise SystemExit(f"올바르지 않은 버전 형식입니다: {part}")
        major = parsed[0]
        minor = parsed[1]
        patch = parsed[2] if len(parsed) >= 3 else 0

    new_ver = f"{major}.{minor}.{patch}"
    (ROOT / "VERSION").write_text(f"{new_ver}\n", encoding="utf-8")

    changelog = ROOT / "CHANGELOG.md"
    today = date.today().isoformat()
    note_line = custom_note or "안정성 개선 및 기능 업데이트."
    entry = f"## [{new_ver}] - {today}\n\n### 변경됨 (Changed)\n- {note_line}\n\n"

    if changelog.is_file():
        old_text = changelog.read_text(encoding="utf-8")
        marker = "\n## ["
        idx = old_text.find(marker)
        if idx >= 0:
            updated = old_text[: idx + 1] + entry + old_text[idx + 1 :]
        else:
            updated = old_text.rstrip() + "\n\n" + entry
        changelog.write_text(updated, encoding="utf-8")
    else:
        changelog.write_text(f"# Changelog\n\n{entry}", encoding="utf-8")

    print(f"버전이 {curr} -> {new_ver} 으로 업데이트되었습니다.")
    return new_ver


def _iter_release_files() -> list[Path]:
    files: list[Path] = []
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(ROOT)
        if rel.parts[0] in EXCLUDE_TOP:
            continue
        if any(part == "__pycache__" for part in rel.parts):
            continue
        if path.suffix.lower() in EXCLUDE_SUFFIXES:
            continue
        files.append(path)
    return files


def cmd_package() -> None:
    ver = read_release_version()
    dist_dir = ROOT / "dist"
    dist_dir.mkdir(parents=True, exist_ok=True)

    prefix = f"intersection-counter-{ver}"
    zip_path = dist_dir / f"{prefix}.zip"
    tar_path = dist_dir / f"{prefix}.tar.gz"
    files = _iter_release_files()

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for f in files:
            arcname = f"{prefix}/{f.relative_to(ROOT).as_posix()}"
            zf.write(f, arcname)

    with tarfile.open(tar_path, "w:gz") as tf:
        for f in files:
            arcname = f"{prefix}/{f.relative_to(ROOT).as_posix()}"
            tf.add(f, arcname=arcname)

    sums_lines: list[str] = []
    for artifact in (zip_path, tar_path):
        digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
        sums_lines.append(f"{digest}  {artifact.name}")

    sums_path = dist_dir / "SHA256SUMS"
    sums_path.write_text("\n".join(sums_lines) + "\n", encoding="utf-8")
    print(f"패키징 완료:\n  - {zip_path}\n  - {tar_path}\n  - {sums_path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="교차로 차량 카운팅 시스템 버전 및 릴리스 관리 도구")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("show", help="현재 버전 및 Git 빌드 정보 출력")

    p_bump = sub.add_parser("bump", help="버전 올리기 (major / minor / patch 또는 직접 버전)")
    p_bump.add_argument("part", help="major | minor | patch 또는 1.2.3 형식 버전")
    p_bump.add_argument("--note", default="", help="CHANGELOG.md에 기록할 한 줄 요약")

    sub.add_parser("package", help="릴리스 배포용 .zip / .tar.gz 및 SHA256SUMS 생성")

    args = parser.parse_args()
    if args.cmd == "show":
        cmd_show()
    elif args.cmd == "bump":
        cmd_bump(args.part, args.note)
    elif args.cmd == "package":
        cmd_package()


if __name__ == "__main__":
    main()
