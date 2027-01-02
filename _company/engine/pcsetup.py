"""🖥️ 이 PC 관리 — 따로 있던 bat 파일(깃허브 연결·충돌 해결·자동 실행 켜기/끄기·진단)을 화면 버튼으로.

- 이 PC 에서 연 화면(127.0.0.1)에서만 동작 (폰에선 보기만) · 키·학습 기록·설정·대화 기록은 안 건드림
- GitHub 연결: 'sync' 원격 추가 → 받기(처음이면 GitHub 로그인 창) → 동기화 브랜치에 연결(파일 안 지움) → 코드만 올리기
- 충돌 해결: 진행 중이던 합치기 취소 → PC 변경을 GitHub 'pc-backup/날짜' 에 보관 → 코드 폴더만 GitHub 최신 → 자체 점검 → 앱 다시 켜기
- 자동 실행: 윈도우 시작 프로그램에 바로가기(CompanyAI.lnk) 만들기/지우기
- 진단: python -m engine doctor 결과를 그대로 보여 줌
오래 걸리는 일은 뒤에서 돌고 화면은 2초마다 진행 상황을 받아 감 (JOBS)
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from . import gitsync as gs
from .agents import COMPANY_DIR

JOBS: dict[str, dict] = {}
_jlock = threading.Lock()
LNK = "CompanyAI.lnk"


def _startup_dir() -> Path | None:
    if os.name != "nt":
        return None
    base = os.environ.get("APPDATA")
    return Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" if base else None


def _conflict() -> str:
    g = gs.ROOT / ".git"
    if (g / "rebase-merge").exists() or (g / "rebase-apply").exists():
        return "합치기(rebase)가 중간에 멈춰 있어요"
    if (g / "MERGE_HEAD").exists():
        return "합치기(merge)가 중간에 멈춰 있어요"
    if gs.enabled():
        _, out = gs._git("diff", "--name-only", "--diff-filter=U")
        if out.strip():
            return f"충돌 파일 {len(out.split())}개"
    return ""


def status() -> dict:
    git = bool(gs.git_exe())
    on = gs.enabled() if git else False
    out = {"git": git, "connected": on, "os": platform.system(), "sync": dict(gs.STATUS), "conflict": _conflict() if git else "",
           "jobs": {k: {kk: vv for kk, vv in v.items() if kk != "thread"} for k, v in JOBS.items()}}
    if on:
        _, head = gs._git("rev-parse", "--short", "HEAD")
        _, br = gs._git("rev-parse", "--abbrev-ref", "HEAD")
        _, cnt = gs._git("rev-list", "--left-right", "--count", f"HEAD...{gs.REMOTE}/{gs.BRANCH}")
        a, b = (cnt.split() + ["?", "?"])[:2] if cnt else ("?", "?")
        _, when = gs._git("log", "-1", "--format=%cd", "--date=format:%m-%d %H:%M")
        out.update(head=head.strip(), branch=br.strip(), ahead=a, behind=b, last_commit=when.strip())
    sd = _startup_dir()
    out["autostart"] = None if sd is None else (sd / LNK).exists()
    return out


def _job(kind: str, fn) -> dict:
    """뒤에서 한 가지씩 (같은 일 두 번 동시에 안 함)"""
    with _jlock:
        j = JOBS.get(kind)
        if j and j.get("running"):
            return {"ok": False, "message": "이미 하는 중이에요"}
        j = {"running": True, "ok": None, "log": [], "t": datetime.now().strftime("%m-%d %H:%M:%S")}
        JOBS[kind] = j

    def say(msg: str):
        j["log"].append(str(msg))
        j["log"] = j["log"][-300:]

    def run():
        try:
            ok = fn(say)
            j["ok"] = bool(ok)
        except Exception as e:
            say(f"❌ 오류: {type(e).__name__}: {e}")
            j["ok"] = False
        finally:
            j["running"] = False
            j["end"] = datetime.now().strftime("%m-%d %H:%M:%S")

    threading.Thread(target=run, daemon=True, name=f"pc-{kind}").start()
    return {"ok": True, "message": "시작했어요"}


# ---------- GitHub 연결 ----------

def settle(say=print) -> dict:
    """연결 직후: PC 코드 폴더가 GitHub 와 다르면 (오래된 파일일 수도, PC 자동 개선일 수도 있음)
    → 그대로 올리면 GitHub 새 코드를 옛 코드로 덮어쓸 수 있어서, 커밋해서 'pc-backup/날짜' 에 보관만 하고 코드는 GitHub 최신으로.
    (Claude 가 백업을 보고 필요한 것만 합침) · 키·기록·설정은 안 건드림"""
    with gs._lock:
        gs._git("add", "-A", "--", *[p for p in gs.SYNC_PATHS if (gs.ROOT / p).exists()])
        gs._staged_safe()
        if gs._git("diff", "--cached", "--quiet")[0] == 1:
            gs._git("commit", "-q", "-m", f"PC 코드 (연결 때 보관, {datetime.now():%Y-%m-%d %H:%M})")
        _, ahead = gs._git("rev-list", "--count", f"{gs.REMOTE}/{gs.BRANCH}..HEAD")
        if ahead.strip() in ("", "0"):
            _, behind = gs._git("rev-list", "--count", f"HEAD..{gs.REMOTE}/{gs.BRANCH}")
            if behind.strip() not in ("", "0"):
                gs._git("merge", "-q", "--ff-only", f"{gs.REMOTE}/{gs.BRANCH}")
                return {"ok": True, "message": "GitHub 최신 코드로 맞췄어요", "changed": True}
            return {"ok": True, "message": "PC 코드와 GitHub 가 이미 같아요", "changed": False}
        name = gs._take_github(say)
        if not name:
            return {"ok": False, "message": "PC 코드 백업 올리기 실패 — 아무것도 안 바꿨어요 (GitHub 로그인 확인)", "changed": False}
        gs._set(True, f"연결 · PC 코드는 '{name}' 에 보관")
        return {"ok": True, "message": f"PC 에만 있던 코드는 GitHub '{name}' 에 보관했고, 코드는 GitHub 최신으로 맞췄어요"
                                       f" — Claude 에게 '백업 {name} 확인해줘' 라고 하면 필요한 것만 합쳐요", "changed": True}


def _connect(say, restart=None) -> bool:
    if not gs.git_exe():
        say("❌ Git 이 없어요. PowerShell 에서 winget install --id Git.Git -e  또는 git-scm.com 에서 설치한 뒤 다시 눌러 주세요")
        return False
    root = gs.ROOT
    if not (root / ".git").exists():
        gs._git("init", "-q")
        say("📁 이 폴더를 Git 폴더로 만들었어요")
    if gs._git("remote", "get-url", gs.REMOTE)[0]:
        gs._git("remote", "add", gs.REMOTE, gs.URL)
    for k, v in (("user.name", "CompanyAI PC"), ("user.email", "companyai-pc@users.noreply.github.com")):
        if gs._git("config", k)[0]:
            gs._git("config", k, v)
    gs._git("config", "core.autocrlf", "true")
    say("[1/3] GitHub 에서 최신 코드 정보 받는 중… (처음이면 GitHub 로그인 창이 떠요 — 로그인해 주세요)")
    rc, out = gs._git("fetch", gs.REMOTE, gs.BRANCH, timeout=600)
    if rc:
        say(f"❌ 받기 실패 — 인터넷과 GitHub 로그인을 확인하세요 ({out[-160:]})")
        return False
    _, cur = gs._git("rev-parse", "--abbrev-ref", "HEAD")
    if cur.strip() != gs.BRANCH or gs._git("rev-parse", "-q", "--verify", "HEAD")[0]:
        say("[2/3] 이 폴더를 동기화 브랜치에 연결 (지금 있는 파일은 하나도 안 지워요)")
        gs._git("symbolic-ref", "HEAD", f"refs/heads/{gs.BRANCH}")
        gs._git("reset", "-q", "--mixed", f"{gs.REMOTE}/{gs.BRANCH}")
    else:
        say("[2/3] 이미 동기화 브랜치에 연결돼 있어요")
    gs._git("branch", "-q", f"--set-upstream-to={gs.REMOTE}/{gs.BRANCH}")
    say("[3/3] 코드 맞추기 — PC 에만 다른 코드가 있으면 GitHub 백업 브랜치에 보관하고, 코드는 GitHub 최신으로")
    r = settle(say)
    say(("✅ " if r["ok"] else "⚠️ ") + r["message"])
    if r.get("changed") and restart:
        say("🔄 코드가 바뀌어서 앱을 다시 켜요 (10~30초 뒤 새로고침)")
        restart()
    say("완료 — 이제 1시간마다, 그리고 자동 개선이 적용될 때마다 GitHub 와 자동으로 맞춰요")
    return True


# ---------- 충돌 해결 ----------

def _fix(say, restart=None) -> bool:
    if not gs.enabled():
        say("❌ GitHub 연결이 안 돼 있어요 — 먼저 'GitHub 연결' 을 눌러 주세요")
        return False
    with gs._lock:
        gs._git("rebase", "--abort"); gs._git("merge", "--abort")
        say("[1/4] GitHub 최신 받는 중…")
        rc, out = gs._git("fetch", "-q", gs.REMOTE, gs.BRANCH, timeout=300)
        if rc:
            say(f"❌ 받기 실패 — 아무것도 안 바꿨어요 ({out[-160:]})")
            return False
        say("[2/4] PC 변경을 보관 (코드 폴더만 커밋 → GitHub 백업 브랜치)")
        gs._git("add", "-A", "--", *[p for p in gs.SYNC_PATHS if (gs.ROOT / p).exists()])
        gs._staged_safe()
        if gs._git("diff", "--cached", "--quiet")[0] == 1:
            gs._git("commit", "-q", "-m", f"PC 변경 (충돌 해결 전 보관, {datetime.now():%Y-%m-%d %H:%M})")
        _, behind = gs._git("rev-list", "--count", f"{gs.REMOTE}/{gs.BRANCH}..HEAD")
        if behind.strip() in ("", "0"):
            say("   PC 에만 있는 변경이 없어서 보관할 게 없어요")
            gs._git("reset", "-q", "--mixed", f"{gs.REMOTE}/{gs.BRANCH}")
            gs._git("checkout", f"{gs.REMOTE}/{gs.BRANCH}", "--",
                    *[p for p in gs.SYNC_PATHS if gs._git("cat-file", "-e", f"{gs.REMOTE}/{gs.BRANCH}:{p}")[0] == 0])
            name = ""
        else:
            name = gs._take_github(say)
            if not name:
                say("❌ 백업 올리기 실패 — 아무것도 안 바꾸고 멈췄어요 (GitHub 로그인 확인)")
                return False
            say(f"   보관: GitHub '{name}'")
        say("[3/4] 코드 폴더만 GitHub 최신으로 바꿨어요 (키·기록·설정·대화는 그대로)")
    say("[4/4] 자체 점검·시나리오 시험 중… (몇 분 걸려요)")
    ok = True
    for mod in ("engine.selftest", "tests.scenarios"):
        if mod == "tests.scenarios" and not (COMPANY_DIR / "tests" / "scenarios.py").exists():
            continue
        r = subprocess.run([sys.executable, "-B", "-m", mod], cwd=COMPANY_DIR, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=900, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        tail = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()[-1:] or [""]
        say(("   ✅ " if not r.returncode else "   ❌ ") + tail[0][:160])
        ok = ok and not r.returncode
    gs._set(ok, "충돌 해결 완료" if ok else "충돌 해결 뒤 점검 실패")
    if name:
        say(f"💡 Claude 에게 '백업 {name} 합쳐줘' 라고 하면 PC 자동 개선 내용을 합쳐 올려요")
    if ok and restart:
        say("🔄 앱을 다시 켜요 (10~30초 뒤 화면 새로고침)")
        restart()
    elif not ok:
        say("⚠️ 점검이 실패했어요 — 이 화면을 캡처해서 보여 주세요")
    return ok


# ---------- Claude 다시 로그인 ----------

def _claude_login(say) -> bool:
    """앱이 쓰는 claude 로 새 창에서 로그인 (PATH 에 없어도 · 브라우저에서 승인)"""
    from .providers import claude_cli
    exe = claude_cli()
    if not exe:
        say("⚠️ 이 PC 에서 Claude Code 를 못 찾았어요 — PowerShell 에서 설치: irm https://claude.ai/install.ps1 | iex")
        return False
    say(f"찾은 위치: {exe}")
    if os.name != "nt":
        say("윈도우에서만 새 창을 열어요")
        return False
    try:
        subprocess.Popen([exe, "auth", "login"], cwd=str(COMPANY_DIR), creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
    except Exception as e:
        say(f"⚠️ 로그인 창을 못 열었어요: {type(e).__name__}: {e}")
        return False
    say("✅ 새 검은 창이 열렸어요 → 브라우저에서 로그인 '승인' → 창에 성공이 뜨면 닫기 → 채팅이 다시 돼요 (앱 재시작 필요 없음)")
    return True


# ---------- 바로가기 (아이콘) ----------

ICON = COMPANY_DIR / "engine" / "web" / "app.ico"
DESK = "자동매매 AI.lnk"


def _ps(script: str) -> subprocess.CompletedProcess:
    """파워셸 (한글 경로 안전하게 — 인코딩된 명령)"""
    import base64
    enc = base64.b64encode(script.encode("utf-16-le")).decode()
    return subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _q(p) -> str:
    return "'" + str(p).replace("'", "''") + "'"


def _lnk_script(where: str, target, style: int) -> str:
    """where: 바로가기 경로를 만드는 파워셸 식 · 아이콘은 있으면 붙임"""
    icon = f"$s.IconLocation={_q(str(ICON) + ',0')}; " if ICON.exists() else ""
    return (f"$p={where}; $s=(New-Object -ComObject WScript.Shell).CreateShortcut($p); $s.TargetPath={_q(target)}; "
            f"$s.WorkingDirectory={_q(COMPANY_DIR)}; $s.WindowStyle={style}; {icon}$s.Description='자동매매 AI'; $s.Save(); "
            "if (Test-Path -LiteralPath $p) { 'OK' }")


def desktop_shortcut() -> dict:
    """바탕화면에 '자동매매 AI' 바로가기 (아이콘 포함 · 누르면 AI 시작.bat)"""
    if os.name != "nt":
        return {"ok": False, "message": "윈도우에서만 돼요"}
    where = f"Join-Path ([Environment]::GetFolderPath('Desktop')) {_q(DESK)}"
    try:
        r = _ps(_lnk_script(where, COMPANY_DIR / "AI 시작.bat", 1))
    except Exception as e:
        return {"ok": False, "message": f"바로가기를 못 만들었어요: {type(e).__name__}"}
    if "OK" not in (r.stdout or ""):
        return {"ok": False, "message": f"바로가기를 못 만들었어요: {(r.stderr or r.stdout).strip()[-160:]}"}
    return {"ok": True, "message": "바탕화면에 '자동매매 AI' 바로가기를 만들었어요 (새 아이콘)"}


def ensure_shortcuts(log=print) -> None:
    """앱 켤 때: 바탕화면 바로가기는 처음 한 번만 만들고 (지우면 다시 안 만듦), 자동 실행 바로가기가 있으면 아이콘만 새로 붙임"""
    if os.name != "nt":
        return
    mark = COMPANY_DIR / "_cache" / "shortcut_icon.done"
    if not mark.exists():
        r = desktop_shortcut()
        log("🖼️ " + r["message"])
        if r["ok"]:
            mark.parent.mkdir(parents=True, exist_ok=True)
            mark.write_text(datetime.now().isoformat(), encoding="utf-8")
    sd = _startup_dir()
    if sd and (sd / LNK).exists():
        autostart(True)


# ---------- 자동 실행 ----------

def autostart(on: bool) -> dict:
    sd = _startup_dir()
    if sd is None:
        return {"ok": False, "message": "윈도우에서만 돼요"}
    lnk = sd / LNK
    if not on:
        try:
            lnk.unlink(missing_ok=True)
        except OSError as e:
            return {"ok": False, "message": f"못 지웠어요: {e}"}
        return {"ok": True, "message": "자동 실행을 껐어요 — PC 를 켜도 자동으로 안 켜져요"}
    try:
        r = _ps(_lnk_script(_q(lnk), COMPANY_DIR / "autostart.cmd", 7))
    except Exception as e:
        return {"ok": False, "message": f"바로가기를 못 만들었어요: {type(e).__name__}"}
    if r.returncode or not lnk.exists():
        return {"ok": False, "message": f"바로가기를 못 만들었어요: {(r.stderr or r.stdout).strip()[-160:]}"}
    return {"ok": True, "message": "자동 실행을 켰어요 — PC 를 켜면 앱이 작게 자동으로 켜져요"}


# ---------- 진단 ----------

def _diag(say) -> bool:
    say("🩺 진단 시작 (Claude 실제 호출·자체 점검 포함 · 최대 몇 분)")
    p = subprocess.Popen([sys.executable, "-B", "-m", "engine", "doctor"], cwd=COMPANY_DIR, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, encoding="utf-8", errors="replace", env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"},
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    t0 = time.time()
    for line in p.stdout:   # 한 줄씩 바로 화면에
        if line.strip():
            say(line.rstrip())
        if time.time() - t0 > 900:
            p.kill(); say("⏱️ 15분이 넘어서 멈췄어요"); break
    rc = p.wait()
    return rc == 0


def _install_git(say) -> bool:
    """윈도우 기본 설치 도구(winget)로 Git 설치 (무료 · 가입 없음)"""
    if gs.git_exe():
        say("✅ Git 이 이미 있어요: " + str(gs.git_exe()))
        return True
    if os.name != "nt" or not shutil.which("winget"):
        say("❌ 자동 설치 도구(winget)가 없어요 — https://git-scm.com/download/win 에서 받아 설치해 주세요 (옵션은 기본값 그대로)")
        return False
    say("📦 Git 설치 중… (1~3분 · 관리자 확인 창이 뜨면 '예')")
    p = subprocess.Popen(["winget", "install", "--id", "Git.Git", "-e", "--silent", "--accept-source-agreements", "--accept-package-agreements"],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    for line in p.stdout:
        line = line.strip().strip("\r-\\|/ ")
        if len(line) > 3:
            say("   " + line[:160])
    p.wait()
    if gs.git_exe():
        say("✅ Git 설치 완료 — 이제 'GitHub 연결' 을 눌러 주세요")
        return True
    say("❌ 설치가 안 끝났어요 — https://git-scm.com/download/win 에서 직접 설치해 주세요")
    return False


def start(kind: str, restart=None) -> dict:
    if kind == "git":
        return _job(kind, _install_git)
    if kind == "connect":
        return _job(kind, lambda say: _connect(say, restart))
    if kind == "fix":
        return _job(kind, lambda say: _fix(say, restart))
    if kind == "diag":
        return _job(kind, _diag)
    if kind == "claude_login":
        return _job(kind, _claude_login)
    if kind == "shortcut":
        def _sc(say):
            r = desktop_shortcut()
            say(("✅ " if r["ok"] else "⚠️ ") + r["message"])
            return r["ok"]
        return _job(kind, _sc)
    if kind == "sync":
        def _s(say):
            r = gs.sync_now(say, restart)
            say(("✅ " if r["ok"] else "⚠️ ") + r["message"])
            return r["ok"]
        return _job(kind, _s)
    return {"ok": False, "message": "모르는 작업"}
