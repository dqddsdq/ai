"""🔄 GitHub 동기화 (잠긴 파일) — PC 코드와 GitHub 저장소를 같게 유지.

- 올리기: 자동 개선이 적용되면 바로 + 1시간마다 → **코드만** (engine 폴더 · 자동매매 팀 지시문) 커밋·푸시
- 받기: 1시간마다 GitHub 에 새 코드가 있으면 받고 → 자체 점검 → 통과하면 앱 다시 켜기, 실패하면 받기 전으로 되돌림
- 절대 안 올라가는 것: .env(키) · _cache(학습·계좌 기록·봇 장부) · autotrade.json(설정) · 대화 기록 · 옛 공부 노트 등
  (올릴 폴더를 아래 SYNC_PATHS 로 정해 놓고 그것만 add — 다른 파일은 손대지 않음)
- 준비: '깃허브 연결.bat' 한 번 (Git for Windows 필요, 처음 올릴 때 브라우저로 GitHub 로그인)
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime

from .agents import COMPANY_DIR

ROOT = COMPANY_DIR.parent                      # 저장소 맨 위 (ai 폴더)
BRANCH = "claude/build-ai-qnubm7"
REMOTE = "sync"                                # '깃허브 연결.bat' 이 만든 원격 이름 (원래 있던 origin 은 안 건드림)
URL = "https://github.com/dqddsdq/ai.git"
SYNC_PATHS = ["_company/engine", "_company/tests", "_company/_agents/trader/prompt.md", "_company/_agents/trader/goal.md",
              "_company/_agents/trader/team.json", "_company/requirements.txt",
              "_company/reports"]   # 📊 성적 요약 (% 만 · 금액·잔고·계좌 없음 — 사장님 허락) → Claude 가 매일 읽고 개선
NEVER = (".env", "_cache/", "autotrade.json", "sessions/", "improvements.json", "tool_requests.json", "memory.md")
_lock = threading.Lock()
STATUS = {"last": "", "msg": "", "ok": None}
HOOK = {"log": print, "restart": None}   # worker 가 채움 — 성적 요약 올리기 등에서 받은 새 코드도 점검·다시 켜기 하려고


def git_exe() -> str | None:
    """git 위치 — PATH 에 없어도 윈도우 흔한 설치 위치까지 찾음 (앱을 Git 설치 전에 켰거나 GitHub Desktop 의 git 만 있을 때)"""
    exe = shutil.which("git")
    if exe:
        return exe
    if os.name != "nt":
        return None
    import glob
    pf, pf86, la = os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), os.environ.get("LOCALAPPDATA", "")
    cands = [os.path.join(pf, "Git", "cmd", "git.exe"), os.path.join(pf, "Git", "bin", "git.exe"), os.path.join(pf86, "Git", "cmd", "git.exe"),
             os.path.join(la, "Programs", "Git", "cmd", "git.exe")]
    if la:
        cands += sorted(glob.glob(os.path.join(la, "GitHubDesktop", "app-*", "resources", "app", "git", "cmd", "git.exe")), reverse=True)
    for c in cands:
        if c and os.path.isfile(c):
            d = os.path.dirname(c)
            if d not in os.environ.get("PATH", ""):
                os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")   # Claude Code 등 다른 도구도 찾게
            return c
    return None


def _git(*args, timeout: int = 120) -> tuple[int, str]:
    exe = git_exe()
    if not exe:
        return 127, "git 이 없어요 (Git for Windows 설치 필요)"
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0" if not sys.stdin or not sys.stdin.isatty() else "1"}
    try:
        r = subprocess.run([exe, *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.returncode, (r.stdout + r.stderr).strip()
    except subprocess.TimeoutExpired:
        return 124, "시간 초과"


def enabled() -> bool:
    return (ROOT / ".git").exists() and bool(git_exe()) and _git("remote", "get-url", REMOTE)[0] == 0


def _set(ok: bool, msg: str) -> dict:
    STATUS.update(last=datetime.now().strftime("%m-%d %H:%M"), msg=msg, ok=ok)
    return {"ok": ok, "message": msg}


def _staged_safe() -> list[str]:
    """올라갈 파일 중 키·기록이 섞였는지 마지막 확인 (섞였으면 그 파일은 빼고 경고)"""
    _, out = _git("diff", "--cached", "--name-only")
    bad = [f for f in out.splitlines() if any(n in f for n in NEVER)]
    for f in bad:
        _git("reset", "-q", "HEAD", "--", f)
    return bad


def push(reason: str = "PC 자동 개선") -> dict:
    """코드만 커밋 → GitHub 최신을 위에 받기(rebase) → 올리기"""
    if not enabled():
        return _set(False, "GitHub 연결 안 됨 — '깃허브 연결.bat' 을 한 번 실행해 주세요")
    with _lock:
        _git("add", "-A", "--", *[p for p in SYNC_PATHS if (ROOT / p).exists()])
        bad = _staged_safe()
        rc, out = _git("diff", "--cached", "--quiet")
        if rc == 1:   # 올릴 변경이 있음
            rc, out = _git("commit", "-q", "-m", f"{reason} ({datetime.now():%Y-%m-%d %H:%M})")
            if rc:
                return _set(False, f"커밋 실패: {out[-200:]}")
        # ⚠️ 예전엔 여기서 그냥 pull --rebase → 새 코드가 점검·다시 켜기 없이 섞여 들어왔음 (앱은 옛 코드로 계속 돎)
        rc, out = _git("fetch", "-q", REMOTE, BRANCH, timeout=180)
        if rc:
            return _set(False, f"GitHub 접속 실패 (인터넷·로그인 확인): {out[-200:]}")
        got = None
        _, behind = _git("rev-list", "--count", f"HEAD..{REMOTE}/{BRANCH}")
        if behind.strip() not in ("", "0"):
            got = _integrate(HOOK["log"])   # 새 코드 받기 → 자체 점검 → 실패면 되돌림
            if not got["ok"]:
                return _set(False, got["message"] + " — 그래서 이번엔 안 올렸어요")
        rc, out = _git("push", "-q", REMOTE, f"HEAD:{BRANCH}", timeout=180)
        if rc:
            _set(False, f"올리기 실패 (GitHub 로그인 필요할 수 있어요): {out[-200:]}")
        else:
            _set(True, "GitHub 에 올렸어요" + (f" (키·기록 파일 {len(bad)}개는 빼고)" if bad else "") + (f" · {got['message']}" if got else ""))
        res = {"ok": not rc, "message": STATUS["msg"]}
    if got:
        _after(got, HOOK["log"], HOOK["restart"])
    return res


def _take_github(log=print) -> str:
    """같은 곳이 달라 자동으로 못 합칠 때: PC 변경은 GitHub 백업 브랜치에 보관 → 코드 폴더만 GitHub 최신으로.
    코드 폴더(SYNC_PATHS) 밖의 파일(키·기록·설정·팀 기억)은 안 건드림. 백업 브랜치 이름(실패면 '')"""
    _git("rebase", "--abort"); _git("merge", "--abort")
    ts = datetime.now().strftime("%Y%m%d-%H%M")
    name = f"pc-backup/{ts}"
    rc, _ = _git("push", "-q", REMOTE, f"HEAD:refs/heads/{name}", timeout=180)
    if rc:
        return ""
    _git("branch", "-q", "-f", f"pc-backup-{ts}", "HEAD")   # PC 안에도 보관
    _git("reset", "-q", "--mixed", f"{REMOTE}/{BRANCH}")
    _git("checkout", f"{REMOTE}/{BRANCH}", "--", *[p for p in SYNC_PATHS if _git("cat-file", "-e", f"{REMOTE}/{BRANCH}:{p}")[0] == 0])
    log(f"🔄 충돌 → PC 변경은 GitHub '{name}' 에 보관하고 코드는 GitHub 최신으로")
    return name


def _engine_rev() -> str:
    _, out = _git("rev-parse", "HEAD")
    return out.strip()


def pull_and_check(log=print, restart=None) -> dict:
    """GitHub 에 새 코드가 있으면 받기 → 자체 점검 → 실패면 되돌림 · 성공하고 코드가 바뀌었으면 다시 켜기"""
    if not enabled():
        return _set(False, "GitHub 연결 안 됨")
    with _lock:
        rc, out = _git("fetch", "-q", REMOTE, BRANCH, timeout=180)
        if rc:
            return _set(False, f"받기 실패: {out[-200:]}")
        _, behind = _git("rev-list", "--count", f"HEAD..{REMOTE}/{BRANCH}")
        if behind.strip() in ("", "0"):
            if RUN_REV[0] and _engine_rev() != RUN_REV[0] and _code_changed(RUN_REV[0]):   # 받긴 했는데 앱은 아직 옛 코드 → 점검 후 다시 켜기
                got = _integrate(log, since=RUN_REV[0])
                _set(got["ok"], got["message"])
            else:
                return _set(True, "이미 최신이에요")
        else:
            got = _integrate(log)
            _set(got["ok"], got["message"])
    if got["ok"]:
        _after(got, log, restart)
    return {"ok": got["ok"], "message": got["message"]}


RUN_REV = [""]   # 앱이 켜질 때의 코드 버전 (worker 가 채움)


def _code_changed(rev: str) -> bool:
    rc, changed = _git("diff", "--name-only", rev, "HEAD")
    return not rc and any(f.startswith("_company/engine/") for f in changed.splitlines())


def _after(got: dict, log, restart) -> None:
    log("🔄 " + got["message"])
    try:
        from . import notify
        notify.send("🔄 " + got["message"])
    except Exception:
        pass
    if got.get("code") and restart:
        restart()


def _integrate(log=print, since: str = "") -> dict:
    """(잠금 잡은 채로 · fetch 끝난 뒤) GitHub 새 코드 합치기 → 자체 점검·시나리오 → 실패면 받기 전으로 되돌림
    since: 이미 받아 둔(점검 안 된) 코드면 그 전 버전 — 합치기는 건너뛰고 점검만"""
    if since:
        before, backup = since, ""
    else:
        before = _engine_rev()
        _git("add", "-A", "--", *[p for p in SYNC_PATHS if (ROOT / p).exists()])   # 내 쪽 변경은 먼저 커밋해서 안 잃게
        _staged_safe()
        if _git("diff", "--cached", "--quiet")[0] == 1:
            _git("commit", "-q", "-m", f"PC 변경 (받기 전 보관, {datetime.now():%Y-%m-%d %H:%M})")
        rc, out = _git("pull", "-q", "--rebase", "--autostash", REMOTE, BRANCH, timeout=180)
        backup = ""
        if rc:
            _git("rebase", "--abort")
            backup = _take_github(log)
            if not backup:
                return {"ok": False, "message": "새 코드와 PC 코드가 같은 곳이 달라서 못 합쳤고, PC 변경 백업 올리기도 실패했어요 — 지금 코드 그대로 계속 돌아요"}
    _, changed = _git("diff", "--name-only", before, "HEAD")
    code = any(f.startswith("_company/engine/") for f in changed.splitlines())
    r = subprocess.run([sys.executable, "-B", "-m", "engine.selftest"], cwd=COMPANY_DIR, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=300)
    if not r.returncode and (COMPANY_DIR / "tests" / "scenarios.py").exists():   # 🧪 매매 흐름 시나리오도
        r = subprocess.run([sys.executable, "-B", "-m", "tests.scenarios"], cwd=COMPANY_DIR, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=600)
    if r.returncode:
        if _git("reset", "-q", "--keep", before)[0] and backup:
            _git("reset", "-q", "--mixed", before)
            _git("checkout", before, "--", *[p for p in SYNC_PATHS if _git("cat-file", "-e", f"{before}:{p}")[0] == 0])
        tail = (r.stdout or "").strip().splitlines()[-1:] or [""]
        return {"ok": False, "message": f"받은 코드가 자체 점검·시나리오 시험에 실패해서 되돌렸어요 ({tail[0][:80]})"}
    n = len(changed.splitlines())
    msg = f"GitHub 새 코드 받음 ({n}개 파일)" + (" → 앱 다시 켜요" if code else "")
    if backup:
        code = True
        msg += f" · ⚠️ PC 자동 개선 변경이 겹쳐서 GitHub '{backup}' 에 보관했어요 — Claude 에게 '백업 합쳐줘' 라고 하면 합쳐요"
    return {"ok": True, "message": msg, "code": code}


def sync_now(log=print, restart=None) -> dict:
    """화면 버튼: 올리고 → 받기"""
    p = push("PC 변경")
    q = pull_and_check(log, restart)
    return {"ok": p["ok"] and q["ok"], "message": f"올리기: {p['message']} · 받기: {q['message']}"}


def worker(log=print, restart=None, every: int = 3600) -> None:
    """1시간마다 올리기·받기 (절대 안 죽음)"""
    HOOK.update(log=log, restart=restart)
    try:
        RUN_REV[0] = _engine_rev() if (ROOT / ".git").exists() and git_exe() else ""
    except Exception:
        pass
    time.sleep(120)
    while True:
        try:
            if enabled():
                p = push("PC 변경 (1시간마다)")
                if not p["ok"]:
                    log("🔄 " + p["message"])
                pull_and_check(log, restart)
        except Exception as e:
            log(f"🔄 GitHub 동기화 오류: {type(e).__name__}: {e}")
        time.sleep(every)
