#!/usr/bin/env bash
# Mac/Linux용 실행 스크립트
cd "$(dirname "$0")"
python3 -c "import requests, bs4, ddgs, numpy" 2>/dev/null || python3 -m pip install -r requirements.txt
exec python3 web_ui.py "$@"
