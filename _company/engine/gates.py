"""🚧 주식 매매 관문 3개 (조회만 · 주문 함수 안 부름 · 판단 결과만 돌려줌)

1) 조기 손절 — 손절선(-stop_loss_pct)에 가까워졌는데(60%↑ 내려옴) 매도 압력이 보이면(체결 강도 < 0.35 또는 호가 매수 잔량 < 0.35)
   손절선까지 기다리지 않고 조금 일찍 나옴 (지난 손절 평균이 규칙보다 1%p 넘게 더 나간 문제 대응)
   · 모드 early_stop: off / test(기록만) / auto(기록 → 효과가 확인되면 스스로 켬) / on
   · 시험 기록: '이때 나왔다면' 가격 vs 실제로 나온 가격 → 일찍 나온 게 나았는지 %p 로 채점
     auto 는 15건↑ · 평균 +0.3%p↑ · 60%↑ 나았을 때 켜짐 · 켜진 뒤에도 계속 일부(3번 중 1번)는 기록만 해서 다시 채점 → 나빠지면 다시 꺼짐
2) 상한가·VI 관문 (국장) — 상한가까지 3% 안 남았거나 정적 VI(시가 ±10%) 1% 안이면 새로 안 삼 (위가 막혀 있어 손익비가 나쁨)
3) 실적 발표 피하기 — 미장: Finnhub 실적 일정(무료 키 FINNHUB_API_KEY · 🧰 도구 화면)에서 3일 안에 발표면 스윙 새로 안 삼
   · 급등 단타는 마감 전에 정리하니까 해당 없음 · 국장은 발표 예정일 공개 자료가 없어서 공시 악재 확인(뉴스)이 대신함
기록: _cache/early_stop.json · _cache/earnings_us.json
"""

from __future__ import annotations

import json
import os
import statistics as st
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from . import store
from .agents import COMPANY_DIR

KST = timezone(timedelta(hours=9))
EARLY_FRAC = 0.6        # 손절선의 60% 까지 내려오면 압력 확인 시작
PRESS = 0.35            # 체결 강도·매수 잔량 비중이 이 미만이면 '매도 압력'
AUTO_N, AUTO_GAIN, AUTO_WIN = 15, 0.3, 0.6
RECHECK_EVERY = 3       # 켜진 뒤에도 3번 중 1번은 기록만 (계속 채점)
UP_ROOM_MIN, VI_ROOM_MIN = 3.0, 1.0
EARN_DAYS = 3
_lock = threading.Lock()


def _file():
    return COMPANY_DIR / "_cache" / "early_stop.json"


def _load() -> dict:
    d = store.load(_file(), lambda: {})
    d.setdefault("open", {}); d.setdefault("done", []); d.setdefault("n_fire", 0)
    return d


def _num(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def pressure(f: dict) -> str:
    """매도 압력이 보이면 이유 한 줄 · 아니면 ''"""
    bs, ob = _num(f.get("m_buy_share")), _num(f.get("m_ob_imb"))
    why = []
    if bs is not None and bs < PRESS:
        why.append(f"체결 매수 비중 {bs:.0%}")
    if ob is not None and ob < PRESS:
        why.append(f"호가 매수 잔량 {ob:.0%}")
    return " · ".join(why)


def stats(d: dict | None = None) -> dict:
    d = d or _load()
    g = [x["gain"] for x in d["done"][-60:]]
    return {"n": len(g), "avg": round(st.fmean(g), 2) if g else None, "win": round(sum(1 for x in g if x > 0) / len(g), 2) if g else None}


def active(c: dict, d: dict | None = None) -> bool:
    mode = c.get("early_stop", "auto")
    if mode == "on":
        return True
    if mode != "auto":
        return False
    s = stats(d)
    return s["n"] >= AUTO_N and s["avg"] >= AUTO_GAIN and s["win"] >= AUTO_WIN


def early_stop(sym: str, market: str, avg: float, price: float, c: dict, feat: dict | None = None) -> str:
    """보유 급등주 하나 → 지금 일찍 나올지 (켜져 있으면 '조기 손절: …' · 아니면 '' + 시험 기록)"""
    mode = c.get("early_stop", "auto")
    if mode == "off" or not avg or not price:
        return ""
    sl = float(c.get("stop_loss_pct", 3))
    pnl = (price / avg - 1) * 100
    if pnl > -sl * EARLY_FRAC or pnl <= -sl:
        return ""
    if feat is None:
        try:
            from . import micro
            feat = micro.snapshot(sym, market, price=price)
        except Exception:
            feat = {}
    why = pressure(feat or {})
    if not why:
        return ""
    key = f"{market}:{sym}:{avg:.4f}"
    with _lock:
        d = _load()
        if key in d["open"]:
            return ""      # 이번 보유에서 이미 판단함 (시험 중이면 끝날 때 채점)
        on = active(c, d)
        d["n_fire"] = int(d.get("n_fire", 0)) + 1
        test = not on or d["n_fire"] % RECHECK_EVERY == 0
        d["open"][key] = {"t": time.time(), "px": price, "avg": avg, "pnl": round(pnl, 2), "why": why, "test": test}
        store.save(_file(), d)
    if test:
        return ""
    return f"조기 손절: 손절선 -{sl:g}% 가까이({pnl:+.1f}%) + 매도 압력({why})"


def settle(sym: str, market: str, exit_px: float, reason: str = "") -> None:
    """이 종목 매도 때: 열린 조기 손절 기록 채점 (시험만 · '일찍 나왔다면' 이 얼마나 나았나 %p)"""
    with _lock:
        d = _load()
        hit = [k for k in d["open"] if k.startswith(f"{market}:{sym}:")]
        if not hit:
            return
        for k in hit:
            o = d["open"].pop(k)
            if o.get("test") and exit_px:
                d["done"].append({"sym": sym, "m": market, "day": datetime.now(KST).strftime("%Y-%m-%d"), "early_pnl": o["pnl"],
                                  "end_pnl": round((exit_px / o["avg"] - 1) * 100, 2), "gain": round((o["px"] - exit_px) / o["avg"] * 100, 2),
                                  "why": o["why"], "exit": reason[:40]})
        d["done"] = d["done"][-300:]
        for k in [k for k, v in d["open"].items() if time.time() - v["t"] > 3 * 86400]:   # 다른 길로 정리된 지 오래된 건 버림
            d["open"].pop(k, None)
        store.save(_file(), d)


def entry_gate(sym: str, market: str, style: str, feat: dict, c: dict) -> str:
    """새로 살 때 막을 이유 (없으면 '')"""
    f = feat or {}
    if market == "KR" and style == "surge" and c.get("limit_gate", True):
        up, vi = _num(f.get("m_up_room")), _num(f.get("m_vi_room"))
        if up is not None and up < UP_ROOM_MIN:
            return f"🚧 상한가까지 {up:.1f}% — 위가 막혀 있어 안 삼"
        if vi is not None and vi < VI_ROOM_MIN:
            return f"🚧 VI(거래 2분 멈춤) 까지 {vi:.1f}% — 멈춘 뒤 방향 모름, 안 삼"
    if market == "US" and style == "swing" and c.get("earnings_gate", True):
        e = earnings_soon(sym)
        if e:
            return f"🚧 실적 발표 {e} — 발표 앞둔 스윙은 안 삼"
    return ""


# ---------- 미장 실적 일정 (Finnhub) ----------

def _earn_file():
    return COMPANY_DIR / "_cache" / "earnings_us.json"


def earnings_enabled() -> bool:
    return bool(os.environ.get("FINNHUB_API_KEY", "").strip())


def _fetch_calendar() -> dict:
    key = os.environ.get("FINNHUB_API_KEY", "").strip()
    today = datetime.now(KST).date()
    q = urllib.parse.urlencode({"from": today.isoformat(), "to": (today + timedelta(days=EARN_DAYS + 1)).isoformat(), "token": key})
    try:
        with urllib.request.urlopen("https://finnhub.io/api/v1/calendar/earnings?" + q, timeout=20) as r:
            data = json.loads(r.read())
    except Exception as e:   # 키가 주소에 있으니 오류 문구에 주소를 남기지 않음
        raise RuntimeError(f"Finnhub 접속 실패: {type(e).__name__}") from None
    return parse_calendar(data)


def parse_calendar(data) -> dict:
    out: dict = {}
    for x in (data or {}).get("earningsCalendar") or []:
        s, dt = str(x.get("symbol") or "").upper(), str(x.get("date") or "")
        if s and dt and (s not in out or dt < out[s]["date"]):
            out[s] = {"date": dt, "hour": x.get("hour") or ""}
    return out


def earnings_soon(sym: str) -> str:
    """미장 종목이 EARN_DAYS 안에 실적 발표면 '12-05 장 마감 후' 같은 한 줄 · 키 없거나 모르면 ''"""
    if not earnings_enabled():
        return ""
    d = store.load(_earn_file(), lambda: {})
    if time.time() - float(d.get("t", 0)) > 6 * 3600:
        try:
            d = {"t": time.time(), "cal": _fetch_calendar()}
        except Exception:
            d = {"t": time.time() - 5 * 3600, "cal": d.get("cal") or {}}   # 실패하면 1시간 뒤 다시
        store.save(_earn_file(), d)
    e = (d.get("cal") or {}).get(sym.upper().split(".")[0])
    if not e:
        return ""
    try:
        left = (datetime.strptime(e["date"], "%Y-%m-%d").date() - datetime.now(KST).date()).days
    except ValueError:
        return ""
    if left < 0 or left > EARN_DAYS:
        return ""
    hour = {"bmo": " 장 시작 전", "amc": " 장 마감 후"}.get(e.get("hour"), "")
    return f"{e['date'][5:]}{hour}"


def text(c: dict) -> str:
    s = stats()
    mode = c.get("early_stop", "auto")
    on = active(c)
    return (f"🚧 조기 손절: 모드 {mode} · {'켜짐' if on else '기록만'}"
            + (f" · 시험 {s['n']}건 · 일찍 나왔다면 평균 {s['avg']:+.2f}%p · {s['win']:.0%} 나음" if s["n"] else " · 아직 시험 기록 없음")
            + (f" (자동 켜짐 조건: {AUTO_N}건↑ · +{AUTO_GAIN}%p↑ · {AUTO_WIN:.0%}↑)" if mode == "auto" and not on else "")
            + f" · 실적 일정(미장) {'✅' if earnings_enabled() else '❌ Finnhub 키 없음'}"
            + _guard_text(c))


def _guard_text(c: dict) -> str:
    if not c.get("stop_guard", True):
        return " · 🛑 손절 1초 감시 꺼짐"
    from . import stopguard
    return f" · 🛑 손절 1초 감시 켜짐 (지금 {stopguard.STATS['watching']}종목 · 앱 켜진 뒤 바로 깨움 {stopguard.STATS['pokes']}번)"
