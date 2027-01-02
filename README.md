<p align="center">
  <img src="assets/icon.svg" alt="Intersection Counter" height="84">
</p>

# 교차로 원거리 다방향 차량 카운팅 관제 시스템

원거리에서 삼거리(3지)·사거리(4지) 교차로 및 **양방향 교행 일직선 도로(2way)**를 촬영하는 **USB 카메라 / HDMI 캡처보드(캠코더·망원 카메라)** 영상을 입력받아, **일반 노트북 또는 미니 PC(내장 그래픽/CPU)** 환경에서 수 시간~수 일간 안정적으로 모든 통과 차량을 방향별(O-D)·회전유형별·차종별로 실시간 카운팅하는 프로그램입니다.

![사거리 실시간 다방향 차량 카운팅 메인 화면](screenshots/01-live-4way-dashboard.png)

## 핵심 기능

1. **전방위 다각도 카메라(저각 폴대~고층 급경사 · 360° 방위각 · 수평 기울기 Roll) 4점 호모그래피 지면 보정 & O-D 자동 분류**
   - 수직 드론 탑뷰뿐 아니라 **낮은 폴대·육교(부각 8°~20°), 건물 옥상·고지대(25°~55°), 고층 급경사(60°~88.5°), 360° 전방위 방위각(도로 정면 종방향 ±90°·코너 대각선 ±45°·역방향 180°), 기울어진 거치대(Roll -30°~+30°)** 등 어떤 설치 각도에서도 정확히 동작합니다.
   - **4점 호모그래피 지면 평면 보정(`ObliqueHomography`)**: 영상 위 도로 4모서리 원근 기준점(`P1~P4`)을 시계방향 위상으로 자동 정규화해 원근·회전 왜곡을 평면 도로 좌표계로 역투영하며, **사거리(4지) 직진·좌회전·우회전·유턴**, **삼거리(3지) 직진 본선 각도(~180°)**, **양방향 교행 일직선 도로(2way) 상행/하행 직진·유턴**을 100% 정확하게 판정합니다.
   - **3D 차체 높이 시차(Parallax) & Roll 기울기 보정**: 카메라 부각(`8°~88.5°`)에 따른 물리 투영 공식과 수평 기울기(`Roll`) 회전 보정으로 바운딩 박스 **타이어 접지점(Ground Contact Point)** 만을 추적하여 대형 버스·화물트럭의 인접 차선 오카운팅을 차단합니다.
2. **원클릭 카메라 전환 & 실시간 화면/센서 확대·패닝 (`1.0× ~ 5.0×`)**
   - **카메라 전환**: 영상 상단 바에서 연결된 **다중 USB 카메라/HDMI 캡처보드 · RTSP 스트림 · 동영상 파일 · 5종 다각도 CCTV 채널**을 원클릭 또는 드롭다운으로 즉시 전환할 수 있으며, Android 앱에서는 **전·후면 멀티렌즈 전환** 및 원격 미니PC 카메라 전환까지 지원합니다.
   - **화면 확대·패닝 & 센서/광학 줌**: 마우스 휠·드래그(Android 두 손가락 핀치 줌·한 손가락 패닝) 및 `1× / 1.5× / 2× / 3× / 4×` 빠른 HUD 버튼으로 실시간 영상과 게이트·원근 격자 오버레이를 1:1 픽셀 동기화 상태로 확대 관제할 수 있으며, **`센서 줌`** 적용 시 원본 고해상도 프레임 크롭·3D 광학 줌으로 원거리 소형 차량의 검출 픽셀 해상도를 직접 높입니다.
3. **일반 노트북/미니PC CPU 최적화 + 소실점 방향 자동 집중 줌 검출 (Smart ROI + Dynamic Far-Zone Boost)**
   - 경량 **ONNX Runtime 멀티스레드 엔진(YOLOv8n / YOLOv8s)** 과 **Smart ROI 자동 확대 크롭**을 결합했습니다.
   - **소실점 원거리 자동 집중 줌(`Far-Zone Boost`)**: 2D 사영 깊이 비율(`depth_scale_at(ny, nx)`)로 어느 방향(상단·좌/우측 종방향·대각선)이 가장 멀리 축소되는지 자동 탐지해 해당 원거리 진입로만 원본 고해상도로 추가 추론하며, 원근 차가 적은 고층 급경사 뷰에서는 불필요한 타일 추론을 자동 생략해 CPU를 절약합니다.
4. **4종 차종 정밀 구분 (궤적 다수결 신뢰도 투표)**
   - **승용차/SUV**, **버스**, **화물트럭**, **이륜차(오토바이)** 4종을 구분합니다.
   - 단일 프레임 분류가 아닌 **차량 추적 궤적 전체의 누적 신뢰도 가중 투표(Weighted Trajectory Voting)**를 수행하여 원거리 오분류를 방지합니다.
5. **수 시간 ~ 수 일 연속 무중단 안정성 설계 & BangDB 시계열 스토리지**
   - **USB/캡처보드 자동 복구**: 케이블 흔들림이나 캡처보드 신호 동결(Frozen Frame, 8초 이상 완전 정지 프레임) 감지 시 장치를 자동으로 리셋·재연결합니다.
   - **무브라우저 절전 모드(Headless Zero-Waste)**: 대시보드 브라우저 창을 닫아두면 백그라운드 카운팅과 DB 저장은 그대로 계속하면서 영상 오버레이 드로잉·JPEG 압축을 자동 생략해 노트북 발열과 CPU 사용률을 30~40% 줄입니다.
   - **BangDB 시계열 압축 & WAL 무손실 저장 ([MinaryHub/BangDB](https://github.com/MinaryHub/BangDB))**:
     - 차량 통과 이력을 BangDB의 **`USING timeseries` 열 압축 시계열 테이블**에 저장하여 수 일간 수십만 대가 통과해도 일반 테이블 대비 **약 1/5 용량**으로 압축 보관하며 `USING TIME RANGE` 및 `time_bucket('15 minutes', ...)` 고속 집계를 수행합니다.
     - 운영 로그는 `retention = '14 days'` 시계열 블록 자동 만료로 디스크 누적을 원천 차단하며, **6시간 주기 무중단 온라인 백업(`data/backups/`, 무결성 자동 검증)** 및 WAL 크래시 자동 복구가 동작합니다.
6. **버전 관리 및 GitHub 무손실 자동 업데이트**
   - 루트 `VERSION` 단일 버전 파일과 `CHANGELOG.md`, `scripts/version_tool.py`로 시맨틱 버전을 관리합니다.
   - `MinaryHub/intersection-counter` 최신 GitHub Release(SHA-256 검증) 및 `main` 브랜치를 주기적·수동으로 확인하며, **`data/`(BangDB 데이터·백업)·`models/`·`bin/`을 100% 보존한 채 원클릭 패치 및 자동 재기동(런처 종료 코드 `42`)**을 수행합니다.
7. **100% 오프라인 실시간 웹 대시보드 & 한글 엑셀/CSV 내보내기**
   - 인터넷이 없는 현장에서도 브라우저(`http://localhost:8000`)로 실시간 영상, 게이트 드래그 편집, O-D 매트릭스, 15분 시간대 그래프를 확인할 수 있습니다.
   - 원클릭으로 **3개 시트 구성 엑셀 보고서(`.xlsx`: 방향별 요약 / 15분 시간대별 추이 / 전체 원본 로그)** 및 한글 깨짐 없는 **UTF-8 BOM CSV(`.csv`)**를 다운로드할 수 있습니다.

## 다운로드 및 실행 방법 ([GitHub Releases](https://github.com/MinaryHub/intersection-counter/releases))

### 1. 독립 실행 릴리스 설치 (Python · Go 별도 설치 불필요)
- **Windows (`IntersectionCounter-Setup-<버전>.exe` / `-windows-x86_64.zip`)**:
  - 인스톨러 실행 또는 포터블 압축 해제 후 `IntersectionCounter.exe`를 실행하면 내장 `BangDB`·`YOLOv8n ONNX`가 즉시 가동되며 기본 브라우저 대시보드가 열립니다. 데이터는 `%LOCALAPPDATA%\IntersectionCounter\data`에 안전하게 분리 저장됩니다.
- **Linux (`IntersectionCounter-<버전>-linux-x86_64.tar.gz`)**:
  ```bash
  tar -xzf IntersectionCounter-*-linux-x86_64.tar.gz
  ./IntersectionCounter/IntersectionCounter
  ```
- **Android (`IntersectionCounter-<버전>-android.apk`)**:
  - Android 7.0(API 24) 이상 스마트폰·태블릿에 APK 설치 후 실행합니다.
  - `BangDB` 공식 Android 네이티브 시계열 엔진(`bangdb-0.8.104.aar`)이 내장되어 **후면 망원 카메라 단독 카운팅**, **온디바이스 삼거리·사거리 시뮬레이터**, **현장 미니PC(`http://<IP>:8000`) 원격 실시간 관제** 및 **한글 Excel CSV 공유**를 모두 지원합니다.

### 2. 소스 코드에서 직접 실행
- **Windows**: `run_windows.bat` 더블클릭
- **Linux**: `chmod +x run_linux.sh && ./run_linux.sh`

## 버전 관리 및 멀티플랫폼 빌드

```bash
python scripts/version_tool.py show                       # 현재 버전 및 Git 커밋 정보 확인
python scripts/version_tool.py bump patch --note "개선 내용"  # VERSION 및 CHANGELOG.md 자동 갱신
python packaging/build.py                                 # 현재 OS용 독립 실행 번들 빌드 및 --selftest 자가 진단
(cd android && ./gradlew --no-daemon lintRelease dist)    # Android 릴리스 APK 빌드 (dist/IntersectionCounter-*-android.apk)
```

## 현장 촬영 및 세팅 팁 (수 일 연속 조사 시)
- **노트북 절전 모드 해제**: Windows/Linux 전원 설정에서 *화면 꺼짐*은 켜두되(발열 절감), **시스템 절전 모드 진입은 '안 함'**으로 설정하세요.
- **HDMI 캡처보드 연결 시**: 우측 `[카메라 · 설정 · 업데이트]` 탭에서 `PC 연결 USB 카메라 / HDMI 캡처보드`를 선택하고 **`MJPG 고속 코덱 강제`** 체크박스를 켜두면 `1920×1080` 고해상도 프레임을 끊김 없이 수신합니다.
- **게이트 배치 요령**: 상단 `[게이트·ROI 편집]`을 누르고 각 도로의 정지선 또는 횡단보도 바깥쪽에 도로 폭을 가로지르도록 선분을 맞춘 뒤 `[위치 저장 적용]`을 누르세요.
