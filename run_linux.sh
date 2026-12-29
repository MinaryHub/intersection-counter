#!/usr/bin/env bash
set -u
cd "$(dirname "$0")"

VER="$(tr -d ' \r\n' < VERSION 2>/dev/null || echo '1.1.0')"
echo "=============================================================="
echo " 교차로 원거리 다방향 차량 카운팅 관제 시스템 v${VER} (Linux 런처)"
echo "=============================================================="

if [ ! -x ".venv/bin/python" ]; then
  echo "[1/2] Python 가상환경 생성 및 경량 CPU 패키지 설치 중..."
  python3 -m venv .venv
  .venv/bin/pip install --upgrade pip
  .venv/bin/pip install -r requirements.txt
fi

PORT="${PORT:-8000}"
echo "[2/2] 실시간 관제 대시보드 주소: http://localhost:${PORT}"

while true; do
  CUR_VER="$(tr -d ' \r\n' < VERSION 2>/dev/null || echo '1.1.0')"
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] 서버 가동 시작 (v${CUR_VER})..."
  .venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port "${PORT}" --log-level info
  EXIT_CODE=$?
  if [ "${EXIT_CODE}" -eq 42 ]; then
    NEW_VER="$(tr -d ' \r\n' < VERSION 2>/dev/null || echo 'latest')"
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] 자동 업데이트 적용 완료 -> v${NEW_VER} 버전으로 즉시 재기동합니다..."
    sleep 1
    continue
  fi
  if [ "${EXIT_CODE}" -eq 0 ]; then
    echo "정상 종료되었습니다."
    break
  fi
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] 비정상 종료(코드 ${EXIT_CODE}) 감지 - 3초 후 자동 재기동 및 BangDB 이어받기..."
  sleep 3
done
