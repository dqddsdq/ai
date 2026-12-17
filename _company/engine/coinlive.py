"""💰 코인 실전 (코인원) — 사장님이 🪙 화면에서 직접 켤 때만 · 채팅으로는 못 켬.

- 부를 수 있는 주소는 ALLOWED 셋뿐: 주문 넣기 · 주문 조회 · 잔고 조회 — ❌ 출금·입출금·주소 관련 코드는 아예 없음 (selftest 검사)
- 돈: 계좌 원화(현금)만 · 빌려서 사는 것 없음 · coin_live_budget_krw 0 = 원화 전부, 숫자 = 그 원 안에서만 · 한 번에 최소 5,000원 (코인원 최소 주문)
- 무엇을 사나: 🤖 자동 = 지금 가상에서 잘하는 상위 3 전략(최근 30건)이 살 때 같이 삼 · 가상 30건↑ 수수료 빼고 플러스인 전략만 (없으면 실전 쉼)
  · 실전에서 5건↑ 최근 평균이 − 인 전략은 실전에선 뺌 (실전 결과로 배움) — 또는 사장님이 고른 전략
- 파는 것: 봇이 산 수량만 (사장님이 따로 가진 코인은 절대 안 건드림) · 1초마다 그 전략 규칙(익절·손절·수익 지키기·시간 손절)
- 멈춤: 기본은 없음 (사장님 요청) · coin_live_max_loss_pct 를 넣으면 그 % 넘게 잃은 날은 새로 안 삼 + 3연속 손해 1시간 쉼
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
ALLOWED = ("/v2.1/order", "/v2.1/order/detail", "/v2.1/order/cancel", "/v2.1/account/balance/all")   # 주문·주문 조회·봇 주문 취소·잔고 — 이 밖은 절대 안 부름
MIN_ORDER = 5000.0
BUY_CAP = 0.3     # % 매도1호가 위로 이 이상은 안 삼
SELL_FLOOR = 1.0  # % 매수1호가 아래로 이 이하로는 안 팜 (못 팔면 다음 초에 다시)
MAX_WAIT = 30    # 초 · 📌 지정가 매수가 이 안에 다 안 채워지면 남은 건 취소 (봇이 낸 주문 번호만)
MAX_SLOTS = 10   # 동시에 가질 코인 수 최대 (원화가 많아도 이만큼 나눠서)
_lock = threading.Lock()
_err = {"n": 0, "t": 0.0}
_diag: dict = {"signal": "", "skip": "", "err": "", "buy": ""}   # 🔎 왜 안 사는지 화면에 보여 주기용 (메모리만)


def _d(k: str, msg: str) -> str:
    _diag[k] = datetime.now(KST).strftime("%m-%d %H:%M:%S ") + msg
    return ""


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


def _limit_buy(coin: str, price: float, qty: float) -> str:
    """📌 지정가 매수 (post_only: 바로 체결될 값이면 거래소가 거절 → 항상 메이커)"""
    body = {"side": "BUY", "quote_currency": "KRW", "target_currency": coin.upper(), "type": "LIMIT",
            "price": _fmt(price, 4), "qty": _fmt(qty), "post_only": True}
    return str(_post("/v2.1/order", body).get("order_id") or "")


def _cancel(coin: str, oid: str) -> None:
    """봇이 낸 주문 번호 하나만 취소 (사장님 주문은 번호를 모르니 못 건드림)"""
    _post("/v2.1/order/cancel", {"order_id": oid, "quote_currency": "KRW", "target_currency": coin.upper()})


def _detail(coin: str, oid: str) -> dict:
    try:
        return _post("/v2.1/order/detail", {"quote_currency": "KRW", "target_currency": coin.upper(), "order_id": oid}).get("order") or {}
    except Exception:
        return {}


def load() -> dict:
    d = store.load(_file(), lambda: {})
    d.setdefault("pos", {}); d.setdefault("trades", []); d.setdefault("day", ""); d.setdefault("day_pnl", 0.0)
    d.setdefault("halt_until", 0.0); d.setdefault("streak", 0); d.setdefault("last", ""); d.setdefault("wait", {})
    return d


TOP_K = 3
MIN_PROOF = 30      # 실전 따라 하려면 가상 거래 최소 건수


def live_stat(d: dict) -> dict:
    """전략별 실전 성적 {sid: [ret...]} — 실전에서 계속 지면 가상이 좋아도 실전에선 뺌"""
    by: dict = {}
    for t in d.get("trades") or []:
        if t.get("ret") is not None:
            by.setdefault(t.get("sid"), []).append(float(t["ret"]))
    return by


def pick(c: dict, rows: list[dict], d: dict | None = None) -> tuple[list[str], str]:
    """실전에 따라 할 전략들 (ids, 이유) — 🤖 자동: 지금 잘하는 상위 TOP_K (최근 30건 평균 기준 · 기다림 없음)"""
    want = str(c.get("coin_live_strat") or "auto")
    if want != "auto":
        return ([want], "사장님이 고른 전략") if any(r["id"] == want for r in rows) else ([], f"전략 {want} 없음")
    ls = live_stat(d or load())
    bad_live = {k for k, v in ls.items() if len(v) >= 5 and sum(v[-10:]) / len(v[-10:]) < 0}   # 실전 최근 10건 평균 − → 실전 제외
    pool = [r for r in rows if r["id"] not in ("R0", "R1") and not r.get("retired") and r["id"] not in bad_live]
    # ✅ 검증된 전략만: 가상 MIN_PROOF 건↑ · 수수료 뺀 전체 평균 +  · 최근 30건도 + · 대조군보다 나쁘지 않음
    scored = [r for r in pool if r.get("n", 0) >= MIN_PROOF and float(r.get("avg") or 0) > 0
              and (r.get("recent") is None or r["recent"] > 0) and (r.get("edge") is None or r["edge"] > 0)]
    scored.sort(key=lambda r: -(r.get("recent") if r.get("recent") is not None else r["avg"]))
    ids = [r["id"] for r in scored[:TOP_K]]
    if not ids:   # 검증된 전략이 없으면 실전은 쉼 (가상으로 계속 배움 · 예전엔 지는 전략으로라도 샀음)
        return [], (f"🤖 자동: 가상 {MIN_PROOF}건↑ · 수수료 빼고 플러스인 전략이 아직 없어 실전은 쉬어요 (가상으로 계속 배움)"
                    + (f" · 실전에서 진 전략 제외: {', '.join(sorted(bad_live))}" if bad_live else ""))
    names = {r["id"]: r["name"] for r in rows}
    return ids, "🤖 자동: 지금 잘하는 " + " · ".join(names.get(i, i) for i in ids) + (f" (실전에서 진 전략 제외: {', '.join(sorted(bad_live))})" if bad_live else "")


def _status_ok(c: dict, d: dict) -> str:
    if not c.get("coin_live"):
        return "꺼짐"
    if not has_keys():
        return "키 없음"
    if d["day"] != _today():
        d.update(day=_today(), day_pnl=0.0, day_base=0.0)
    lim = float(c.get("coin_live_max_loss_pct", 0) or 0)   # 0 = 제한 없음 (기본)
    if lim > 0:
        base = float(c.get("coin_live_budget_krw", 0) or 0) or float(d.get("day_base") or 0)
        if base and d["day_pnl"] <= -base * lim / 100:
            return "오늘 손해 한도 → 내일까지 새로 안 삼"
        if d["halt_until"] > time.time():
            return "3번 연속 손해 → 잠깐 쉼"
    return ""


def on_signal(c: dict, sid: str, coin: str, paper_pos: dict, strat: dict, tk: dict, rows: list[dict], log=print) -> str:
    """가상 전략 sid 가 coin 을 샀을 때 → 실전도 살지"""
    with _lock:
        d = load()
        blk = _status_ok(c, d)
        if blk:
            return _d("skip", f"{sid} 가 {coin.upper()} 샀지만 실전 안 함 — {blk}")
        chosen, _ = pick(c, rows, d)
        _d("signal", f"{sid} 가상 매수 {coin.upper()}")
        if sid not in chosen:
            return ""
        if coin in d["pos"] or coin in d["wait"]:
            return _d("skip", f"{coin.upper()} 이미 실전 보유")
        t = tk.get(coin) or {}
        if not t.get("ask"):
            return ""
        used = sum(float(p["cost"]) for p in d["pos"].values()) + sum(float(w["amt"]) for w in d["wait"].values())
        try:
            mk = _market(coin)
            if not mk["ok"]:
                return _d("skip", f"{coin.upper()} 거래 정지·점검 중")
            b0 = _bal()
            cash = b0.get("KRW", 0)   # 현금(원화)만 · 빌려서 사는 건 없음
            budget = float(c.get("coin_live_budget_krw", 0) or 0) or (cash + used)   # 0 = 계좌 원화 전부
            if not d.get("day_base"):
                d["day_base"] = budget
            slots = max(1, min(MAX_SLOTS, int(budget // (MIN_ORDER * 1.1))))
            if len(d["pos"]) + len(d["wait"]) >= slots:
                return _d("skip", f"자리 다 참 ({len(d['pos'])}/{slots} · 원화가 더 있으면 늘어남)")
            amt = int(min(budget / slots, budget - used, cash * 0.995))
            if amt < max(MIN_ORDER, mk["min"]) * 1.02:
                return _d("skip", f"원화 부족 (살 수 있는 돈 {amt:,}원 · 최소 주문 {max(MIN_ORDER, mk['min']):,.0f}원)")
            if strat.get("maker") and t.get("bid"):   # 📌 지정가: 매수1호가에 걸어 두고 1초마다 확인 (30초 지나면 남은 것 취소)
                px_l = _tick_round(float(t["bid"]), mk["unit"], up=False)
                oid = _limit_buy(coin, px_l, amt / px_l)
                d["wait"][coin] = {"oid": oid, "sid": sid, "t": time.time(), "px": px_l, "amt": amt, "c0": b0.get(coin.upper(), 0),
                                   "tp": float(paper_pos.get("tp") or strat["tp"]), "sl": strat["sl"], "trail": strat["trail"],
                                   "hold": strat["hold"], "time_min": strat["time_min"]}
                d["last"] = _now()
                store.save(_file(), d)
                msg = f"💰🪙 실전 지정가 매수 걸어 둠 {coin.upper()} ({strat['name']} 따라) {amt:,}원"
                _d("buy", f"{coin.upper()} 지정가 {amt:,}원 걸어 둠")
                log(msg)
                return msg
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
                return _d("skip", f"{coin.upper()} 체결 안 됨 (가격 한도 안에 물량 없음)")
        px = spent / got
        d["pos"][coin] = {"qty": got, "cost": spent, "px": px, "hi": px, "t": time.time(), "at": _now(), "sid": sid, "oid": oid,
                          "tp": float(paper_pos.get("tp") or strat["tp"]), "sl": strat["sl"], "trail": strat["trail"],
                          "hold": strat["hold"], "time_min": strat["time_min"], "miss": 0,
                          "slip_buy": round((px / t["ask"] - 1) * 100 - _fee_real(c, coin), 4)}   # 신호 때 매도1호가보다 얼마나 비싸게 샀나 (수수료 뺀)
        d["last"] = _now()
        store.save(_file(), d)
    msg = f"💰🪙 실전 매수 {coin.upper()} ({strat['name']} 따라) {spent:,.0f}원"
    _d("buy", f"{coin.upper()} {spent:,.0f}원")
    log(msg)
    return msg


def _note_err(log, what: str, e: Exception) -> None:
    _err["n"] += 1
    _d("err", f"{what}: {type(e).__name__}: {str(e)[:100]}")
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
        if not d["pos"] and not d["wait"]:
            return out
        now = time.time()
        out += _waits(c, d, log)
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
                   "시간 손절" if mins >= p["time_min"] and peak < min(0.5, p["tp"] / 2) and r <= 0.05 else "최대 보유" if mins >= p["hold"] else "")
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
            if d["streak"] >= 3 and float(c.get("coin_live_max_loss_pct", 0) or 0) > 0:
                d["halt_until"], d["streak"] = now + 3600, 0
            slip_sell = round((1 - (got / sold) / bid) * 100 - _fee_real(c, coin), 4)   # 매수1호가보다 얼마나 싸게 팔렸나 (수수료 뺀)
            d["trades"].append({"coin": coin, "in": p["at"], "out": _now(), "ret": round(ret, 3), "pnl": round(pnl), "why": why,
                                "sid": p["sid"], "mins": round(mins), "slip_buy": p.get("slip_buy"), "slip_sell": slip_sell, "maker": bool(p.get("maker"))})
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


def _waits(c: dict, d: dict, log=print) -> list[str]:
    """📌 걸어 둔 지정가 매수 확인: 다 채워졌거나 30초 지났으면(남은 건 취소) 채워진 만큼만 봇 보유로 · 실전 꺼지면 바로 취소"""
    out: list[str] = []
    now = time.time()
    for coin, w in list(d["wait"].items()):
        od = _detail(coin, w["oid"])
        st_ = str(od.get("status") or "").upper()
        done = st_ in ("FILLED", "CANCELED", "CANCELLED")
        if not done and (now - w["t"] > MAX_WAIT or not c.get("coin_live")):
            try:
                _cancel(coin, w["oid"])
            except Exception as e:
                if now - w["t"] < MAX_WAIT * 4:   # 취소가 안 되면 다음 초에 다시 (계속 안 되면 체결 확인만)
                    _note_err(log, "지정가 취소", e)
                    continue
            od = _detail(coin, w["oid"]) or od
            done = True
        if not done:
            continue
        ex = float(od.get("executed_qty") or 0)
        try:
            got = min(ex, _bal().get(coin.upper(), 0) - float(w.get("c0", 0))) if ex > 0 else 0.0
        except Exception:
            got = ex
        got = got if got > 0 else ex
        del d["wait"][coin]
        if ex <= 0:
            _d("skip", f"{coin.upper()} 지정가 안 채워져 취소")
            continue
        avg = float(od.get("average_executed_price") or w["px"])
        try:
            from . import coin as _coin
            fee_m = _coin._fees(c, coin, maker=True)[1]
        except Exception:
            fee_m = 0.0
        spent = ex * avg * (1 + fee_m)
        d["pos"][coin] = {"qty": got, "cost": spent, "px": spent / got, "hi": spent / got, "t": now, "at": _now(), "sid": w["sid"], "oid": w["oid"],
                          "tp": w["tp"], "sl": w["sl"], "trail": w["trail"], "hold": w["hold"], "time_min": w["time_min"], "miss": 0,
                          "maker": True}
        msg = f"💰🪙 실전 지정가 매수 채워짐 {coin.upper()} {spent:,.0f}원 ({round(now - w['t'])}초)"
        _d("buy", msg)
        log(msg)
        out.append(msg)
    return out


def status(c: dict, rows: list[dict], tk: dict) -> dict:
    """🪙 화면용 (이 PC 에서만)"""
    d = load()
    chosen, why = pick(c, rows, d)
    st_ = _status_ok(c, d) if c.get("coin_live") else "꺼짐"
    pos = []
    for coin, p in d["pos"].items():
        bid = float((tk.get(coin) or {}).get("bid") or 0)
        pos.append({"coin": coin.upper(), "sid": p["sid"], "cost": round(p["cost"]), "mins": round((time.time() - p["t"]) / 60),
                    "ret": round((bid / p["px"] - 1) * 100, 2) if bid else None, "tp": p["tp"], "sl": p["sl"]})
    for coin, w in d["wait"].items():   # 📌 걸어 둔 지정가 (아직 안 채워짐)
        pos.append({"coin": coin.upper(), "sid": f"{w['sid']} 📌지정가 대기", "cost": round(w["amt"]), "mins": round((time.time() - w["t"]) / 60),
                    "ret": None, "tp": w["tp"], "sl": w["sl"]})
    done = [t for t in d["trades"] if t.get("ret") is not None]
    return {"on": bool(c.get("coin_live")), "keys": has_keys(), "block": st_, "chosen": chosen, "why": why, "pos": pos, "diag": dict(_diag),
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


def text(c: dict, rows: list[dict]) -> str:
    """💬 채팅 봇용 한 줄 요약 (% 만 · 금액·잔고 없음) — 코인 질문에 답할 수 있게"""
    try:
        st_ = status(c, rows, {})
    except Exception as e:
        return f"💰 코인 실전: 상태 확인 오류 {type(e).__name__}"
    g = st_.get("diag") or {}
    parts = [f"💰 코인 실전(코인원): {'켜짐' if st_['on'] else '꺼짐'}", f"키 {'있음' if st_['keys'] else '없음'}"]
    if st_["on"] and st_.get("block"):
        parts.append(f"막힘: {st_['block']}")
    parts.append(st_.get("why") or "")
    if st_.get("n"):
        parts.append(f"끝난 실전 {st_['n']}건 평균 {st_['avg']:+.2f}% 승률 {st_['win']}%")
    parts.append(f"지금 실전 보유 {len(st_.get('pos') or [])}개")
    for k, lab in (("signal", "마지막 가상 매수 신호"), ("buy", "마지막 실전 매수"), ("skip", "마지막으로 안 산 이유"), ("err", "마지막 실전 오류")):
        if g.get(k):
            v = g[k] if k != "buy" else " ".join(g[k].split(" ")[:3])   # 실전 매수는 시각·코인만 (금액 빼고)
            parts.append(f"{lab}: {v}")
    parts.append("규칙: 현금만·출금 없음·봇이 산 수량만 팜·🪙 화면에서만 켬 · 지금 잘하는 가상 상위 3 전략을 따라 삼")
    return " · ".join(p for p in parts if p)


def _fee_real(c: dict, coin: str) -> float:
    try:
        from . import coin as _coin
        return _coin._fees(c, coin)[1] * 100
    except Exception:
        return 0.0


def slip_est() -> float | None:
    """🤖 실전 체결이 호가보다 한쪽에 평균 얼마나 불리했나(%) — 최근 20건 중앙값 · 10건↑일 때만 · 0.02~0.1 로 묶음 (가상 계산에 씀)"""
    xs = []
    for t in load()["trades"][-20:]:
        if isinstance(t.get("slip_buy"), (int, float)) and isinstance(t.get("slip_sell"), (int, float)):
            xs.append((t["slip_buy"] + t["slip_sell"]) / 2)
    if len(xs) < 10:
        return None
    xs.sort()
    return round(min(0.1, max(0.02, xs[len(xs) // 2])), 4)
