#!/usr/bin/env python3
"""순수 Android SDK 빌드 도구(aapt2 · javac · d8 · zipalign · apksigner) 기반 고속 APK 빌더.

외부 Maven 다운로드 없이 공식 BangDB Android AAR(bangdb-0.8.104.aar)와 Android SDK만으로
수 초 내에 서명·정렬·검증 완료된 `dist/IntersectionCounter-<ver>-android.apk`를 생성한다.
(Android Studio에서는 `android/` 폴더의 Gradle 프로젝트를 그대로 열 수 있다.)
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.version import parse_version_tuple, read_release_version  # noqa: E402

BANGDB_AAR_URL = "https://github.com/MinaryHub/BangDB/releases/download/v0.8.104/bangdb-0.8.104.aar"
PACKAGE_NAME = "io.github.minaryhub.intersectioncounter"


def _find_android_sdk() -> Path:
    for env_key in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        val = os.environ.get(env_key, "").strip()
        if val and Path(val).is_dir():
            return Path(val)
    for fallback in ("/opt/android-sdk", str(Path.home() / "Android" / "Sdk")):
        if Path(fallback).is_dir():
            return Path(fallback)
    raise SystemExit("Android SDK 경로(ANDROID_HOME)를 찾을 수 없습니다.")


def _latest_subdir(parent: Path) -> Path:
    dirs = [d for d in parent.iterdir() if d.is_dir()]
    if not dirs:
        raise SystemExit(f"디렉터리가 비어 있습니다: {parent}")

    def _ver_key(p: Path) -> tuple[int, ...]:
        nums = re.findall(r"\d+", p.name)
        return tuple(int(n) for n in nums) if nums else (0,)

    return sorted(dirs, key=_ver_key)[-1]


for _stream in (sys.stdout, sys.stderr):
    _reconf = getattr(_stream, "reconfigure", None)
    if callable(_reconf):
        try:
            _reconf(encoding="utf-8", errors="replace")
        except Exception:
            pass


def run(cmd: list[str], cwd: Path | None = None) -> None:
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=str(cwd) if cwd else None, check=True)


def ensure_bangdb_aar() -> Path:
    aar_path = ROOT / "android" / "app" / "libs" / "bangdb.aar"
    aar_path.parent.mkdir(parents=True, exist_ok=True)
    if not aar_path.is_file() or aar_path.stat().st_size < 100_000:
        print(f"[다운로드] BangDB Android AAR: {BANGDB_AAR_URL}", flush=True)
        urllib.request.urlretrieve(BANGDB_AAR_URL, str(aar_path))
    return aar_path


def main() -> int:
    ver = read_release_version(ROOT)
    nums = list(parse_version_tuple(ver))
    while len(nums) < 3:
        nums.append(0)
    ver_code = nums[0] * 1_000_000 + nums[1] * 1_000 + nums[2]

    sdk = _find_android_sdk()
    bt_dir = _latest_subdir(sdk / "build-tools")
    plat_dir = (
        (sdk / "platforms" / "android-35")
        if (sdk / "platforms" / "android-35").is_dir()
        else _latest_subdir(sdk / "platforms")
    )
    android_jar = plat_dir / "android.jar"
    aar_path = ensure_bangdb_aar()

    exe_suffix = ".exe" if os.name == "nt" else ""
    bat_suffix = ".bat" if os.name == "nt" else ""
    aapt2 = str(bt_dir / f"aapt2{exe_suffix}")
    zipalign = str(bt_dir / f"zipalign{exe_suffix}")
    d8 = str(bt_dir / f"d8{bat_suffix}")
    apksigner = str(bt_dir / f"apksigner{bat_suffix}")

    main_dir = ROOT / "android" / "app" / "src" / "main"
    dist_dir = ROOT / "dist"
    dist_dir.mkdir(parents=True, exist_ok=True)
    out_apk = dist_dir / f"IntersectionCounter-{ver}-android.apk"

    with tempfile.TemporaryDirectory(prefix="ic_apk_") as td:
        work = Path(td)
        aar_dir = work / "aar"
        gen_dir = work / "gen"
        cls_dir = work / "classes"
        dex_dir = work / "dex"
        for d in (aar_dir, gen_dir, cls_dir, dex_dir):
            d.mkdir(parents=True, exist_ok=True)

        with zipfile.ZipFile(aar_path) as zf:
            zf.extractall(aar_dir)

        manifest_text = (main_dir / "AndroidManifest.xml").read_text(encoding="utf-8")
        if 'package="' not in manifest_text:
            manifest_text = manifest_text.replace(
                "<manifest ", f'<manifest package="{PACKAGE_NAME}" ', 1
            )
        staged_manifest = work / "AndroidManifest.xml"
        staged_manifest.write_text(manifest_text, encoding="utf-8")

        res_zip = work / "res.zip"
        unsigned_apk = work / "unsigned.apk"
        run([aapt2, "compile", "--dir", str(main_dir / "res"), "-o", str(res_zip)])
        run(
            [
                aapt2,
                "link",
                "-I",
                str(android_jar),
                "--manifest",
                str(staged_manifest),
                "--java",
                str(gen_dir),
                "--min-sdk-version",
                "24",
                "--target-sdk-version",
                "35",
                "--version-code",
                str(ver_code),
                "--version-name",
                ver,
                "-A",
                str(main_dir / "assets"),
                "-o",
                str(unsigned_apk),
                str(res_zip),
            ]
        )

        java_sources = [str(p) for p in sorted(gen_dir.rglob("*.java"))] + [
            str(p) for p in sorted((main_dir / "java").rglob("*.java"))
        ]
        cp_sep = ";" if os.name == "nt" else ":"
        classpath = f"{android_jar}{cp_sep}{aar_dir / 'classes.jar'}"
        run(
            [
                "javac",
                "-encoding",
                "UTF-8",
                "--release",
                "17",
                "-cp",
                classpath,
                "-d",
                str(cls_dir),
                *java_sources,
            ]
        )

        compiled_classes = [str(p) for p in sorted(cls_dir.rglob("*.class"))]
        run(
            [
                d8,
                "--lib",
                str(android_jar),
                "--min-api",
                "24",
                "--output",
                str(dex_dir),
                *compiled_classes,
                str(aar_dir / "classes.jar"),
            ]
        )

        merged_apk = work / "merged.apk"
        shutil.copy2(unsigned_apk, merged_apk)
        with zipfile.ZipFile(merged_apk, "a") as zf:
            for dex_file in sorted(dex_dir.glob("classes*.dex")):
                zf.write(dex_file, dex_file.name, compress_type=zipfile.ZIP_DEFLATED)
            jni_dir = aar_dir / "jni"
            if jni_dir.is_dir():
                for so_file in sorted(jni_dir.rglob("*.so")):
                    rel_abi = so_file.relative_to(jni_dir).as_posix()
                    # 네이티브 라이브러리는 페이지 정렬 호환을 위해 비압축(ZIP_STORED) 저장
                    zf.write(so_file, f"lib/{rel_abi}", compress_type=zipfile.ZIP_STORED)

        aligned_apk = work / "aligned.apk"
        run([zipalign, "-f", "-p", "4", str(merged_apk), str(aligned_apk)])

        ks_path = os.environ.get("INTERSECTION_ANDROID_KEYSTORE", "").strip()
        ks_pass = os.environ.get("INTERSECTION_ANDROID_KEYSTORE_PASSWORD", "").strip()
        ks_alias = os.environ.get("INTERSECTION_ANDROID_KEY_ALIAS", "intersectioncounter").strip()
        if not ks_path or not Path(ks_path).is_file():
            ks_file = work / "release_temp.keystore"
            ks_pass = "android"
            ks_alias = "androiddebugkey"
            run(
                [
                    "keytool",
                    "-genkeypair",
                    "-keystore",
                    str(ks_file),
                    "-storepass",
                    ks_pass,
                    "-alias",
                    ks_alias,
                    "-keypass",
                    ks_pass,
                    "-keyalg",
                    "RSA",
                    "-keysize",
                    "2048",
                    "-validity",
                    "10000",
                    "-dname",
                    "CN=MinaryHub IntersectionCounter,O=MinaryHub,C=KR",
                ]
            )
            ks_path = str(ks_file)

        run(
            [
                apksigner,
                "sign",
                "--ks",
                ks_path,
                "--ks-key-alias",
                ks_alias,
                "--ks-pass",
                f"pass:{ks_pass}",
                "--out",
                str(out_apk),
                str(aligned_apk),
            ]
        )
        run([apksigner, "verify", "--verbose", str(out_apk)])

    print(f"[APK 생성 완료] {out_apk} ({out_apk.stat().st_size / 1e6:.1f} MB)", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
