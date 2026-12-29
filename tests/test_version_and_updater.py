"""버전 관리(VERSION/semver) 및 GitHub 무손실 자동 업데이트(SHA-256 검증·데이터 보존) 단위 테스트."""

from __future__ import annotations

import hashlib
import io
from pathlib import Path
import tarfile

import httpx

from app.updater import AutoUpdateManager
from app.version import get_version_info, is_newer_version, parse_version_tuple, read_release_version


def test_version_parsing_and_comparison() -> None:
    assert parse_version_tuple("v1.1.0") == (1, 1, 0)
    assert parse_version_tuple("1.2.3-dirty") == (1, 2, 3)
    assert is_newer_version("v1.2.0", "1.1.0") is True
    assert is_newer_version("1.1.0", "1.1.0") is False
    assert is_newer_version("1.0.9", "1.1.0") is False

    info = get_version_info()
    assert info["version"] == read_release_version()
    assert info["repository"] == "MinaryHub/intersection-counter"


def _make_release_tarball(version_str: str) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        files = {
            f"intersection-counter-{version_str}/VERSION": f"{version_str}\n".encode(),
            f"intersection-counter-{version_str}/app/marker.py": f'MARKER = "{version_str}"\n'.encode(),
            f"intersection-counter-{version_str}/data/should_not_overwrite.txt": b"BAD",
        }
        for name, content in files.items():
            ti = tarfile.TarInfo(name=name)
            ti.size = len(content)
            tf.addfile(ti, io.BytesIO(content))
    return buf.getvalue()


def test_auto_updater_check_sha256_and_data_preservation(tmp_path: Path) -> None:
    # 임시 설치 루트 구성 (보호 대상인 data/ 와 models/ 파일 생성)
    (tmp_path / "VERSION").write_text("1.1.0\n", encoding="utf-8")
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "main.py").write_text("# existing\n", encoding="utf-8")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "traffic_counts.bangdb").write_bytes(b"PRECIOUS_BANGDB_DATA")
    (tmp_path / "data" / "should_not_overwrite.txt").write_text("KEEP_ME", encoding="utf-8")

    tar_bytes = _make_release_tarball("1.2.0")
    tar_sha = hashlib.sha256(tar_bytes).hexdigest()
    asset_name = "intersection-counter-1.2.0.tar.gz"

    def mock_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/releases/latest"):
            return httpx.Response(
                200,
                json={
                    "tag_name": "v1.2.0",
                    "html_url": "https://github.com/MinaryHub/intersection-counter/releases/tag/v1.2.0",
                    "body": "자동 업데이트 통합 검증 릴리스",
                    "assets": [
                        {
                            "name": asset_name,
                            "browser_download_url": f"https://downloads.example.com/{asset_name}",
                        },
                        {
                            "name": "SHA256SUMS",
                            "browser_download_url": "https://downloads.example.com/SHA256SUMS",
                        },
                    ],
                },
            )
        if url.endswith("/SHA256SUMS"):
            return httpx.Response(200, text=f"{tar_sha}  {asset_name}\n")
        if url.endswith(f"/{asset_name}"):
            return httpx.Response(200, content=tar_bytes)
        return httpx.Response(404)

    mock_client = httpx.Client(transport=httpx.MockTransport(mock_handler))
    restarted = {"called": False}
    mgr = AutoUpdateManager(
        root_dir=tmp_path,
        request_restart_fn=lambda: restarted.__setitem__("called", True),
    )

    st = mgr.check_for_updates(http_client=mock_client)
    assert st["update_available"] is True
    assert st["latest_version"] == "1.2.0"
    assert st["sha256_expected"] == tar_sha

    res = mgr.apply_update(http_client=mock_client, trigger_restart=True)
    assert res["ok"] is True
    assert res["new_version"] == "1.2.0"
    assert restarted["called"] is True

    # 소스 파일은 새 버전으로 패치되고, data/ 폴더 내 BangDB 파일은 100% 보존되었는지 검증
    assert (tmp_path / "VERSION").read_text(encoding="utf-8").strip() == "1.2.0"
    assert (tmp_path / "app" / "marker.py").is_file()
    assert (tmp_path / "data" / "traffic_counts.bangdb").read_bytes() == b"PRECIOUS_BANGDB_DATA"
    assert (tmp_path / "data" / "should_not_overwrite.txt").read_text(encoding="utf-8") == "KEEP_ME"
    mock_client.close()
