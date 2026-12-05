"""🛑 손절 감시 — 손절선 가까운 급등 보유 종목만 1초마다 시세 확인 → 선을 넘으면 매매 엔진의 손절 확인을 바로 깨움

왜: 손절 확인이 5초 간격이라 급등주가 그 사이 훅 빠지면 손절선보다 더 밀려 팔림 (지난 손절 평균이 규칙보다 1%p↑ 더 나감)
- 조회만 (시세 1건/초 · 보유 종목 묶어서 한 번에) · 주문 함수 안 부름 → 파는 건 기존 매매 엔진이 기존 규칙대로
  (그래서 두 번 팔기·사장님 주식 건드리기 없음 — 실전은 봇 장부 수량만, 이건 엔진이 그대로 지킴)
- 감시 대상: 급등 보유 종목 중 손익이 손절선의 50% 아래로 내려온 것만 (평소엔 조회 0건)
- 깨우는 때: 손절선(또는 조기 손절 확인 구간 60%)에 닿으면 → 같은 종목은 3초에 한 번만
"""

from __future__ import annotations

import threading
import time

from . import toss

WATCH_FRAC = 0.5      # 손절선의 50% 까지 내려오면 1초 감시 시작
EARLY_FRAC = 0.6      # 조기 손절 확인 구간 (gates.EARLY_FRAC 와 같음)
COOLDOWN = 3.0        # 같은 종목 깨우기 간격
_thread: threading.Thread | None = None
_last: dict[str, float] = {}
STATS = {"pokes": 0, "watching": 0}


def near(pnl: float, sl: float) -> bool:
    return pnl <= -sl * WATCH_FRAC


def trigger(pnl: float, sl: float, early: bool) -> bool:
    """손절선에 닿았거나(조금 앞 0.1%p 포함) 조기 손절이 켜져 있고 그 구간이면"""
    return pnl <= -sl + 0.1 or (early and pnl <= -sl * EARLY_FRAC)


def _held(at, m: str) -> dict[str, float]:
    """이 시장 급등 보유 종목 → 평단 (실전 봇 장부 + 가상 장부)"""
    s = at.state()
    out: dict[str, float] = {}
    for book in (s.get("bot_pos") or {}, (s.get("paper") or {}).get("positions") or {}):
        for k, v in book.items():
            if at._mkt(k) == m and float(v.get("qty") or 0) > 0 and float(v.get("avg") or 0) > 0 \
                    and ((s.get("style") or {}).get(k) or "surge") == "surge":
                out.setdefault(k, float(v["avg"]))
    return out


def _step(at, m: str, c: dict, prev: dict) -> dict:
    """한 번 확인 · prev: 직전 시세(감시 대상 고르기용) → 이번 시세"""
    held = _held(at, m)
    if not held:
        return {}
    sl = float(c["stop_loss_pct"])
    # 직전 시세가 없거나 손절선 가까운 종목만 조회 (처음엔 보유 전부 한 번)
    want = [k for k, a in held.items() if k not in prev or near((prev[k] / a - 1) * 100, sl)]
    STATS["watching"] = len(want)
    if not want:
        return prev
    q = toss.prices(want)
    try:
        from . import gates
        early = gates.active(c)
    except Exception:
        early = False
    now = time.time()
    cur = dict(prev)
    for k in want:
        px = float((q.get(k) or {}).get("price") or 0)
        if px <= 0:
            continue
        cur[k] = px
        pnl = (px / held[k] - 1) * 100
        if trigger(pnl, sl, early) and now - _last.get(k, 0) >= COOLDOWN:
            _last[k] = now
            STATS["pokes"] += 1
            at._exit_at[m] = 0.0   # 손절 확인 간격 무시하고 바로
            at._kick.set()
    return {k: v for k, v in cur.items() if k in held}


def start(log=print) -> None:
    global _thread
    if _thread and _thread.is_alive():
        return

    def loop():
        from . import autotrade as at
        prev: dict[str, dict] = {"US": {}, "KR": {}}
        full: dict[str, float] = {"US": 0.0, "KR": 0.0}
        pause = 0.0
        while not at._stop_req.is_set():
            t0 = time.time()
            try:
                if t0 >= pause and toss.enabled():
                    for m in at.markets():
                        with at.in_market(m):
                            c = at.config()
                            if c["mode"] == "off" or not c.get("stop_guard", True) or at.minutes_now(m, c) is None:
                                prev[m] = {}
                                continue
                            if t0 - full[m] > 10:   # 10초마다 보유 전부 다시 (멀리 있던 종목이 가까워졌는지)
                                prev[m], full[m] = {}, t0
                            try:
                                prev[m] = _step(at, m, c, prev[m])
                            except toss.TossError as e:
                                if "너무 잦아요" in str(e):
                                    pause = time.time() + 30
                                    log("🛑 손절 감시: 조회 한도 → 30초 쉼")
            except Exception as e:   # 감시 오류로 앱이 멈추지 않게
                log(f"🛑 손절 감시 오류: {type(e).__name__}: {e}")
                time.sleep(5)
            time.sleep(max(0.2, 1.0 - (time.time() - t0)))

    _thread = threading.Thread(target=loop, daemon=True, name="stopguard")
    _thread.start()
