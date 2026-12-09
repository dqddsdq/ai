# JARVIS — 개인 AI 비서

> 외부 AI 없이 내 PC에서만 돌아가고 스스로 공부하는 버전은 [`local/`](local/README.md)에 있습니다.

이 버전은 Claude API를 사용합니다.

내 컴퓨터에서 실행되며, 말로 시키면 직접 작업을 수행하는 AI 비서입니다.

## 할 수 있는 것
- **명령 실행**: 프로그램 실행, 설치, 시스템 정보 확인 등 셸 명령
- **파일 작업**: 파일 읽기·쓰기, 폴더 목록 보기
- **웹 검색**: 최신 정보 검색
- **브라우저 열기**: 웹사이트 열기

명령 실행과 파일 쓰기는 실행 전에 `y/n`으로 확인을 받습니다.

## 설치 (Python 3.10 이상)
```bash
pip install -r requirements.txt
```

## 로그인
Anthropic Console 계정으로 브라우저 로그인 (`ant` CLI 필요):
```bash
ant auth login
```
또는 API 키를 환경변수로 설정:
```bash
export ANTHROPIC_API_KEY=키값
```

## 실행
```bash
python jarvis.py
```
확인 없이 바로 실행하려면 (주의해서 사용):
```bash
python jarvis.py --auto
```

## 사용 예
```
나: 바탕화면에 있는 파일 중 가장 큰 거 5개 알려줘
나: 오늘 서울 날씨 검색해줘
나: 유튜브 열어줘
나: 다운로드 폴더의 pdf 파일을 documents 폴더로 옮겨줘
```
`reset`은 대화 초기화, `exit`는 종료입니다.
