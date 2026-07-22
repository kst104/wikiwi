#!/bin/bash
cd "$(dirname "$0")"

if [ ! -d "venv" ]; then
  echo "가상환경 생성 중..."
  python3 -m venv venv
fi

source venv/bin/activate

echo "패키지 설치 확인 중..."
pip install -q -r requirements.txt

echo ""
echo "============================================"
echo "  WikiTree 시작 중..."
echo "  http://localhost:8090"
echo "  종료: Ctrl+C"
echo "============================================"
echo ""

python app.py
