#!/usr/bin/env python3
"""JARVIS 채팅 화면 - 브라우저에서 일반 챗봇처럼 대화한다.

실행: python web_ui.py   (Windows는 JARVIS.bat 더블클릭)
브라우저가 자동으로 http://127.0.0.1:8765 를 연다. 이 컴퓨터에서만 접속할 수 있다.
"""

import json
import os
import secrets
import sqlite3
import sys
import threading
import time
import traceback
import uuid
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import jarvis_local as J  # noqa: E402

PORT = int(os.environ.get("JARVIS_PORT", "8765"))
HTML_PATH = Path(__file__).resolve().parent / "web" / "index.html"
TOKEN_PATH = J.DB_PATH.parent / "web_token"
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}


def load_token() -> str:
    """다른 웹사이트가 이 서버에 명령을 보내지 못하게 하는 비밀 값. 재시작해도 유지."""
    TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    if TOKEN_PATH.exists():
        return TOKEN_PATH.read_text().strip()
    token = secrets.token_urlsafe(24)
    TOKEN_PATH.write_text(token)
    return token


TOKEN = load_token()


# ---------------------------------------------------------------- 대화 저장소
class ChatStore:
    def __init__(self, path: Path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS chats (id TEXT PRIMARY KEY, title TEXT, "
                        "created_at TEXT, updated_at TEXT, data TEXT)")
        self.db.commit()

    def list(self) -> list[dict]:
        with self.lock:
            rows = self.db.execute("SELECT id, title, updated_at FROM chats ORDER BY updated_at DESC").fetchall()
        return [{"id": r[0], "title": r[1], "updated": r[2]} for r in rows]

    def create(self) -> str:
        cid, now = uuid.uuid4().hex[:12], datetime.now().isoformat(timespec="seconds")
        with self.lock:
            self.db.execute("INSERT INTO chats VALUES (?,?,?,?,?)",
                            (cid, "새 대화", now, now, json.dumps({"messages": [], "display": []})))
            self.db.commit()
        return cid

    def get(self, cid: str) -> dict | None:
        with self.lock:
            row = self.db.execute("SELECT title, data FROM chats WHERE id=?", (cid,)).fetchone()
        if not row:
            return None
        data = json.loads(row[1])
        data["title"] = row[0]
        return data

    def save(self, cid: str, title: str, messages: list, display: list) -> None:
        with self.lock:
            self.db.execute("UPDATE chats SET title=?, updated_at=?, data=? WHERE id=?",
                            (title, datetime.now().isoformat(timespec="seconds"),
                             json.dumps({"messages": messages, "display": display}, ensure_ascii=False), cid))
            self.db.commit()

    def delete(self, cid: str) -> None:
        with self.lock:
            self.db.execute("DELETE FROM chats WHERE id=?", (cid,))
            self.db.commit()


# ---------------------------------------------------------------- 작업(한 번의 요청 처리)
class Job:
    def __init__(self, chat_id: str):
        self.id = uuid.uuid4().hex[:12]
        self.chat_id = chat_id
        self.events: list[dict] = []
        self.done = False
        self.pending: dict[str, list] = {}  # 확인 요청 id -> [Event, 답]
        self.lock = threading.Lock()

    def emit(self, ev: dict) -> None:
        with self.lock:
            self.events.append(ev)

    def since(self, n: int) -> list[dict]:
        with self.lock:
            return self.events[n:]


class WebUI:
    """jarvis_local.ConsoleUI와 같은 메서드를, 화면으로 이벤트를 보내는 방식으로 구현."""

    def __init__(self, job: Job):
        self.job = job

    def say(self, text):
        self.job.emit({"type": "say", "text": text})

    def info(self, msg):
        self.job.emit({"type": "info", "text": msg})

    def notice(self, text):
        self.job.emit({"type": "notice", "text": text.strip()})

    def todos(self, text):
        self.job.emit({"type": "todos", "text": text})

    def diff(self, title, diff):
        self.job.emit({"type": "diff", "title": title, "text": diff})

    def confirm(self, question, detail="", danger=False):
        cid = uuid.uuid4().hex[:8]
        ev = threading.Event()
        self.job.pending[cid] = [ev, False]
        self.job.emit({"type": "confirm", "id": cid, "question": question, "detail": detail, "danger": danger})
        answered = ev.wait(timeout=900)
        ok = answered and self.job.pending[cid][1]
        self.job.emit({"type": "answer", "id": cid, "ok": ok})
        return ok


# ---------------------------------------------------------------- 앱
class App:
    def __init__(self):
        self.llm = J.Ollama()
        self.brain = J.Brain(self.llm)
        self.learner = J.Learner(self.llm, self.brain)
        self.assistant = J.Assistant(self.llm, self.brain, self.learner, mode="safe", interactive=True)
        self.store = ChatStore(J.DB_PATH.parent / "chats.db")
        self.jobs: dict[str, Job] = {}
        self.current: Job | None = None
        self.ollama_error = ""

    def check_ollama(self) -> bool:
        try:
            r = requests.get(f"{J.OLLAMA_URL}/api/tags", timeout=3)
            r.raise_for_status()
            names = {m["name"] for m in r.json().get("models", [])}
            missing = [m for m in (J.CHAT_MODEL, J.EMBED_MODEL) if m not in names and f"{m}:latest" not in names]
            self.ollama_error = (f"모델이 없습니다: {', '.join(missing)} — PowerShell에서 "
                                 + " / ".join(f"ollama pull {m}" for m in missing)) if missing else ""
        except requests.RequestException:
            self.ollama_error = "Ollama가 실행 중이 아닙니다. 시작 메뉴에서 Ollama를 실행하세요."
        return not self.ollama_error

    def state(self) -> dict:
        self.check_ollama()
        return {"chats": self.store.list(), "mode": self.assistant.mode, "workdir": os.getcwd(),
                "model": J.CHAT_MODEL, "stats": self.brain.stats(), "error": self.ollama_error,
                "busy": self.current is not None and not self.current.done,
                "job": self.current.id if self.current and not self.current.done else None}

    def send(self, chat_id: str, text: str) -> Job:
        if self.current and not self.current.done:
            raise RuntimeError("busy")
        job = Job(chat_id)
        self.jobs[job.id] = job
        self.current = job
        threading.Thread(target=self.run, args=(job, text), daemon=True).start()
        return job

    def run(self, job: Job, text: str) -> None:
        J.set_ui(WebUI(job))
        a = self.assistant
        data = self.store.get(job.chat_id) or {"messages": [], "display": [], "title": "새 대화"}
        msgs = data["messages"] or [{"role": "system", "content": J.SYSTEM}]
        msgs[0] = {"role": "system", "content": J.SYSTEM}  # 작업 폴더·지침이 바뀌었을 수 있음
        a.messages = msgs
        try:
            if text.startswith("/goal "):
                ok = a.pursue_goal(text[6:].strip())
                msgs += [{"role": "user", "content": text},
                         {"role": "assistant", "content": f"목표 모드 결과: {'달성' if ok else '미달성'}"}]
            elif text.startswith("/improve "):
                ok = a.improve(text[9:].strip())
                msgs += [{"role": "user", "content": text},
                         {"role": "assistant", "content": f"자기 개선 결과: {'성공' if ok else '실패'}"}]
            elif text.startswith("/learn "):
                topic = text[7:].strip()
                self.brain.add_topic(topic)
                self.learner.learn_topic(topic)
            elif text == "/good":
                J.save_trajectory(msgs, "user_good")
                J.UI.notice(f"좋은 예시로 저장했습니다. 두뇌 훈련 데이터 {J.count_trajectories()}개")
            elif text == "/lessons":
                rows = self.brain.db.execute("SELECT content FROM notes WHERE topic=? ORDER BY id DESC LIMIT 20",
                                             (J.LESSON_TOPIC,)).fetchall()
                J.UI.say("\n".join(f"- {r[0]}" for r in rows) or "아직 교훈이 없습니다.")
            elif text == "/skills":
                J.UI.say("\n".join(f"- **{n}**: {d}" for n, d in J.list_skills()) or "아직 스킬이 없습니다.")
            elif text == "/topics":
                J.UI.say("\n".join(f"- {n} ({'내가 추가' if by == 'user' else '스스로 추가'}, 마지막 공부: {last or '아직'})"
                                   for n, by, last in self.brain.topics()) or "공부 주제가 없습니다.")
            else:
                a.handle(text, messages=msgs)
        except requests.RequestException as e:
            job.emit({"type": "error", "text": f"Ollama 연결 오류: {e}"})
        except Exception as e:  # 화면에 오류를 보여 주고 계속 동작
            job.emit({"type": "error", "text": f"{type(e).__name__}: {e}\n{traceback.format_exc()[-1500:]}"})
        finally:
            parts = [e for e in job.since(0) if e["type"] not in ("confirm", "answer")]
            display = data["display"] + [{"role": "user", "text": text}, {"role": "assistant", "parts": parts}]
            title = data["title"] if data["title"] != "새 대화" else (text[:30] + ("…" if len(text) > 30 else ""))
            self.store.save(job.chat_id, title, msgs, display)
            J.set_ui(J.ConsoleUI())
            job.done = True
            if a.restart_pending:  # 자기 코드가 바뀌었으면 새 코드로 재시작
                os.environ["JARVIS_NO_BROWSER"] = "1"  # 이미 열린 화면이 자동으로 다시 연결됨
                threading.Timer(1.5, lambda: os.execv(sys.executable, [sys.executable, *sys.argv])).start()


APP: App | None = None


# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def guard(self) -> bool:
        # 이 컴퓨터의 JARVIS 화면에서 온 요청만 받는다 (다른 웹사이트의 요청 차단)
        if self.headers.get("Host") not in ALLOWED_HOSTS:
            self.send_json({"error": "forbidden host"}, 403)
            return False
        if self.path.startswith("/api/") and self.headers.get("X-Jarvis-Token") != TOKEN:
            self.send_json({"error": "bad token"}, 403)
            return False
        return True

    def body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def do_GET(self):
        if not self.guard():
            return
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/":
            html = HTML_PATH.read_text(encoding="utf-8").replace("__TOKEN__", TOKEN)
            body = html.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif url.path == "/api/state":
            self.send_json(APP.state())
        elif url.path == "/api/chat":
            data = APP.store.get(q.get("id", ""))
            self.send_json({"display": data["display"], "title": data["title"]} if data else {"error": "없는 대화"},
                           200 if data else 404)
        elif url.path == "/api/poll":
            job = APP.jobs.get(q.get("job", ""))
            if not job:
                self.send_json({"error": "없는 작업"}, 404)
                return
            self.send_json({"events": job.since(int(q.get("since", 0))), "done": job.done})
        else:
            self.send_json({"error": "not found"}, 404)

    def do_POST(self):
        if not self.guard():
            return
        path, b = urlparse(self.path).path, self.body()
        if path == "/api/new":
            self.send_json({"id": APP.store.create()})
        elif path == "/api/delete":
            APP.store.delete(b.get("id", ""))
            self.send_json({"ok": True})
        elif path == "/api/send":
            text = (b.get("text") or "").strip()
            if not text or not APP.store.get(b.get("chat_id", "")):
                self.send_json({"error": "빈 메시지이거나 없는 대화"}, 400)
                return
            try:
                self.send_json({"job": APP.send(b["chat_id"], text).id})
            except RuntimeError:
                self.send_json({"error": "다른 작업이 진행 중입니다."}, 409)
        elif path == "/api/confirm":
            job = APP.jobs.get(b.get("job", ""))
            slot = job.pending.get(b.get("id", "")) if job else None
            if slot:
                slot[1] = bool(b.get("ok"))
                slot[0].set()
            self.send_json({"ok": bool(slot)})
        elif path == "/api/stop":
            APP.assistant.cancel = True
            job = APP.current
            if job:  # 확인 대기 중이면 거절로 풀어 준다
                for slot in job.pending.values():
                    slot[0].set()
            self.send_json({"ok": True})
        elif path == "/api/settings":
            if b.get("mode") in ("ask", "safe", "auto"):
                APP.assistant.mode = b["mode"]
            if b.get("workdir"):
                try:
                    J.set_workdir(b["workdir"])
                except OSError as e:
                    self.send_json({"error": f"폴더를 열 수 없습니다: {e}"}, 400)
                    return
            self.send_json(APP.state())
        else:
            self.send_json({"error": "not found"}, 404)


def main() -> None:
    global APP
    url = f"http://127.0.0.1:{PORT}"
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:  # 이미 켜져 있으면 브라우저만 연다
        print(f"JARVIS가 이미 실행 중입니다: {url}")
        webbrowser.open(url)
        return
    if len(sys.argv) > 1:
        J.set_workdir(sys.argv[1])
    APP = App()
    if not APP.check_ollama():
        print(f"주의: {APP.ollama_error}")
    print(f"JARVIS 채팅 화면: {url}  (이 창을 닫으면 JARVIS가 꺼집니다)")
    if not os.environ.get("JARVIS_NO_BROWSER"):
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("종료합니다.")


if __name__ == "__main__":
    main()
