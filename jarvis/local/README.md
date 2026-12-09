# JARVIS Local — 스스로 공부하는 독립형 AI 비서

외부 AI 서비스(Claude, ChatGPT 등)에 연결하지 않고 **내 PC에서만** 돌아가는 AI입니다.
인터넷에서 스스로 자료를 모아 공부하고, 배운 내용을 기억해서 답할 때 활용합니다.

## 무엇을 하나요
| 기능 | 설명 |
|---|---|
| 독립 실행 | Ollama로 오픈 모델(Qwen 등)을 내 PC에서 실행. API 키나 사용료 없음 |
| 인터넷 연결 | 웹 검색(DuckDuckGo), 웹페이지 읽기 |
| 자율 학습 | 주제를 주면 스스로 검색어를 만들고, 페이지를 읽고, 요약해서 지식 DB에 저장 |
| 스스로 주제 확장 | 공부한 내용을 보고 더 파고들 하위 주제를 직접 추가 (최대 30개) |
| 기억 | 공부한 지식과 사용자 정보를 `~/.jarvis_local/brain.db`에 영구 저장 |
| 비서 기능 | 명령 실행, 파일 읽기·쓰기 (실행 전 확인) |

## 설치
1. **Ollama 설치**: https://ollama.com 에서 다운로드
2. **모델 받기** (처음 한 번):
   ```bash
   ollama pull qwen3:8b
   ```
   ```bash
   ollama pull nomic-embed-text
   ```
3. **파이썬 패키지** (Python 3.10 이상):
   ```bash
   pip install -r requirements.txt
   ```

### PC 사양별 추천 모델
| 사양 | 모델 | 설정 |
|---|---|---|
| GPU 없음 / RAM 8GB | `qwen3:4b` | `JARVIS_MODEL=qwen3:4b` |
| GPU 8GB 이상 / RAM 16GB | `qwen3:8b` (기본) | 그대로 |
| GPU 24GB 이상 | `qwen3:32b` | `JARVIS_MODEL=qwen3:32b` |

모델을 바꾸려면 `ollama pull 모델명` 후 환경변수 `JARVIS_MODEL`을 설정하세요.

## 사용법
**대화하기**
```bash
python jarvis_local.py
```
대화 중 명령: `/learn 주제`(바로 공부), `/topics`, `/stats`, `/reset`, `/exit`

**공부 주제 등록**
```bash
python jarvis_local.py topic add "인공지능 최신 동향"
```

**한 번 공부시키기**
```bash
python jarvis_local.py learn
```

**계속 알아서 공부시키기** (60분마다, 켜 두면 계속 똑똑해짐)
```bash
python jarvis_local.py learn --every 60
```

## 어떻게 "학습"하나요
모델 자체를 다시 훈련하는 대신, 공부한 내용을 지식 DB에 쌓고 질문할 때 꺼내 쓰는 방식(RAG)입니다.
- 장점: 일반 PC에서 돌아가고, 배운 즉시 반영되며, 틀린 지식은 지우면 됩니다.
- 모델 가중치 자체를 학습(파인튜닝)하려면 좋은 GPU가 필요합니다. 쌓인 지식으로 나중에 추가할 수 있습니다.

## 주의
- 웹페이지에 AI를 속이는 문구가 있을 수 있어서, 명령 실행·파일 쓰기는 기본적으로 확인을 받습니다. `--auto`는 그 확인을 끄는 옵션이니 주의해서 쓰세요.
- 지식 DB 초기화: `~/.jarvis_local/brain.db` 파일을 삭제하면 됩니다.
