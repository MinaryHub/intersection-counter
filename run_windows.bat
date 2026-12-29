@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
cd /d "%~dp0"

set /p APP_VER=<VERSION
echo ==============================================================
echo  교차로 원거리 다방향 차량 카운팅 관제 시스템 v!APP_VER! (Windows 런처)
echo ==============================================================

if not exist ".venv\Scripts\python.exe" (
    echo [1/2] Python 가상환경 생성 및 필수 패키지 설치 중...
    python -m venv .venv
    .venv\Scripts\python.exe -m pip install --upgrade pip
    .venv\Scripts\pip.exe install -r requirements.txt
)

echo [2/2] 실시간 관제 서버 시작: 브라우저에서 http://localhost:8000 접속
start "" "http://localhost:8000"

:watchdog_loop
set /p CUR_VER=<VERSION
echo [%date% %time%] 서버 프로세스 구동 중 (v!CUR_VER!)... (종료하려면 창을 닫거나 Ctrl+C)
.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --log-level warning
set EXIT_CODE=%ERRORLEVEL%
if !EXIT_CODE!==42 (
    set /p NEW_VER=<VERSION
    echo [%date% %time%] 자동 업데이트 완료 - v!NEW_VER! 버전으로 즉시 재시작합니다...
    timeout /t 1 /nobreak >nul
    goto watchdog_loop
)
echo [%date% %time%] 종료 감지(코드 !EXIT_CODE!) - 3초 후 자동 복구 재시작 (BangDB 데이터 자동 이어받기)...
timeout /t 3 /nobreak >nul
goto watchdog_loop
