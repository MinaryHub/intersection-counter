# Changelog

이 프로젝트의 주요 변경 사항은 이 문서에 기록됩니다. 버전 규칙은 [Semantic Versioning](https://semver.org/lang/ko/)을 따릅니다.

## [1.6.0] - 2027-01-02

### 변경됨 (Changed)
- 원클릭 카메라 채널 전환(USB·RTSP·파일·다각도 CCTV/전·후면 멀티렌즈) 및 실시간 화면·센서 확대/패닝(1.0x~5.0x·마우스 휠·핀치 줌) 기능 추가

## [1.5.0] - 2027-01-01

### 변경됨 (Changed)
- 전방위 360° 방위각(종방향·역방향·대각선)·저각~고층 부각(8°~88°)·수평 기울기(Roll) 다각도 카메라 원근 보정 및 3D 클리핑 시뮬레이터 고도화

## [1.4.0] - 2027-01-01

### 변경됨 (Changed)
- 양방향 교행 일직선 도로(2way) 원근 프리셋, 3D 일직선 교행 시뮬레이터 및 양방향 통과 통계 모드(웹·Windows·Linux·Android) 추가

## [1.3.0] - 2026-12-31

### 변경됨 (Changed)
- 위에서 비스듬히 내려다보는 경사 카메라(Oblique View) 4점 호모그래피 지면 보정, 3D 차체 높이 시차 제거 하단 타이어 접지점 추적, 상단 원거리 집중 줌 검출 및 3D 입체 경사 조망 시뮬레이터(웹·Windows·Linux·Android) 적용

## [1.2.0] - 2026-12-29

### 추가됨 (Added)
- **Windows · Linux · Android 3대 플랫폼 공식 릴리스 패키징**:
  - **Windows (`IntersectionCounter-Setup-<ver>.exe` / `-windows-x86_64.zip`)**: Python·Go 미설치 PC에서도 즉시 구동되는 PyInstaller 독립 실행 파일 및 한국어/영어 Inno Setup 인스톨러(`BangDB` 및 `yolov8n.onnx` 기본 내장, 사용자 데이터 `%LOCALAPPDATA%\IntersectionCounter` 무손실 분리 보관).
  - **Linux (`IntersectionCounter-<ver>-linux-x86_64.tar.gz`)**: 현장 미니PC용 독립 실행 번들(`--selftest` 자가 진단 및 무중단 워치독 런처 내장).
  - **Android (`IntersectionCounter-<ver>-android.apk`)**: `BangDB` 공식 Android 네이티브 라이브러리(`bangdb-0.8.104.aar`, `USING timeseries`)를 내장하여 스마트폰 후면 카메라·시뮬레이터 단독 카운팅과 현장 미니PC 원격 실시간 관제를 모두 지원하는 네이티브 앱 추가.

## [1.1.0] - 2026-12-29

### 추가됨 (Added)
- **버전 관리 시스템 (`VERSION`, `app/version.py`, `scripts/version_tool.py`)**: 단일 `VERSION` 파일 기반 버전·Git 빌드 메타데이터 조회, 버전 범프(`patch`/`minor`/`major`), 태그·릴리스 번들 패키징 도구 및 GitHub Actions 자동 릴리스 워크플로(`.github/workflows/release.yml`) 추가.
- **무손실 자동 업데이트 (`app/updater.py`)**: `MinaryHub/intersection-counter` 최신 GitHub Release 및 `main` 브랜치 버전을 백그라운드 주기 및 수동으로 확인하고, `data/`(BangDB 데이터·백업)·`models/`·`bin/`을 보존한 채 원클릭 업데이트 및 런처 자동 재기동(종료 코드 `42`) 지원.
- **앱 아이콘 및 파비콘 세트 (`assets/`, `static/`)**: 교차로 다방향 궤적 및 원거리 뷰파인더를 형상화한 벡터 아이콘(`assets/icon.svg`), 고해상도 앱 등록 아이콘(`assets/icon.png`), Windows 멀티 해상도 아이콘(`assets/app.ico`), 웹 앱 매니페스트 추가.
- **앱 등록용 공식 스크린샷 (`screenshots/`)**: 1920 × 1080 고해상도 주요 기능별 스크린샷 5종 및 설명 문서 추가.

## [1.0.0] - 2026-12-29

### 추가됨 (Added)
- **원거리 교차로 소형 차량 CPU 검출기**: Smart ROI 자동 크롭 및 2-Tile 오버랩 분할 추론(`yolov8n.onnx` / `yolov8s.onnx` ONNX Runtime).
- **칼만 ByteTrack & 궤적 차종 다수결 투표**: 승용차/SUV, 버스, 화물트럭, 이륜차 4종 분류 및 순간 가림 복구.
- **삼거리(3지)·사거리(4지) 위상 방향 카운팅 엔진**: 원근 왜곡 불변 직진·좌회전·우회전·유턴 판정 및 진입×진출 O-D 매트릭스 산출.
- **BangDB (`v0.8.104`) 시계열 스토리지 연동**: `USING timeseries` 열 압축 테이블, `time_bucket` 15분 집계, 6시간 주기 무중단 온라인 백업, 한글 엑셀(`.xlsx`)·CSV 내보내기.
- **장시간 무중단 안정성 아키텍처**: USB/HDMI 캡처보드 MJPG 협상 및 화면 동결 자동 리셋, 무브라우저 절전 렌더링, Windows/Linux 자동 복구 런처.
