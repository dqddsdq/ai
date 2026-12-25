"""🔬 주식 후보의 '돈 말고' 특징 — 거래량 흐름 · 호가 잔량 · 체결 강도 · 상한가·VI 거리 · 시간대 (조회만 · 주문 없음).

- 매수 판단 바퀴에서 상위 후보 몇 개만 (종목당 15초 보관) → 후보 features 에 m_* 로 붙음
  → 거래 기록(학습 노트)·AI 리그 채점 기록에 같이 남아서 학생 AI·자체 모델·복기·주말 토론이 '왜 이겼나/졌나' 를 특징으로 봄
- 토스 호가·체결 응답 형식은 문서에 고정돼 있지 않아서 여러 이름을 찾아봄 → 못 찾으면 그 특징만 None (판단은 그대로)
- 상한가: 토스 price-limits (하루 보관) · VI: 정적 VI(시가 기준 ±10%) 까지 거리 근사 + 최근 30분 '멈춘 봉'(거래량 0 이 2분↑) 수
"""

from __future__ import annotations

import statistics as st
import time

from . import toss

_mem: dict = {}
TTL = 15
_QTY = ("quantity", "qty", "volume", "size", "amount", "q", "tradeQuantity", "tradeVolume", "remainQuantity", "orderQuantity")
_PX = ("price", "p", "tradePrice", "orderPrice")
_SIDE_KEYS = {"bid": ("bids", "bidOrders", "buy", "buyOrders"), "ask": ("asks", "askOrders", "sell", "sellOrders")}


def _cached(key, ttl, fn):
    hit = _mem.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    try:
        v = fn()
    except Exception:
        v = None
    _mem[key] = (time.time(), v)
    if len(_mem) > 2000:
        _mem.clear()
    return v


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _levels(ob: dict, side: str) -> list[tuple[float, float]]:
    for k in _SIDE_KEYS[side]:
        lv = ob.get(k)
        if isinstance(lv, list) and lv:
            out = []
            for x in lv:
                if not isinstance(x, dict):
                    continue
                p = next((_num(x[k2]) for k2 in _PX if x.get(k2) is not None), None)
                q = next((_num(x[k2]) for k2 in _QTY if x.get(k2) is not None), None)
                if p and q is not None:
                    out.append((p, q))
            if out:
                return out
    return []


def book(ob: dict, mid: float | None = None) -> dict:
    """호가 → {ob_imb(매수 잔량 비중 0~1), wall_up/down(평균의 3배↑ 잔량까지 %), spread}"""
    if isinstance(ob, list) and ob and isinstance(ob[0], dict):
        ob = ob[0]
    if not isinstance(ob, dict):
        return {}
    bids, asks = sorted(_levels(ob, "bid"), key=lambda x: -x[0]), sorted(_levels(ob, "ask"), key=lambda x: x[0])
    if not bids or not asks:
        return {}
    mid = mid or (bids[0][0] + asks[0][0]) / 2
    b, a = sum(q for _, q in bids), sum(q for _, q in asks)
    out = {"m_ob_imb": round(b / (a + b), 3) if a + b else None, "m_spread": round((asks[0][0] / bids[0][0] - 1) * 100, 3)}
    avg = st.fmean([q for _, q in bids + asks]) if bids + asks else 0
    up = next((p for p, q in asks if q >= avg * 3), None)
    dn = next((p for p, q in bids if q >= avg * 3), None)
    out["m_wall_up"] = round((up / mid - 1) * 100, 2) if up else None
    out["m_wall_down"] = round((dn / mid - 1) * 100, 2) if dn else None
    return out


def trades(rows) -> dict:
    """체결 목록 → 매수 체결 비중(체결 강도 0~1) · 큰 체결 비중"""
    if isinstance(rows, dict):
        rows = next((v for v in rows.values() if isinstance(v, list)), [])
    if not isinstance(rows, list) or not rows:
        return {}
    buy = sell = 0.0
    qs = []
    for x in rows:
        if not isinstance(x, dict):
            continue
        q = next((_num(x[k]) for k in _QTY if x.get(k) is not None), None)
        if not q:
            continue
        sd = str(x.get("side") or x.get("tradeSide") or x.get("askBid") or x.get("type") or "").upper()
        if x.get("isBuyerMaker") is not None:
            sd = "SELL" if x.get("isBuyerMaker") else "BUY"
        if sd.startswith(("B", "BID")):
            buy += q
        elif sd.startswith(("S", "A")):
            sell += q
        qs.append(q)
    if buy + sell <= 0:
        return {}
    big = sorted(qs)[int(len(qs) * 0.9)] if len(qs) >= 10 else max(qs)
    return {"m_buy_share": round(buy / (buy + sell), 3), "m_big_share": round(sum(q for q in qs if q >= big) / sum(qs), 3)}


def volume(bars: list[dict], session_min: float | None = None) -> dict:
    """1분봉 → 거래량 흐름: 최근 1분·5분이 평소 몇 배 · 늘고/줄고 · 시간당 거래량 · VWAP 대비 · 멈춘 봉(VI 근사)"""
    if len(bars) < 15:
        return {}
    v = [float(b.get("v") or 0) for b in bars]
    base = st.fmean(v[:-5]) or 0
    v5, p5 = sum(v[-5:]), sum(v[-10:-5])
    pv = sum(float(b["c"]) * float(b.get("v") or 0) for b in bars)
    vwap = pv / sum(v) if sum(v) else None
    gaps = 0
    for i in range(max(0, len(bars) - 30), len(bars) - 1):
        dt = (float(bars[i + 1]["t"]) - float(bars[i]["t"])) if isinstance(bars[i]["t"], (int, float)) else 60
        if dt >= 120 * (1000 if dt > 10_000 else 1) or (v[i] == 0 and v[i + 1] == 0):
            gaps += 1
    return {"m_v1x": round(v[-1] / base, 2) if base else None, "m_v5x": round(v5 / (base * 5), 2) if base else None,
            "m_vtrend": round(v5 / p5, 2) if p5 else None, "m_vhour": round(sum(v[-60:]) / max(1, min(60, len(v))) * 60) if v else None,
            "m_vwap_gap": round((float(bars[-1]["c"]) / vwap - 1) * 100, 2) if vwap else None, "m_halts30": gaps,
            "m_session_min": session_min}


def limits(sym: str) -> dict:
    """상한가·하한가 (하루 보관) — 형식 모르면 {}"""
    def fn():
        r = toss._get("/api/v1/price-limits", symbol=toss.symbol(sym)) or {}
        if isinstance(r, list) and r:
            r = r[0]
        if not isinstance(r, dict):
            return {}
        up = next((_num(v) for k, v in r.items() if "upper" in k.lower() or ("max" in k.lower() and "price" in k.lower())), None)
        lo = next((_num(v) for k, v in r.items() if "lower" in k.lower() or ("min" in k.lower() and "price" in k.lower())), None)
        return {"upper": up, "lower": lo}
    return _cached(("lim", sym), 3600 * 6, fn) or {}


def snapshot(sym: str, market: str, price: float | None = None, open_px: float | None = None, session_min: float | None = None) -> dict:
    """🔬 한 종목 특징 (15초 보관) — 실패한 부분은 빠짐"""
    def fn():
        out: dict = {}
        try:
            out.update(book(toss._get("/api/v1/orderbook", symbol=toss.symbol(sym)) or {}, None))
        except Exception:
            pass
        try:
            out.update(trades(toss._get("/api/v1/trades", symbol=toss.symbol(sym)) or []))
        except Exception:
            pass
        try:
            from . import chart
            bars = chart.candles(sym, "1m", 60)
            out.update(volume(bars, session_min))
            px = price or (float(bars[-1]["c"]) if bars else None)
            if market == "KR" and px:
                lim = limits(sym)
                if lim.get("upper"):
                    out["m_up_room"] = round((lim["upper"] / px - 1) * 100, 2)   # 상한가까지 남은 %
                op = open_px or (float(bars[0].get("o") or bars[0]["c"]) if bars else None)
                if op:   # 정적 VI 근사: 시가 기준 +10% 마다
                    nxt = op * (1 + 0.1 * (int((px / op - 1) / 0.1) + 1))
                    out["m_vi_room"] = round((nxt / px - 1) * 100, 2)
        except Exception:
            pass
        return out
    return dict(_cached(("snap", market, sym), TTL, fn) or {})


KEYS = ("m_ob_imb", "m_spread", "m_wall_up", "m_wall_down", "m_buy_share", "m_big_share", "m_v1x", "m_v5x", "m_vtrend", "m_vhour",
        "m_vwap_gap", "m_halts30", "m_up_room", "m_vi_room")
