"""💰 코인 실전 (코인원) — 사장님이 🪙 화면에서 직접 켤 때만 · 채팅으로는 못 켬.

- 부를 수 있는 주소는 ALLOWED 셋뿐: 주문 넣기 · 주문 조회 · 잔고 조회 — ❌ 출금·입출금·주소 관련 코드는 아예 없음 (selftest 검사)
- 돈: coin_live_budget_krw 원 안에서만 (계좌에 더 있어도 안 씀) · 한 번에 최소 5,000원(코인원 최소 주문) 이상
- 무엇을 사나: 가상 전략 중 실력이 증명된 것(🤖 자동: 8건↑·평균 +·대조군보다 나음) 이 가상으로 살 때 같이 삼 — 또는 사장님이 고른 전략
- 파는 것: 봇이 산 수량만 (사장님이 따로 가진 코인은 절대 안 건드림) · 1초마다 그 전략 규칙(익절·손절·수익 지키기·시간 손절)
- 멈춤: 오늘 실전 손해가 예산의 coin_live_max_loss_pct% 넘으면 오늘은 새로 안 삼 · 3번 연속 손해면 1시간 쉼
- 주문은 시장가 + 가격 한도(limit_price: 사기 매도1호가 +0.3% · 팔기 매수1호가 −1%) → 얇은 호가에서 터무니없는 체결 막음
- 기록: _cache/coin_live.json (금액 포함 · GitHub 에 안 올라감) · GitHub 요약엔 % 만
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import threading
import time
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone

from . import store
from .agents import COMPANY_DIR

KST = timezone(timedelta(hours=9))
BASE = "https://api.coinone.co.kr"
ALLOWED = ("/v2.1/order", "/v2.1/order/detail", "/v2.1/account/balance/all")   # 주문·주문 조회·잔고 — 이 밖은 절대 안 부름
MIN_ORDER = 5000.0
BUY_CAP = 0.3     # % 매도1호가 위로 이 이상은 안 삼
SELL_FLOOR = 1.0  # % 매수1호가 아래로 이 이하로는 안 팜 (못 팔면 다음 초에 다시)
AUTO_MIN_N = 8
_lock = threading.Lock()
_err = {"n": 0, "t": 0.0}


def _file():
    return COMPANY_DIR / "_cache" / "coin_live.json"


def _now() -> str:
    return datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S")


def _today() -> str:
    return datetime.now(KST).strftime("%Y-%m-%d")


def has_keys() -> bool:
    return bool(os.environ.get("COINONE_ACCESS_TOKEN") and os.environ.get("COINONE_SECRET_KEY"))


def _post(path: str, body: dict | None = None, timeout: int = 10) -> dict:
    if path not in ALLOWED:
        raise PermissionError("허용 안 된 주소")
    tok, sec = os.environ.get("COINONE_ACCESS_TOKEN", ""), os.environ.get("COINONE_SECRET_KEY", "")
    if not (tok and sec):
        raise RuntimeError("코인원 키 없음")
    payload = base64.b64encode(json.dumps({**(body or {}), "access_token": tok, "nonce": str(uuid.uuid4())}).encode("utf-8"))
    sig = hmac.new(sec.encode("utf-8"), payload, hashlib.sha512).hexdigest()
    req = urllib.request.Request(BASE + path, data=payload, headers={
        "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "auto-trader/1.0",
        "X-COINONE-PAYLOAD": payload.decode("ascii"), "X-COINONE-SIGNATURE": sig})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode("utf-8"))
    if d.get("result") != "success":
        raise RuntimeError(f"코인원 오류 {d.get('error_code')} {str(d.get('error_msg') or '')[:60]}")
    return d


def _bal() -> dict:
    """{통화(대문자): 가용 수량}"""
    return {str(x["currency"]).upper(): float(x.get("available") or 0) for x in _post("/v2.1/account/balance/all").get("balances") or []}


def _fmt(x: float, nd: int = 8) -> str:
    s = f"{x:.{nd}f}"
    if "." in s:   # 소수점 뒤 0 만 지움 (9950 → 995 처럼 정수 0 을 지우면 안 됨)
        s = s.rstrip("0").rstrip(".")
    return s or "0"


_units: dict = {}


def _market(coin: str) -> dict:
    """공개 정보: 가격 단위·최소 주문 (하루 보관)"""
    m = _units.get(coin)
    if m and time.time() - m["t"] < 86400:
        return m
    req = urllib.request.Request(f"{BASE}/public/v2/markets/KRW/{coin.upper()}", headers={"Accept": "application/json", "User-Agent": "auto-trader/1.0"})
    with urllib.request.urlopen(req, timeout=10) as r:   # noqa: S310 (공개 GET)
        x = (json.loads(r.read().decode("utf-8")).get("markets") or [{}])[0]
    m = {"unit": float(x.get("price_unit") or 0), "min": float(x.get("min_order_amount") or MIN_ORDER),
         "ok": int(x.get("trade_status", 1)) == 1 and int(x.get("maintenance_status", 0)) == 0, "t": time.time()}
    _units[coin] = m
    return m


def _tick_round(px: float, unit: float, up: bool) -> float:
    if unit <= 0:
        return px
    import math
    n = px / unit
    return round((math.ceil(n - 1e-9) if up else math.floor(n + 1e-9)) * unit, 8)


def _order(side: str, coin: str, *, amount: float | None = None, qty: float | None = None, limit_price: float | None = None) -> str:
    body = {"side": side, "quote_currency": "KRW", "target_currency": coin.upper(), "type": "MARKET"}
    if side == "BUY":
        body["amount"] = _fmt(amount, 0)
    else:
        body["qty"] = _fmt(qty)
    if limit_price:
        body["limit_price"] = _fmt(limit_price, 4)
    return str(_post("/v2.1/order", body).get("order_id") or "")


def _detail(coin: str, oid: str) -> dict:
    try:
        return _post("/v2.1/order/detail", {"quote_currency": "KRW", "target_currency": coin.upper(), "order_id": oid}).get("order") or {}
    except Exception:
        return {}


def load() -> dict:
    d = store.load(_file(), lambda: {})
    d.setdefault("pos", {}); d.setdefault("trades", []); d.setdefault("day", ""); d.setdefault("day_pnl", 0.0)
    d.setdefault("halt_until", 0.0); d.setdefault("streak", 0); d.setdefault("last", "")
    return d


def pick(c: dict, rows: list[dict]) -> tuple[str | None, str]:
    """실전에 따라 할 전략 (id, 이유)"""
    want = str(c.get("coin_live_strat") or "auto")
    if want != "auto":
        return (want, "사장님이 고른 전략") if any(r["id"] == want for r in rows) else (None, f"전략 {want} 없음")
    ok = [r for r in rows if r["id"] not in ("R0", "R1") and r.get("n", 0) >= AUTO_MIN_N and (r.get("avg") or 0) > 0
          and (r.get("edge") is None or r["edge"] > 0)]
    if not ok:
        return None, f"🤖 자격 갖춘 전략 기다리는 중 (가상 {AUTO_MIN_N}건↑ · 평균 + · 대조군보다 나음)"
    best = max(ok, key=lambda r: (r["avg"], r["n"]))
    return best["id"], f"🤖 자동: {best['name']} (가상 {best['n']}건 평균 {best['avg']:+.2f}%)"


def _status_ok(c: dict, d: dict) -> str:
    if not c.get("coin_live"):
        return "꺼짐"
    if not has_keys():
        return "키 없음"
    if d["day"] != _today():
        d.update(day=_today(), day_pnl=0.0)
    budget = float(c.get("coin_live_budget_krw", 10000))
    if d["day_pnl"] <= -budget * float(c.get("coin_live_max_loss_pct", 5)) / 100:
        return "오늘 손해 한도 → 내일까지 새로 안 삼"
    if d["halt_until"] > time.time():
        return "3번 연속 손해 → 잠깐 쉼"
    return ""


def on_signal(c: dict, sid: str, coin: str, paper_pos: dict, strat: dict, tk: dict, rows: list[dict], log=print) -> str:
    """가상 전략 sid 가 coin 을 샀을 때 → 실전도 살지"""
    with _lock:
        d = load()
        if _status_ok(c, d):
            return ""
        chosen, _ = pick(c, rows)
        if chosen != sid or coin in d["pos"]:
            return ""
        budget = float(c.get("coin_live_budget_krw", 10000))
        used = sum(float(p["cost"]) for p in d["pos"].values())
        slots = max(1, int(budget // (MIN_ORDER * 1.1)))
        if len(d["pos"]) >= slots:
            return ""
        t = tk.get(coin) or {}
        if not t.get("ask"):
            return ""
        try:
            mk = _market(coin)
            if not mk["ok"]:
                return ""
            b0 = _bal()
            amt = int(min(budget / slots, budget - used, b0.get("KRW", 0) * 0.995))
            if amt < max(MIN_ORDER, mk["min"]) * 1.02:
                return ""
            oid = _order("BUY", coin, amount=amt, limit_price=_tick_round(t["ask"] * (1 + BUY_CAP / 100), mk["unit"], up=False))
            time.sleep(0.6)
            b1 = _bal()
        except Exception as e:
            _note_err(log, "사기", e)
            return ""
        got = b1.get(coin.upper(), 0) - b0.get(coin.upper(), 0)   # 봇이 산 만큼만 (수수료 빠진 실제 수량)
        spent = b0.get("KRW", 0) - b1.get("KRW", 0)
        if got <= 0 or spent <= 0:
            od = _detail(coin, oid)
            got = float(od.get("executed_qty") or 0)
            spent = got * float(od.get("average_executed_price") or 0)
            if got <= 0:
                log(f"💰🪙 실전 매수 체결 안 됨 ({coin.upper()}) — 가격 한도 안에 물량 없음")
                return ""
        px = spent / got
        d["pos"][coin] = {"qty": got, "cost": spent, "px": px, "hi": px, "t": time.time(), "at": _now(), "sid": sid, "oid": oid,
                          "tp": float(paper_pos.get("tp") or strat["tp"]), "sl": strat["sl"], "trail": strat["trail"],
                          "hold": strat["hold"], "time_min": strat["time_min"], "miss": 0}
        d["last"] = _now()
        store.save(_file(), d)
    msg = f"💰🪙 실전 매수 {coin.upper()} ({strat['name']} 따라) {spent:,.0f}원"
    log(msg)
    return msg


def _note_err(log, what: str, e: Exception) -> None:
    _err["n"] += 1
    if _err["n"] in (1, 5, 20, 100) or time.time() - _err["t"] > 600:
        log(f"💰🪙 실전 {what} 오류 ({_err['n']}번째): {type(e).__name__}: {str(e)[:120]}")
        _err["t"] = time.time()


def tick(c: dict, tk: dict, log=print) -> list[str]:
    """1초마다: 실전 보유 정리 (봇이 산 수량만)"""
    out: list[str] = []
    if not has_keys():
        return out
    with _lock:
        d = load()
        if not d["pos"]:
            return out
        now = time.time()
        for coin, p in list(d["pos"].items()):
            t = tk.get(coin) or {}
            bid = float(t.get("bid") or 0)
            if not bid:
                continue
            r = (bid / p["px"] - 1) * 100
            p["hi"] = max(float(p["hi"]), bid)
            peak = (p["hi"] / p["px"] - 1) * 100
            drop = (bid / p["hi"] - 1) * 100
            mins = (now - p["t"]) / 60
            why = ("익절" if r >= p["tp"] else "손절" if r <= -p["sl"] else
                   "수익 지키기" if peak >= p["trail"] and drop <= -p["trail"] else
                   "시간 손절" if mins >= p["time_min"] and peak < 0.5 else "최대 보유" if mins >= p["hold"] else "")
            if not why:
                continue
            try:
                b0 = _bal()
                have = b0.get(coin.upper(), 0)
                qty = min(p["qty"], have)
                if qty * bid < MIN_ORDER * 0.5:   # 사장님이 이미 팔았거나 거의 없음 → 3번 확인 뒤 기록만 정리
                    p["miss"] = int(p.get("miss", 0)) + 1
                    if p["miss"] >= 3:
                        d["trades"].append({"coin": coin, "in": p["at"], "out": _now(), "ret": None, "why": "외부 정리", "sid": p["sid"]})
                        del d["pos"][coin]
                    continue
                _order("SELL", coin, qty=qty, limit_price=_tick_round(bid * (1 - SELL_FLOOR / 100), _market(coin)["unit"], up=True))
                time.sleep(0.6)
                b1 = _bal()
            except Exception as e:
                _note_err(log, "팔기", e)
                continue
            got = b1.get("KRW", 0) - b0.get("KRW", 0)
            sold = have - b1.get(coin.upper(), 0)
            if sold <= 0 or got <= 0:   # 못 팔림 (가격 한도) → 다음 초에 다시
                continue
            cost_part = p["cost"] * min(1.0, sold / p["qty"])
            ret = (got / cost_part - 1) * 100
            pnl = got - cost_part
            d["day_pnl"] = float(d.get("day_pnl", 0)) + pnl
            d["streak"] = d["streak"] + 1 if pnl < 0 else 0
            if d["streak"] >= 3:
                d["halt_until"], d["streak"] = now + 3600, 0
            d["trades"].append({"coin": coin, "in": p["at"], "out": _now(), "ret": round(ret, 3), "pnl": round(pnl), "why": why,
                                "sid": p["sid"], "mins": round(mins)})
            d["trades"] = d["trades"][-500:]
            left = p["qty"] - sold
            if left * bid >= MIN_ORDER * 0.5:   # 덜 팔렸으면 남은 것 다음 초에
                p.update(qty=left, cost=p["cost"] - cost_part)
            else:
                del d["pos"][coin]
            out.append(f"💰🪙 실전 {why} {coin.upper()} {ret:+.2f}% ({pnl:+,.0f}원)")
        d["last"] = _now()
        store.save(_file(), d)
    return out


def status(c: dict, rows: list[dict], tk: dict) -> dict:
    """🪙 화면용 (이 PC 에서만)"""
    d = load()
    chosen, why = pick(c, rows)
    st_ = _status_ok(c, d) if c.get("coin_live") else "꺼짐"
    pos = []
    for coin, p in d["pos"].items():
        bid = float((tk.get(coin) or {}).get("bid") or 0)
        pos.append({"coin": coin.upper(), "sid": p["sid"], "cost": round(p["cost"]), "mins": round((time.time() - p["t"]) / 60),
                    "ret": round((bid / p["px"] - 1) * 100, 2) if bid else None, "tp": p["tp"], "sl": p["sl"]})
    done = [t for t in d["trades"] if t.get("ret") is not None]
    return {"on": bool(c.get("coin_live")), "keys": has_keys(), "block": st_, "chosen": chosen, "why": why, "pos": pos,
            "recent": list(reversed(d["trades"][-20:])), "n": len(done),
            "avg": round(sum(t["ret"] for t in done) / len(done), 2) if done else None,
            "win": round(sum(t["ret"] > 0 for t in done) / len(done) * 100) if done else None,
            "pnl_today": round(d["day_pnl"]) if d["day"] == _today() else 0, "total_pnl": round(sum(t.get("pnl") or 0 for t in done))}


def pct_summary() -> dict:
    """GitHub 요약용 — % 만 (금액·수량·코인 이름 없음)"""
    done = [t for t in load()["trades"] if t.get("ret") is not None]
    r = [float(t["ret"]) for t in done]
    by: dict = {}
    for t in done:
        by.setdefault(t.get("why", "?"), []).append(float(t["ret"]))
    return {"n": len(r), "avg": round(sum(r) / len(r), 2) if r else None, "win": round(sum(x > 0 for x in r) / len(r) * 100) if r else None,
            "by_exit": {k: {"n": len(v), "avg": round(sum(v) / len(v), 2)} for k, v in by.items()}}
