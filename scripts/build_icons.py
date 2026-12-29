#!/usr/bin/env python3
"""고해상도 4x 슈퍼샘플링(2048x2048 -> 512x512) 앱 아이콘(PNG/ICO/SVG) 생성 스크립트."""

from __future__ import annotations

import math
from pathlib import Path
import shutil

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
ASSETS_DIR = ROOT / "assets"
STATIC_DIR = ROOT / "static"


def _draw_dashed_line(
    draw: ImageDraw.ImageDraw,
    p1: tuple[int, int],
    p2: tuple[int, int],
    color: tuple[int, int, int, int],
    width: int,
    dash: int,
    gap: int,
) -> None:
    dx, dy = p2[0] - p1[0], p2[1] - p1[1]
    dist = math.hypot(dx, dy)
    if dist < 1:
        return
    ux, uy = dx / dist, dy / dist
    pos = 0.0
    while pos < dist:
        end = min(dist, pos + dash)
        s = (int(p1[0] + ux * pos), int(p1[1] + uy * pos))
        e = (int(p1[0] + ux * end), int(p1[1] + uy * end))
        draw.line([s, e], fill=color, width=width)
        pos += dash + gap


def render_master_icon(scale: int = 4) -> Image.Image:
    """2048x2048 4배 슈퍼샘플링 안티앨리어싱으로 assets/icon.svg와 동일한 아이콘을 렌더링한다."""
    s = scale
    size = 512 * s
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))

    # 스쿼클 마스크
    mask = Image.new("L", (size, size), 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.rounded_rectangle([16 * s, 16 * s, 496 * s, 496 * s], radius=108 * s, fill=255)

    scene = Image.new("RGBA", (size, size), (14, 22, 32, 255))
    draw = ImageDraw.Draw(scene)

    # 코너 블록
    block = (21, 32, 45, 255)
    for x1, y1, x2, y2 in [
        (16, 16, 182, 182),
        (330, 16, 496, 182),
        (16, 330, 182, 496),
        (330, 330, 496, 496),
    ]:
        draw.rectangle([x1 * s, y1 * s, x2 * s, y2 * s], fill=block)

    # 사거리 아스팔트 본선
    asphalt = (28, 40, 54, 255)
    draw.rectangle([182 * s, 16 * s, 330 * s, 496 * s], fill=asphalt)
    draw.rectangle([16 * s, 182 * s, 496 * s, 330 * s], fill=asphalt)

    # 도로 연석 라인
    curb = (44, 62, 83, 255)
    cw = 4 * s
    for seg in [
        [(182 * s, 16 * s), (182 * s, 182 * s), (16 * s, 182 * s)],
        [(330 * s, 16 * s), (330 * s, 182 * s), (496 * s, 182 * s)],
        [(16 * s, 330 * s), (182 * s, 330 * s), (182 * s, 496 * s)],
        [(496 * s, 330 * s), (330 * s, 330 * s), (330 * s, 496 * s)],
    ]:
        draw.line(seg, fill=curb, width=cw, joint="curve")

    # 중앙 점선
    divider = (71, 91, 115, 255)
    _draw_dashed_line(draw, (256 * s, 28 * s), (256 * s, 146 * s), divider, 3 * s, 12 * s, 10 * s)
    _draw_dashed_line(draw, (256 * s, 366 * s), (256 * s, 484 * s), divider, 3 * s, 12 * s, 10 * s)
    _draw_dashed_line(draw, (28 * s, 256 * s), (146 * s, 256 * s), divider, 3 * s, 12 * s, 10 * s)
    _draw_dashed_line(draw, (366 * s, 256 * s), (484 * s, 256 * s), divider, 3 * s, 12 * s, 10 * s)

    # 4방향 카운팅 게이트 선분 (북·동·남·서)
    sky = (56, 189, 248, 255)
    amber = (251, 191, 36, 255)
    emerald = (52, 211, 153, 255)
    coral = (251, 113, 133, 255)
    gw = 7 * s
    draw.line([(190 * s, 154 * s), (322 * s, 154 * s)], fill=sky, width=gw)
    draw.line([(358 * s, 190 * s), (358 * s, 322 * s)], fill=amber, width=gw)
    draw.line([(190 * s, 358 * s), (322 * s, 358 * s)], fill=emerald, width=gw)
    draw.line([(154 * s, 190 * s), (154 * s, 322 * s)], fill=coral, width=gw)

    # 주행 궤적 1: 남->북 직진 (Sky Blue)
    draw.line([(286 * s, 436 * s), (286 * s, 104 * s)], fill=sky, width=7 * s)
    draw.polygon([(286 * s, 82 * s), (271 * s, 110 * s), (301 * s, 110 * s)], fill=sky)

    # 주행 궤적 2: 서->남 회전 곡선 (Amber)
    curve_pts: list[tuple[float, float]] = [(88 * s, 286 * s), (186 * s, 286 * s)]
    for i in range(1, 24):
        t = i / 24.0
        u = 1.0 - t
        px = (u * u * 186 + 2 * u * t * 230 + t * t * 230) * s
        py = (u * u * 286 + 2 * u * t * 286 + t * t * 330) * s
        curve_pts.append((px, py))
    curve_pts.append((230 * s, 420 * s))
    draw.line(curve_pts, fill=amber, width=7 * s, joint="curve")
    draw.polygon([(230 * s, 442 * s), (215 * s, 415 * s), (245 * s, 415 * s)], fill=amber)

    # 차량 검출 바운딩 캡슐 1 (직진 차량)
    v_bg = (13, 23, 34, 255)
    draw.rounded_rectangle(
        [270 * s, 198 * s, 302 * s, 250 * s],
        radius=8 * s,
        fill=v_bg,
        outline=sky,
        width=5 * s,
    )
    draw.rounded_rectangle([276 * s, 207 * s, 296 * s, 221 * s], radius=3 * s, fill=sky)

    # 차량 검출 바운딩 캡슐 2 (회전 차량)
    draw.rounded_rectangle(
        [158 * s, 270 * s, 206 * s, 302 * s],
        radius=8 * s,
        fill=v_bg,
        outline=amber,
        width=5 * s,
    )
    draw.rounded_rectangle([184 * s, 276 * s, 197 * s, 296 * s], radius=3 * s, fill=amber)

    # 망원 ROI 뷰파인더 코너 브래킷
    bracket = (226, 232, 240, 235)
    bw = 8 * s
    for pts in [
        [(74 * s, 110 * s), (74 * s, 74 * s), (110 * s, 74 * s)],
        [(402 * s, 74 * s), (438 * s, 74 * s), (438 * s, 110 * s)],
        [(74 * s, 402 * s), (74 * s, 438 * s), (110 * s, 438 * s)],
        [(402 * s, 438 * s), (438 * s, 438 * s), (438 * s, 402 * s)],
    ]:
        draw.line(pts, fill=bracket, width=bw, joint="curve")

    img.paste(scene, (0, 0), mask)

    # 외곽 베젤 보더
    odraw = ImageDraw.Draw(img)
    odraw.rounded_rectangle(
        [16 * s, 16 * s, 496 * s, 496 * s],
        radius=108 * s,
        outline=(51, 72, 96, 255),
        width=5 * s,
    )

    return img.resize((512, 512), Image.Resampling.LANCZOS)


def main() -> None:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    STATIC_DIR.mkdir(parents=True, exist_ok=True)

    master_512 = render_master_icon(scale=4)
    icon_192 = master_512.resize((192, 192), Image.Resampling.LANCZOS)

    # 1) MinaryHub 앱 등록용 표준 에셋 (assets/icon.png, assets/app.ico)
    master_512.save(ASSETS_DIR / "icon.png", format="PNG", optimize=True)
    master_512.save(
        ASSETS_DIR / "app.ico",
        format="ICO",
        sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )

    # 2) 웹 대시보드 파비콘 및 PWA 아이콘 (static/)
    shutil.copy2(ASSETS_DIR / "icon.svg", STATIC_DIR / "favicon.svg")
    shutil.copy2(ASSETS_DIR / "app.ico", STATIC_DIR / "favicon.ico")
    master_512.save(STATIC_DIR / "icon-512.png", format="PNG", optimize=True)
    icon_192.save(STATIC_DIR / "icon-192.png", format="PNG", optimize=True)

    # 3) Android 네이티브 앱 런처 mipmap 아이콘 세트 및 WebView 아이콘
    android_main = ROOT / "android" / "app" / "src" / "main"
    if android_main.is_dir():
        android_assets = android_main / "assets"
        android_assets.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ASSETS_DIR / "icon.svg", android_assets / "icon.svg")

        mipmaps = {
            "mipmap-mdpi": 48,
            "mipmap-hdpi": 72,
            "mipmap-xhdpi": 96,
            "mipmap-xxhdpi": 144,
            "mipmap-xxxhdpi": 192,
        }
        for folder, px in mipmaps.items():
            mdir = android_main / "res" / folder
            mdir.mkdir(parents=True, exist_ok=True)
            resized = master_512.resize((px, px), Image.Resampling.LANCZOS)
            resized.save(mdir / "ic_launcher.png", format="PNG", optimize=True)
            resized.save(mdir / "ic_launcher_round.png", format="PNG", optimize=True)

    print("아이콘 생성 완료: assets/*, static/favicon.*, android/res/mipmap-*")


if __name__ == "__main__":
    main()
