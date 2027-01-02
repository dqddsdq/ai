"""💼 내 자산 한눈에 — 토스(보유 주식·현금) + 코인원(원화·코인) → 총자산 (조회만 · 주문 없음 · 이 PC 화면에만)

- 토스: holdings(보유 전부 — 사장님이 직접 산 것 포함, 보기만) · buying-power(현금만)
- 코인원: 보기 전용 키로 잔고 (coinone_ro) · 시세는 코인 엔진이 받아 둔 것
- 달러는 자동매매가 쓰는 환율로 원화 환산 · 15초 보관 (화면을 여러 번 열어도 조회 수 안 늘게)
- 금액은 GitHub·로그·텔레그램에 안 남김 (이 함수 결과는 화면 응답으로만)
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

_mem: dict = {}
_lock = threading.Lock()
TTL = 10
HIST_DIR = Path(__file__).resolve().parent.parent / "_cache" / "assets_hist"   # 이 PC 에만 (GitHub 안 올라감)
GAP = 20          # 기록 간격(초)
MAX_PTS = 360     # 화면에 보내는 점 개수 (많으면 솎아냄)
_hist: dict = {"day": "", "pts": []}


def _day_file(day: str) -> Path:
    return HIST_DIR / f"{day}.json"


def record(s: float | None, c: float | None, now: float | None = None) -> list:
    """오늘 변동 기록: [시각, 주식계좌(주식+현금), 코인계좌] — 못 받은 쪽은 None (0 으로 찍으면 그래프가 뚝 떨어져 보임)"""
    now = now or time.time()
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    if _hist["day"] != day:
        try:
            pts = json.loads(_day_file(day).read_text(encoding="utf-8"))
        except Exception:
            pts = []
        _hist.update(day=day, pts=pts if isinstance(pts, list) else [])
    pts = _hist["pts"]
    if (s is not None or c is not None) and (not pts or now - pts[-1][0] >= GAP):
        pts.append([int(now), None if s is None else round(s), None if c is None else round(c)])
        try:
            HIST_DIR.mkdir(parents=True, exist_ok=True)
            _day_file(day).write_text(json.dumps(pts), encoding="utf-8")
            for old in sorted(HIST_DIR.glob("*.json"))[:-7]:   # 7일치만 보관
                old.unlink(missing_ok=True)
        except Exception:
            pass
    return pts


def thin(pts: list, n: int = MAX_PTS) -> list:
    if len(pts) <= n:
        return list(pts)
    step = len(pts) / n
    out = [pts[int(i * step)] for i in range(n - 1)]
    return out + [pts[-1]]


def first(pts: list, k: int):
    return next((p[k] for p in pts if p[k] is not None), None)


def _f(x) -> float | None:
    if isinstance(x, dict):
        for k in ("krw", "amount", "value", "usd"):
            if x.get(k) is not None:
                return _f(x[k])
        return None
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _rate(x) -> float | None:
    if isinstance(x, dict) and x.get("rate") is not None:
        r = _f(x["rate"])
        return None if r is None else r * 100
    return None


def parse_toss(h: dict, cash: dict, fx: float, bot: set[str]) -> dict:
    """토스 응답 → 화면용 (형식이 조금 달라도 계산으로 채움)"""
    rows, stock = [], 0.0
    for it in (h or {}).get("items") or []:
        sym = str(it.get("symbol") or "")
        qty = _f(it.get("quantity")) or 0.0
        avg = _f(it.get("averagePurchasePrice")) or 0.0
        last = _f(it.get("lastPrice")) or _f(it.get("currentPrice")) or avg
        cur = str(it.get("currency") or ("KRW" if sym.isdigit() else "USD")).upper()
        k = fx if cur == "USD" else 1.0
        val = qty * last * k
        ret = _rate(it.get("profitLoss")) if _rate(it.get("profitLoss")) is not None else ((last / avg - 1) * 100 if avg else None)
        rows.append({"sym": sym, "name": it.get("name") or sym, "cur": cur, "qty": qty, "avg": avg, "last": last,
                     "value": round(val), "pl": round((last - avg) * qty * k), "ret": None if ret is None else round(ret, 2), "bot": sym in bot})
        stock += val
    rows.sort(key=lambda r: -r["value"])
    krw, usd = cash.get("KRW"), cash.get("USD")
    cash_krw = (krw or 0.0) + (usd or 0.0) * fx
    buy = sum(r["avg"] * r["qty"] * (fx if r["cur"] == "USD" else 1.0) for r in rows)
    return {"ok": True, "rows": rows, "stock": round(stock), "cash_krw": None if krw is None else round(krw), "cash_usd": usd,
            "cash": round(cash_krw), "total": round(stock + cash_krw), "pl": round(stock - buy), "pl_rate": round((stock / buy - 1) * 100, 2) if buy else None,
            "day_rate": _rate((h or {}).get("dailyProfitLoss")), "fx": round(fx, 2)}


def _toss() -> dict:
    from . import autotrade as at
    from . import toss
    if not toss.enabled():
        return {"ok": False, "msg": "🧰 도구 화면에 토스 키를 넣으면 보유 주식·현금이 보여요"}
    try:
        h = toss.holdings()
        cash = {}
        for cur in ("KRW", "USD"):
            try:
                cash[cur] = _f((toss.buying_power(cur) or {}).get("cashBuyingPower"))
            except toss.TossError:
                cash[cur] = None
        try:
            fx = float(at.usd_krw(at.config()))
        except Exception:
            fx = 1400.0
        bot: set[str] = set()
        for m in ("US", "KR"):
            try:
                with at.in_market(m):
                    bot |= set((at.state().get("bot_pos") or {}).keys())
            except Exception:
                pass
        return parse_toss(h, cash, fx, bot)
    except toss.TossError as e:
        return {"ok": False, "msg": f"토스 조회 실패: {e}"}


def _coin() -> dict:
    try:
        from . import coin, coinone_ro
        tk = coin._cache.get("tickers") or {}
        if not tk:
            try:
                tk = coin.tickers()
            except Exception:
                tk = {}
        a = coinone_ro.account(tk)
        if a.get("rows") is not None:
            try:
                from . import coinlive
                bot = {k.upper() for k in coinlive.load()["pos"]}
            except Exception:
                bot = set()
            for r in a["rows"]:
                r["bot"] = r["currency"] in bot
        return {"ok": bool(a.get("rows") is not None), **a}
    except Exception as e:
        return {"ok": False, "msg": f"코인원 조회 실패: {type(e).__name__}"}


def _safe(fn, name: str) -> dict:
    try:
        return fn()
    except Exception as e:   # 접속 끊김 등 — 화면이 멈추지 않게 이유만
        return {"ok": False, "msg": f"{name} 조회 실패: {type(e).__name__}"}


def overview(force: bool = False) -> dict:
    with _lock:
        hit = _mem.get("v")
        if hit and not force and time.time() - hit[0] < TTL:
            return hit[1]
        t, c = _safe(_toss, "토스"), _safe(_coin, "코인원")
        parts = {"stock": t.get("stock") or 0, "cash": t.get("cash") or 0, "coin": c.get("total") or 0}
        out = {"toss": t, "coin": c, "parts": parts, "total": round(sum(parts.values())), "t": time.strftime("%H:%M:%S")}
        pts = record(t.get("total") if t.get("ok") else None, c.get("total") if c.get("ok") else None)
        out["hist"] = thin(pts)   # 오늘 실시간 변동 그래프용
        out["base"] = {"s": first(pts, 1), "c": first(pts, 2), "t": pts[0][0] if pts else None}   # 오늘 처음 본 값
        _mem["v"] = (time.time(), out)
        return out
