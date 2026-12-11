"""⚡ 급등 빠른 감지 — 거래 많은 후보 전체 현재가를 **3초마다** 묶어서 조회 (200종목에 1건) → 갑자기 오르는 종목을 바로 찾음.

- 1분 급등 스캔(picker.surge_scan)은 그대로 (백업) · 여기서 찾으면 1분을 기다리지 않고 매매 바퀴를 바로 깨움
- 급등 신호: 오늘 상승률이 급등 기준(surge_min_change_pct)↑ 이면서 최근 10초 +0.7% / 30초 +1.2% / 60초 +2.0% 중 하나↑
  · 또는 방금(60초 안) 급등 기준을 처음 넘음
  → '뜨거운 종목'(HOT)으로 표시: 급등 스캔이 거래량 확인을 먼저 하고 · 1초 감시 대상 앞에 넣음 · 매매 바퀴 즉시 (시장마다 10초에 한 번까지)
- 받은 현재가는 급등 스캔이 그대로 씀 (4초 안이면 다시 안 물어봄) → 조회 건수 거의 안 늘어남
- 조회 한도: 1초에 3건 넘지 않게 간격을 늘림 (종목이 많으면 3초보다 길어짐) · 토스 '너무 잦아요' 면 30초 쉼 · 주문 함수 안 부름
"""

from __future__ import annotations

import threading
import time

from . import picker, toss

EVERY = 3.0
MAX_RATE = 3.0          # 초당 조회 건수 상한 (주문·손절 확인 몫 남기기)
JUMPS = ((10, 0.7), (30, 1.2), (60, 2.0))
WAKE_GAP = 10.0
POOL_TTL = 300
_thread: threading.Thread | None = None
_mem: dict = {}
HOT: dict[str, dict[str, dict]] = {"US": {}, "KR": {}}


def _pool(m: str, c: dict) -> tuple[list[str], dict]:
    mm = _mem.setdefault(m, {})
    if mm.get("pool_t", 0) > time.time() - POOL_TTL and mm.get("pool"):
        return mm["pool"], mm["rows"]
    base = picker.load_base(m)
    rows = base.get("rows") or {}
    if not rows or base.get("day") != picker.session_date(m):
        return [], {}
    minv = float(c.get("min_trading_value_krw", 0)) * 0.3
    pool = sorted((s for s, r in rows.items() if r.get("value20_krw", 0) >= minv and r.get("prev")), key=lambda s: -rows[s]["value20_krw"])
    mm.update(pool=pool, rows=rows, pool_t=time.time())
    return pool, rows


def detect(hist: list[tuple[float, float]], prev: float, lo: float, hi: float, now: float) -> dict | None:
    """한 종목 가격 기록 → 급등 신호 (없으면 None)"""
    if not hist or not prev:
        return None
    p = hist[-1][1]
    chg = (p / prev - 1) * 100
    if chg > hi:
        return None
    jump = {}
    for sec, need in JUMPS:
        old = [q for t, q in hist if now - t >= sec - 1.5]
        if old:
            j = (p / old[-1] - 1) * 100
            if j >= need:
                jump[f"{sec}s"] = round(j, 2)
    crossed = chg >= lo and any((q / prev - 1) * 100 < lo for t, q in hist if now - t <= 60)
    if chg >= lo and (jump or crossed):
        return {"chg": round(chg, 2), "jump": jump, "crossed": crossed, "t": now, "px": p}
    return None


def step(m: str, c: dict) -> float:
    """한 번 훑기 · 다음까지 기다릴 초"""
    pool, rows = _pool(m, c)
    if not pool:
        return 30.0
    mm = _mem.setdefault(m, {})
    hist = mm.setdefault("hist", {})
    now = time.time()
    got: dict = {}
    chunks = [pool[i:i + 200] for i in range(0, len(pool), 200)]
    for ch in chunks:
        got.update({k: float(v["price"]) for k, v in toss.prices(ch).items() if v.get("price")})
    picker.FAST[m] = (now, got)
    lo, hi = float(c.get("surge_min_change_pct", 5)), float(c.get("surge_max_change_pct", 30))
    hot = HOT.setdefault(m, {})
    new = []
    for s, p in got.items():
        h = hist.setdefault(s, [])
        h.append((now, p))
        if len(h) > 40:
            del h[:-40]
        sig = detect(h, float(rows.get(s, {}).get("prev") or 0), lo, hi, now)
        if sig:
            if s not in hot or now - hot[s]["t"] > 120:
                new.append(s)
            hot[s] = sig
    for s in [s for s, v in hot.items() if now - v["t"] > 600]:   # 10분 지난 건 식힘
        hot.pop(s, None)
    if new:
        wake(m, new)
    return max(EVERY, len(chunks) / MAX_RATE)


def wake(m: str, syms: list[str]) -> None:
    mm = _mem.setdefault(m, {})
    mm.setdefault("log", []).extend((time.time(), s) for s in syms)
    mm["log"] = mm["log"][-200:]
    if time.time() - mm.get("wake_t", 0) < WAKE_GAP:
        return
    mm["wake_t"] = time.time()
    try:
        from . import autotrade as at
        at.kick(m)
    except Exception:
        pass


def summary(m: str) -> str:
    mm = _mem.get(m) or {}
    n = len(mm.get("log") or [])
    t = picker.FAST.get(m, (0, {}))
    age = time.time() - t[0] if t[0] else None
    return (f"⚡ 빠른 감지: 후보 {len(mm.get('pool') or [])}종목 훑는 중" + (f" (마지막 {age:.0f}초 전)" if age is not None else "")
            + f" · 오늘 급등 신호 {n}건 · 지금 뜨거운 {len(HOT.get(m) or {})}종목")


def start(log=print) -> None:
    global _thread
    if _thread and _thread.is_alive():
        return

    def loop():
        from . import autotrade as at
        pause = 0.0
        while not at._stop_req.is_set():
            wait = 5.0
            try:
                c = at.config()
                if c["mode"] != "off" and c.get("fastscan_on", True) and c["strategy"] in ("surge", "auto") and time.time() >= pause:
                    waits = []
                    for m in at.markets():
                        if at.minutes_now(m, c) is None:
                            continue
                        with at.in_market(m):
                            cm = at.config()
                        try:
                            waits.append(step(m, cm))
                        except toss.TossError as e:
                            if "너무 잦아요" in str(e):
                                pause = time.time() + 30
                                log("⚡ 빠른 감지: 조회 한도 → 30초 쉼")
                    wait = min(waits) if waits else 15.0
            except Exception as e:
                log(f"⚡ 빠른 감지 오류: {type(e).__name__}: {e}")
                wait = 15.0
            time.sleep(wait)

    _thread = threading.Thread(target=loop, daemon=True, name="fastscan")
    _thread.start()
