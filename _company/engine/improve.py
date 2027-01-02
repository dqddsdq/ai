"""🛠️ 자기 개선: AI 가 제안 → 개발 AI 가 '복사본'에서 고침 → 자동 검사 → 사장님 확인 → 적용(자동 백업, 되돌리기 가능)

안전 규칙
- 원본은 사장님이 [적용]을 누르기 전까지 절대 바뀌지 않아요. 수정은 _cache/improve/<id>/ 복사본에서만.
- 개발 AI 는 Read·Edit·Write·Grep·Glob 만 쓸 수 있어요 (명령 실행·인터넷 없음).
- 보호 파일(키·도구 허용 목록·도구 설치·이 파일)을 건드린 변경안은 자동 거부.
- 적용 전 원본을 _cache/backups/<id>/ 에 백업 → [되돌리기]로 복구.
- Git 이 없어도 동작 (파일 복사 방식).
"""

from __future__ import annotations

import difflib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import providers as pv
from .agents import COMPANY_DIR, SHARED_DIR

WORK_ROOT = COMPANY_DIR / "_cache" / "improve"
BACKUP_ROOT = COMPANY_DIR / "_cache" / "backups"
HISTORY = SHARED_DIR / "improvements.json"
EDITABLE_DIRS = ("engine", "_agents", "_shared")
# 🔒 절대 못 고치는 파일 = 개인정보·키 + 계좌 관련 + 그걸 지키는 장치만 (그 외는 전부 자동 개선 가능)
#   키: .env · tools.py(키 저장) · tools_catalog.json(설치 허용 목록)
#   계좌: toss.py(주문 생성·취소만·미수 차단·사장님 주식 보호) · autotrade.json(실전 모드 설정) · notify.py(폰으로 계좌 조작)
#   지키는 장치: improve.py(이 목록·적용 절차) · selftest.py(계좌 규칙 검사) · guard.py(자동 되돌리기) · __init__/__main__(검사 우회 방지)
PROTECTED = {".env", "engine/tools.py", "_shared/tools_catalog.json",
             "engine/toss.py", "engine/coinlive.py", "engine/coinone_ro.py", "_shared/autotrade.json", "engine/notify.py",
             "engine/improve.py", "engine/selftest.py", "engine/guard.py", "engine/gitsync.py", "engine/__init__.py", "engine/__main__.py",
             "_shared/improvements.json", "_shared/tool_requests.json"}
# ⚠️ 고칠 수 있지만 조심할 매매 코드: 사장님 승인 + 자체 점검(돈 이동·실전 켜기·미수·정지 규칙) 통과해야 적용
TRADING = {"engine/autotrade.py", "engine/tradelearn.py", "engine/picker.py", "engine/shadow.py", "engine/backtest.py", "engine/news.py",
           "engine/chart.py", "engine/dart.py", "engine/coin.py"}
SKIP = {"__pycache__", "archive"}
RUNTIME = {"_shared/improvements.json", "_shared/tool_requests.json", "_shared/autotrade.json"}   # 실행 중 계속 바뀌는 기록 파일 (복사·비교 안 함)
TEXT_EXT = {".py", ".md", ".json", ".html", ".txt", ".js", ".css"}
ASSETS = ("engine/web/app.ico",)   # 복사본에 같이 넣는 그림 파일 (텍스트 아니라 비교 안 함)
TIMEOUT = 900
_lock = threading.Lock()

IMPROVE_GUIDE = """[자기 개선 제안]
당신의 지시문(prompt.md)·설정·이 앱의 코드 때문에 사장님 요청을 제대로 못 했다면, 답 맨 마지막 줄에
[[IMPROVE: 무엇을 어떻게 바꾸면 좋을지 | 왜 필요한지]] 를 쓸 수 있어요. 검사(자체 점검·시나리오)를 통과한 변경은 승인 없이 장 밖 시간에 자동 적용되고(문제 생기면 자동 되돌리기) 사장님께는 보고만 가요. 실패하면 20분 뒤 자동으로 다시 해요. 보호 파일(키·계좌·안전장치)은 어떤 경우에도 못 바꿔요.
정말 필요할 때만, 한 번에 하나. 보안·키·도구 설치 규칙을 약하게 바꾸자는 제안은 하지 마세요."""

DEV_PROMPT = """너는 이 PC에서 돌아가는 '1인 기업 AI' 앱의 개발자다. 지금 작업 폴더는 앱의 복사본이다.
요청에 맞게 필요한 파일만 최소한으로 고쳐라. 원본이 아니니 안심하고 고치되, 앱이 계속 켜지도록 조심해라.

구조: engine/ (파이썬 엔진, web/index.html 은 화면), _agents/<팀>/ (prompt.md 지시문, team.json 팀 설정),
_shared/ (settings.json 설정, goals.md·decisions.md·identity.md 회사 메모리). engine/README.md 에 전체 설명이 있다.

규칙:
- 아래 파일은 절대 수정·삭제하지 마라: {protected}
- 보안 장치(로컬 접속 제한, 도구 허용 목록, 키 보관, 승인 절차)를 약하게 만들지 마라. 그런 요청이면 고치지 말고 이유만 써라.
- 매매 코드({trading})는 고쳐도 된다. 단 절대 하지 마라: 돈 이동·출금·이체, 토스 API 직접 호출(꼭 engine/toss.py 함수만),
  채팅·텔레그램·자동으로 실전 켜기, 미수·신용(현금 주문 가능 금액만), 사장님이 직접 산 주식·직접 낸 주문 건드리기,
  손실 한도·정지·'정지 풀기는 화면 버튼만' 약하게 하기, 설정 허용 범위 넓히기. 적용 전에 자체 점검이 돌아서 어기면 막힌다.
- 새 외부 패키지·인터넷 주소를 추가해야 하면 고치지 말고 필요하다고만 써라.
- 주석은 한국어로 짧게.
- 다 고친 뒤 마지막에 사장님이 읽을 요약을 한국어로 3~6줄: 무엇을 왜 바꿨는지, 적용 후 앱을 다시 켜야 하는지(코드 수정이면 '다시 켜야 함', 지시문·설정만이면 '바로 적용').

요청:
{request}"""


# ── 기록 ──────────────────────────────────────────────────────────────────
def _load() -> list[dict]:
    try:
        return json.loads(HISTORY.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def _save(rows: list[dict]) -> None:
    HISTORY.write_text(json.dumps(rows[-100:], ensure_ascii=False, indent=1), encoding="utf-8")


def _update(job_id: str, **fields) -> dict | None:
    with _lock:
        rows = _load()
        for r in rows:
            if r["id"] == job_id:
                r.update(fields)
                _save(rows)
                return r
    return None


def history() -> list[dict]:
    return list(reversed(_load()))


def get(job_id: str) -> dict | None:
    return next((r for r in _load() if r["id"] == job_id), None)


def create(request: str, why: str = "", team: str = "사장님") -> dict:
    job = {"id": datetime.now().strftime("%Y%m%d-%H%M%S-") + os.urandom(2).hex(), "request": request.strip()[:2000],
           "why": why.strip()[:500], "team": team, "status": "proposed", "time": datetime.now().isoformat(timespec="seconds")}
    with _lock:
        rows = _load()
        rows.append(job)
        _save(rows)
    return job


def find_proposals(reply: str) -> list[tuple[str, str]]:
    import re

    return [(m.group(1).strip(), (m.group(2) or "").strip())
            for m in re.finditer(r"\[\[IMPROVE:\s*([^|\]]+?)\s*(?:\|\s*([^\]]*?))?\s*\]\]", reply)][:1]


# ── 복사본 만들기 / 비교 ──────────────────────────────────────────────────
def _files(root: Path) -> dict[str, Path]:
    out = {}
    for d in EDITABLE_DIRS:
        base = root / d
        if not base.exists():
            continue
        for f in base.rglob("*"):
            rel = f.relative_to(root).as_posix()
            if f.is_file() and not (set(f.relative_to(root).parts) & SKIP) and f.suffix in TEXT_EXT and rel not in RUNTIME:
                out[rel] = f
    return out


def _make_sandbox(job_id: str) -> Path:
    """복사본(box) + 만든 순간의 스냅샷(base). 비교는 base 기준 → 개발 AI 가 실제로 바꾼 것만 '변경'으로 잡힘."""
    box, base = WORK_ROOT / job_id, WORK_ROOT / f"{job_id}.base"
    for d in (box, base):
        if d.exists():
            shutil.rmtree(d)
    for rel, src in _files(COMPANY_DIR).items():
        for root in (box, base):
            dst = root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    for rel in ASSETS:   # 🖼️ 그림 파일(.ico 등)은 비교·수정 대상은 아니지만 자체 점검이 확인하므로 복사본에만 넣음
        src = COMPANY_DIR / rel
        if src.is_file():
            (box / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, box / rel)
    return box


def changes(job_id: str) -> list[dict]:
    box, base = WORK_ROOT / job_id, WORK_ROOT / f"{job_id}.base"
    orig, new = _files(base), _files(box)
    out = []
    for rel in sorted(set(orig) | set(new)):
        a = orig[rel].read_text(encoding="utf-8", errors="replace") if rel in orig else ""
        b = new[rel].read_text(encoding="utf-8", errors="replace") if rel in new else ""
        if a == b:
            continue
        diff = "".join(difflib.unified_diff(a.splitlines(True), b.splitlines(True), f"원본/{rel}", f"수정/{rel}", n=2))
        out.append({"path": rel, "status": "added" if rel not in orig else "deleted" if rel not in new else "modified",
                    "protected": rel in PROTECTED, "trading": rel in TRADING, "diff": diff[:20000],
                    "plus": sum(1 for l in diff.splitlines() if l.startswith("+") and not l.startswith("+++")),
                    "minus": sum(1 for l in diff.splitlines() if l.startswith("-") and not l.startswith("---"))})
    return out


def _clean_box(box: Path) -> None:
    """검사 전에 복사본 정리: 비교 대상이 아닌 파일(캐시 .pyc·실행 파일·폴더 밖 파일)은 지움 → 검사를 속이는 파일 방지"""
    keep = set(_files(box).values())
    for f in sorted(box.rglob("*"), reverse=True):
        top = f.relative_to(box).parts[0]
        if f.is_file() and (top not in EDITABLE_DIRS or f not in keep):
            f.unlink(missing_ok=True)
        elif f.is_dir() and (top not in EDITABLE_DIRS or "__pycache__" in f.parts) and not any(f.iterdir()):
            f.rmdir()


def _env() -> dict:
    e = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    e.update(PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
    return e


def _checks(box: Path, files: list[dict]) -> list[dict]:
    res = []
    _clean_box(box)
    if any(f["protected"] for f in files):
        res.append({"name": "보호 파일", "ok": False, "detail": "보호 파일을 건드려서 적용할 수 없어요: "
                    + ", ".join(f["path"] for f in files if f["protected"])})
    tr = [f["path"] for f in files if f.get("trading")]
    if tr:
        res.append({"name": "⚠️ 매매 코드 변경", "ok": not any(f["status"] == "deleted" for f in files if f.get("trading")),
                    "detail": "매매 코드가 바뀌어요: " + ", ".join(tr) + " — 자체 점검 통과해야 적용 · 적용 후 [되돌리기] 가능 · 처음엔 가상 매매로 확인 추천"})
    py = [f for f in files if f["path"].endswith(".py") and f["status"] != "deleted"]
    if py:
        bad = []
        for f in py:
            r = subprocess.run([sys.executable, "-m", "py_compile", str(box / f["path"])], capture_output=True, text=True)
            if r.returncode:
                bad.append(f"{f['path']}: {(r.stderr or '').strip()[-200:]}")
        res.append({"name": "파이썬 문법", "ok": not bad, "detail": "; ".join(bad) or f"{len(py)}개 파일 통과"})
        r = subprocess.run([sys.executable, "-c", "import engine.web, engine.team, engine.providers"],
                           cwd=box, capture_output=True, text=True, timeout=120, env=_env())
        res.append({"name": "앱 불러오기", "ok": r.returncode == 0, "detail": "정상" if r.returncode == 0 else (r.stderr or "")[-300:]})
        r = subprocess.run([sys.executable, "-B", "-m", "engine.selftest"], cwd=box, capture_output=True, text=True, timeout=180, env=_env())
        tail = (r.stdout or "").strip().splitlines()[-1:] or [""]
        res.append({"name": "자체 점검 (매매·안전 규칙)", "ok": r.returncode == 0,
                    "detail": tail[0] if r.returncode == 0 else ((r.stdout or "") + (r.stderr or ""))[-400:]})
        if (COMPANY_DIR / "tests" / "scenarios.py").exists():   # 🧪 매매 흐름 시나리오 (원본 tests 폴더를 복사본에 넣어서 — 개발 AI 가 못 고침)
            shutil.rmtree(box / "tests", ignore_errors=True)
            shutil.copytree(COMPANY_DIR / "tests", box / "tests", ignore=shutil.ignore_patterns("__pycache__"))
            r = subprocess.run([sys.executable, "-B", "-m", "tests.scenarios"], cwd=box, capture_output=True, text=True, timeout=600, env=_env())
            tail = (r.stdout or "").strip().splitlines()[-1:] or [""]
            res.append({"name": "매매 흐름 시나리오 (가짜 토스로 사고팔기)", "ok": r.returncode == 0,
                        "detail": tail[0] if r.returncode == 0 else ((r.stdout or "") + (r.stderr or ""))[-400:]})
    for f in files:
        if f["path"].endswith(".json") and f["status"] != "deleted":
            try:
                json.loads((box / f["path"]).read_text(encoding="utf-8"))
            except json.JSONDecodeError as e:
                res.append({"name": f"JSON 형식 ({f['path']})", "ok": False, "detail": str(e)})
    if any(f["path"].endswith(".html") for f in files) and shutil.which("node"):
        import re

        html = (box / "engine/web/index.html").read_text(encoding="utf-8")
        m = re.search(r"<script>([\s\S]*)</script>", html)
        if m:
            fd, name = tempfile.mkstemp(suffix=".js")
            os.close(fd)   # 윈도우: 열린 채로 두면 node 가 읽거나 지울 때 '다른 프로세스가 사용 중' 오류
            tmp = Path(name)
            tmp.write_text(m.group(1), encoding="utf-8")
            try:
                r = subprocess.run(["node", "--check", str(tmp)], capture_output=True, text=True, timeout=60)
            finally:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass   # 못 지워도 검사는 계속 (임시 폴더라 윈도우가 나중에 정리)
            res.append({"name": "화면 스크립트 문법", "ok": r.returncode == 0, "detail": "정상" if r.returncode == 0 else r.stderr[-300:]})
    if not files:
        res.append({"name": "변경 사항", "ok": False, "detail": "바뀐 파일이 없어요"})
    elif not any(not c["ok"] for c in res):
        res.insert(0, {"name": "보호 파일", "ok": True, "detail": "보호 파일은 건드리지 않음"})
    return res


# ── 개발 AI 실행 ──────────────────────────────────────────────────────────
def run(job_id: str, on_text=None, on_activity=None, model: str | None = None) -> dict:
    job = get(job_id)
    if not job:
        raise pv.ProviderError("없는 개선 요청이에요")
    exe = pv.claude_cli()
    if not exe:
        raise pv.ProviderError("Claude Code 가 없어서 변경안을 만들 수 없어요")
    _update(job_id, status="working", started=datetime.now().isoformat(timespec="seconds"))
    box = _make_sandbox(job_id)
    prompt = DEV_PROMPT.format(protected=", ".join(sorted(PROTECTED)), trading=", ".join(sorted(TRADING)), request=job["request"] + (f"\n(이유: {job['why']})" if job.get("why") else ""))
    cmd = [exe, "-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
           "--tools", "Read,Edit,Write,Grep,Glob", "--allowedTools", "Read,Edit,Write,Grep,Glob",
           "--permission-mode", "acceptEdits", "--no-session-persistence", "--strict-mcp-config", "--settings", pv.NO_USER_PLUGINS]
    if model and model.split(":", 1)[-1] not in ("", "default", "claudecode"):
        cmd += ["--model", model.split(":", 1)[-1]]
    err_file = tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err_file, text=True,
                            encoding="utf-8", errors="replace", cwd=box, env=pv.cli_env(),   # API 키 안 섞이게 (403 방지)
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    timer = threading.Timer(TIMEOUT, proc.kill)
    timer.daemon = True
    timer.start()
    try:
        proc.stdin.write(prompt)
        proc.stdin.close()
        streamed, final, is_error = pv._read_stream_json(proc.stdout, on_text, on_activity)
        proc.wait(timeout=30)
    finally:
        timer.cancel()
        if proc.poll() is None:
            proc.kill()
    err_file.seek(0)
    err = err_file.read()[-400:]
    err_file.close()   # 윈도우: 안 닫으면 개선할 때마다 임시 파일 핸들이 남음
    if proc.returncode or is_error:
        msg = (final or err or "개발 AI 오류")
        if pv.is_forbidden(msg):   # 403: 저장 토큰을 빼고 다음 자동 재시도는 PC 로그인으로
            retry = pv.note_forbidden(msg)
            msg += (" → 저장된 Claude 토큰을 빼고 20분 뒤 PC 로그인으로 다시 해요" if retry else pv.FORBIDDEN_HINT)
        _update(job_id, status="failed", summary=msg[:1000])
        raise pv.ProviderError(f"개발 AI 오류: {msg[:400]}")
    files = changes(job_id)
    checks = _checks(box, files)
    ok = all(c["ok"] for c in checks)
    _update(job_id, status="ready" if ok else "blocked", summary=(final or streamed).strip()[:3000],
            files=[{k: v for k, v in f.items() if k != "diff"} for f in files], checks=checks)
    return {**get(job_id), "files": files, "checks": checks, "ok": ok}


def apply(job_id: str) -> dict:
    job = get(job_id)
    if not job or job.get("status") != "ready":
        return {"ok": False, "message": "적용할 수 있는 상태가 아니에요 (검사 통과한 변경안만 적용돼요)"}
    files = changes(job_id)
    if any(f["protected"] for f in files):
        return {"ok": False, "message": "보호 파일이 포함돼 있어 적용하지 않았어요"}
    box, base, backup = WORK_ROOT / job_id, WORK_ROOT / f"{job_id}.base", BACKUP_ROOT / job_id
    # 충돌 확인: 변경안을 만드는 동안 원본도 바뀌었으면(예: AI 기억 추가) 덮어쓰지 않음
    conflicts = []
    for f in files:
        cur, snap = COMPANY_DIR / f["path"], base / f["path"]
        cur_txt = cur.read_text(encoding="utf-8", errors="replace") if cur.exists() else None
        snap_txt = snap.read_text(encoding="utf-8", errors="replace") if snap.exists() else None
        if cur_txt != snap_txt:
            conflicts.append(f["path"])
    if conflicts:
        _update(job_id, status="conflict")
        return {"ok": False, "message": "변경안을 만드는 동안 원본도 바뀌어서 덮어쓰지 않았어요: " + ", ".join(conflicts)
                + " — [버리기] 후 다시 만들어 주세요"}
    backup.mkdir(parents=True, exist_ok=True)
    manifest = []
    for f in files:
        src, dst = box / f["path"], COMPANY_DIR / f["path"]
        if dst.exists():
            (backup / f["path"]).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dst, backup / f["path"])
        m_ = {"path": f["path"], "existed": dst.exists()}
        if f["status"] == "deleted":
            dst.unlink(missing_ok=True)
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            m_["after"] = _sha(dst)   # 적용 직후 모양 (되돌릴 때 그 뒤에 또 바뀌었는지 확인)
        manifest.append(m_)
    (backup / "_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    code = any(f["path"].startswith("engine/") for f in files)
    _update(job_id, status="applied", applied=datetime.now().isoformat(timespec="seconds"), needs_restart=code)
    return {"ok": True, "needs_restart": code,
            "message": f"{len(files)}개 파일 적용 완료" + (" — 코드가 바뀌어서 'AI 시작.bat' 을 다시 켜야 해요" if code else " — 바로 적용돼요")}


def _sha(p: Path) -> str:
    import hashlib
    try:
        return hashlib.sha256(p.read_bytes()).hexdigest()[:16]
    except OSError:
        return ""


def rollback(job_id: str, force: bool = False) -> dict:
    backup = BACKUP_ROOT / job_id
    try:
        manifest = json.loads((backup / "_manifest.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {"ok": False, "message": "백업이 없어서 되돌릴 수 없어요"}
    later = [m["path"] for m in manifest if m.get("after") and _sha(COMPANY_DIR / m["path"]) != m["after"]]
    if later and not force:   # 이 개선 뒤에 같은 파일이 또 바뀜 → 통째로 되돌리면 그 뒤 변경까지 사라짐
        newer = [r["request"][:40] for r in _load() if r.get("status") == "applied" and r["id"] != job_id
                 and (r.get("applied") or "") > (get(job_id) or {}).get("applied", "")
                 and any(f.get("path") in later for f in r.get("files") or [])]
        return {"ok": False, "message": "이 개선 뒤에 같은 파일이 또 바뀌어서(" + ", ".join(later)[:120] + ") 그대로 되돌리면 그 뒤 변경도 같이 사라져요"
                + (" — 먼저 더 최근 개선부터 되돌려 주세요: " + " / ".join(newer[:3]) if newer else " (GitHub 새 코드로 바뀐 것 — 되돌리지 않는 게 안전해요)")}
    for m in manifest:
        dst = COMPANY_DIR / m["path"]
        if m["existed"]:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(backup / m["path"], dst)
        else:
            dst.unlink(missing_ok=True)
    code = any(m["path"].startswith("engine/") for m in manifest)
    _update(job_id, status="rolled_back", rolled_back=datetime.now().isoformat(timespec="seconds"))
    return {"ok": True, "message": "원래대로 되돌렸어요" + (" — 'AI 시작.bat' 을 다시 켜야 해요" if code else "")}


def discard(job_id: str) -> dict:
    shutil.rmtree(WORK_ROOT / job_id, ignore_errors=True)
    shutil.rmtree(WORK_ROOT / f"{job_id}.base", ignore_errors=True)
    _update(job_id, status="discarded")
    return {"ok": True}


# ── 🤖 자동 개선: 팀이 제안하면 → 고치고 → 검사 통과하면 적용 → 앱 다시 켜기 → 안 되면 자동 되돌림 ──
AUTO_FILE = COMPANY_DIR / "_cache" / "improve_auto.json"     # _cache 라 개발 AI 가 못 건드림
VERIFY = COMPANY_DIR / "_cache" / "improve_verify.json"      # engine/guard.py 와 같이 씀
ROLLED = COMPANY_DIR / "_cache" / "improve_rolled_back.json"
AUTO_DAILY_MAX = 6      # 하루 '적용 성공' 횟수 (검사 실패·보류는 안 셈)
AUTO_DAILY_TRY = 12     # 하루 시도 횟수 (개발 AI 사용량 한도)
AUTO_RETRY = 2         # 실패한 개선은 자동으로 이만큼 더 시도 (처음 1번 + 다시 2번)
AUTO_FRESH_DAYS = 7     # 이 기간 안의 제안·변경안만 자동으로 (오래된 건 상황이 바뀌었을 수 있음)
STALE_SEC = TIMEOUT + 300   # 이보다 오래 '작업 중'이면 앱이 꺼지면서 멈춘 것


def auto_on() -> bool:
    try:
        return bool(json.loads(AUTO_FILE.read_text(encoding="utf-8")).get("on", True))
    except (OSError, ValueError):
        return True   # 사장님이 '전부 자동'을 고르셔서 기본 켜짐


def set_auto(on: bool) -> dict:
    AUTO_FILE.parent.mkdir(parents=True, exist_ok=True)
    AUTO_FILE.write_text(json.dumps({"on": bool(on)}), encoding="utf-8")
    return {"ok": True, "on": bool(on), "message": "자동 개선 켜짐 — 검사 통과하면 승인 없이 적용돼요" if on else "자동 개선 꺼짐 — 변경안은 사장님이 [적용]을 눌러야 해요"}


def _notify(text: str, log) -> None:
    log(text)
    try:
        from . import notify
        notify.send(text)
    except Exception:
        pass


def boot_check(log, restart) -> None:
    """앱이 켜질 때: ① 지킴이가 되돌렸으면 알림 ② 자동 개선 직후면 자체 점검 → 실패면 되돌리고 다시 켜기, 3분 잘 돌면 확정"""
    if ROLLED.exists():
        try:
            m = json.loads(ROLLED.read_text(encoding="utf-8"))
            _notify(f"🛟 자동 개선 '{m.get('request', '')[:50]}' 뒤로 앱이 제대로 안 켜져서 원래대로 되돌렸어요", log)
        except (OSError, ValueError):
            pass
        ROLLED.unlink(missing_ok=True)
    try:
        mark = json.loads(VERIFY.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    from . import selftest
    try:
        _, n_all, fails = selftest.run(verbose=False)
    except Exception as e:
        fails, n_all = [f"{type(e).__name__}: {e}"], 0
    if fails:
        rollback(mark["job"], force=True)
        VERIFY.unlink(missing_ok=True)
        _notify(f"🛟 자동 개선 '{mark.get('request', '')[:50]}' 적용 뒤 자체 점검 실패({fails[0][:80]}) → 되돌리고 다시 켜요", log)
        restart()
        return

    def confirm():
        time.sleep(180)
        if VERIFY.exists():
            VERIFY.unlink(missing_ok=True)
            _notify(f"✅ 자동 개선 확정: '{mark.get('request', '')[:60]}' (자체 점검 {n_all}개 통과 · 3분 정상 작동)", log)
    threading.Thread(target=confirm, daemon=True, name="improve-confirm").start()


def _today_auto(key: str = "auto_ok") -> int:
    """오늘 자동 개선 횟수 — key='auto_ok' 적용 성공 · 'auto_at' 시도"""
    day = datetime.now().strftime("%Y-%m-%d")
    return sum(1 for r in _load() if (r.get(key) or "").startswith(day))


def clear_stale(now: datetime | None = None) -> list[str]:
    """작업 도중 앱이 꺼져 '작업 중'으로 남은 것 → '실패(중단됨)' 로 정리 (안 하면 자동 개선이 영영 대기)"""
    cutoff = ((now or datetime.now()) - timedelta(seconds=STALE_SEC)).isoformat(timespec="seconds")
    out = []
    with _lock:
        rows = _load()
        for r in rows:
            if r.get("status") == "working" and (r.get("started") or r.get("time") or "") < cutoff:
                r["status"] = "failed"
                r["summary"] = ((r.get("summary") or "") + "\n중단됨 — 작업 중에 앱이 꺼졌어요. 20분 뒤 자동으로 다시 해요").strip()
                out.append(r["id"])
        if out:
            _save(rows)
    return out


def market_busy(now: datetime | None = None) -> list[str]:
    """지금 장(프리장 포함)이 열린 시장 — 자동 개선은 재시작이 있을 수 있어 장중엔 시작 안 함"""
    try:
        from . import autotrade as at, picker
        c = at.config()
        return [m for m in ("KR", "US") if picker.session_minutes(m, now, extended=at._ext(m, c)) is not None]
    except Exception:
        return []


def auto_once(log, restart) -> str:
    """자동 개선 한 번: 켜져 있고 다른 작업이 없으면 팀 제안 하나를 고치고 → 검사 → 적용 → (코드면) 다시 켜기"""
    if not auto_on():
        return "꺼짐"
    if _busy[0]:
        return "다른 작업 중"
    if VERIFY.exists():
        return "확인 중"
    for jid in clear_stale():
        log(f"🛠️ 멈춰 있던 개선 작업 정리: {jid} (작업 중에 앱이 꺼졌어요)")
    rows = _load()
    if any(r.get("status") == "working" for r in rows):
        return "다른 작업 중"
    if _today_auto() >= AUTO_DAILY_MAX or _today_auto("auto_at") >= AUTO_DAILY_TRY:
        return "오늘 한도"
    if market_busy():
        return "장 중"
    cutoff = (datetime.now() - timedelta(days=AUTO_FRESH_DAYS)).isoformat(timespec="seconds")
    # ① 이미 만들어져 검사까지 통과하고 [적용] 만 기다리는 변경안 → 승인 없이 바로 적용 (보호 파일은 apply 가 막음)
    ready = next((r for r in rows if r.get("status") == "ready" and not r.get("auto_ok") and not r.get("auto_skip")
                  and (r.get("time") or "") >= cutoff), None)
    if ready:
        job = ready
        _update(job["id"], auto_at=datetime.now().isoformat(timespec="seconds"))
        log(f"🤖🛠️ 승인 기다리던 변경안 자동 적용: {job['request'][:50]}")
        res = {**job, "files": changes(job["id"]), "checks": job.get("checks") or [], "ok": True}
    else:
        job = next((r for r in rows if r.get("status") == "proposed" and not r.get("auto_at") and r.get("time", "") >= cutoff), None)
        if not job:   # 🔁 실패(앱 꺼짐·검사 실패·원본 바뀜)한 건 20분 뒤 자동으로 다시 (최대 AUTO_RETRY 번)
            wait = (datetime.now() - timedelta(minutes=20)).isoformat(timespec="seconds")
            job = next((r for r in rows if r.get("status") in ("failed", "blocked", "conflict") and int(r.get("tries") or 1) <= AUTO_RETRY
                        and (r.get("time") or "") >= cutoff and (r.get("auto_at") or "") <= wait and not r.get("no_retry")), None)
        if not job:
            return "제안 없음"
        _update(job["id"], auto_at=datetime.now().isoformat(timespec="seconds"), tries=int(job.get("tries") or 0) + 1)
        log(f"🤖🛠️ 자동 개선 시작: {job['request'][:50]}")
        try:
            res = run(job["id"])
        except Exception as e:
            _notify(f"🛠️ 자동 개선 실패: '{job['request'][:40]}' — {str(e)[:120]}", log)
            return "실패"
    return finish(job, res, log, restart)


_busy = [False]   # 화면에서 바로 만드는 중이면 자동 개선이 끼어들지 않게


def finish(job: dict, res: dict, log, restart) -> str:
    """만든 변경안 → 검사 통과면 승인 없이 바로 적용 → GitHub 올리기 → 사장님께 보고만 (실패면 자동 재시도 예정이라고 보고)"""
    if not res["ok"]:
        bad = next((c for c in res["checks"] if not c["ok"]), {})
        more = int(get(job["id"]).get("tries") or 1) <= AUTO_RETRY if get(job["id"]) else False
        _notify(f"🛠️ 개선 검사 실패 ({bad.get('name', '')}): '{job['request'][:50]}' — " + ("20분 뒤 자동으로 다시 해요" if more else "자동 재시도 끝, 그대로 둘게요"), log)
        return "검사 실패"
    r = apply(job["id"])
    if not r.get("ok"):
        _update(job["id"], auto_skip=datetime.now().isoformat(timespec="seconds"))   # 같은 걸 매분 다시 시도하지 않게
        _notify(f"🛠️ 자동 개선 적용 안 됨: {r.get('message', '')[:120]}", log)
        return "적용 안 됨"
    _update(job["id"], auto_ok=datetime.now().isoformat(timespec="seconds"))
    try:   # 🔄 GitHub 에도 올리기 (연결돼 있을 때만 · 코드만)
        from . import gitsync
        if gitsync.enabled():
            log("🔄 " + gitsync.push(f"자동 개선: {job['request'][:60]}")["message"])
    except Exception as e:
        log(f"🔄 GitHub 올리기 오류: {type(e).__name__}: {e}")
    files = ", ".join(f["path"] for f in res["files"])[:150]
    trading = any(f.get("trading") for f in res["files"])
    _notify(f"🤖🛠️ 개선 적용 완료 (보고): '{job['request'][:60]}'\n파일: {files}" + ("\n⚠️ 매매 코드가 바뀌었어요" if trading else "")
            + "\n이상하면 🛠️ 화면에서 [되돌리기]만 누르세요", log)
    if r.get("needs_restart"):
        VERIFY.write_text(json.dumps({"job": job["id"], "request": job["request"][:200], "boots": 0,
                                      "t": datetime.now().isoformat(timespec="seconds")}, ensure_ascii=False), encoding="utf-8")
        restart()
        return "적용 · 다시 켜기"
    return "적용"


def auto_worker(log, restart) -> None:
    """1분마다 auto_once (절대 안 죽음)"""
    while True:
        time.sleep(60)
        try:
            auto_once(log, restart)
        except Exception as e:
            log(f"🛠️ 자동 개선 오류: {type(e).__name__}: {e}")
