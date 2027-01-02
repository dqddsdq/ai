"""🔑 코인원 내 계좌 '보기만' (잔고 · 거래 수수료) — 주문·취소·출금 코드는 이 파일에 아예 없음.

- 키: 🧰 도구 화면에서 입력 → .env 의 COINONE_ACCESS_TOKEN / COINONE_SECRET_KEY (채팅에 붙여넣지 말 것)
- 코인원에서 키 만들 때: '잔고 조회'만 켜면 충분 (수수료 조회 포함) · 출금 권한은 절대 켜지 말 것 · 가능하면 IP 고정
- 부를 수 있는 주소는 ALLOWED 두 개뿐 (그 밖의 주소는 보내기 전에 막음 · selftest 가 검사)
- 잔고는 이 PC 화면(🪙 코인)에만 · GitHub 요약·로그·채팅 기록엔 안 남김
- 수수료: 실제 내 수수료율을 받아서 코인 가상 매매 계산에 씀 (6시간마다)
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

BASE = "https://api.coinone.co.kr"
ALLOWED = ("/v2.1/account/balance/all", "/v2.1/account/trade_fee")   # 보기만 — 여기 없는 주소는 절대 안 부름
_lock = threading.Lock()
_cache: dict = {"fee_t": 0.0, "fees": {}, "bal_t": 0.0, "bal": None, "err": ""}
FEE_TTL = 6 * 3600
BAL_TTL = 20


def has_keys() -> bool:
    return bool(os.environ.get("COINONE_ACCESS_TOKEN") and os.environ.get("COINONE_SECRET_KEY"))


def _post(path: str, timeout: int = 10) -> dict:
    if path not in ALLOWED:
        raise PermissionError("보기 전용: 허용 안 된 주소")
    tok, sec = os.environ.get("COINONE_ACCESS_TOKEN", ""), os.environ.get("COINONE_SECRET_KEY", "")
    if not (tok and sec):
        raise RuntimeError("코인원 키 없음 (🧰 도구 화면에서 입력)")
    payload = base64.b64encode(json.dumps({"access_token": tok, "nonce": str(uuid.uuid4())}).encode("utf-8"))
    sig = hmac.new(sec.encode("utf-8"), payload, hashlib.sha512).hexdigest()
    req = urllib.request.Request(BASE + path, data=payload, headers={
        "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "auto-trader/1.0",
        "X-COINONE-PAYLOAD": payload.decode("ascii"), "X-COINONE-SIGNATURE": sig})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode("utf-8"))
    if d.get("result") != "success":
        raise RuntimeError(f"코인원 응답 오류 {d.get('error_code')}")
    return d


def fees(force: bool = False) -> dict:
    """{코인(소문자): {"maker": %, "taker": %}} · 키 없거나 실패하면 {} (6시간 보관)"""
    if not has_keys():
        return {}
    with _lock:
        if not force and _cache["fees"] and time.time() - _cache["fee_t"] < FEE_TTL:
            return _cache["fees"]
        try:
            out = {}
            for x in _post("/v2.1/account/trade_fee").get("fee_rates") or []:
                if str(x.get("quote_currency", "")).upper() != "KRW":
                    continue
                out[str(x["target_currency"]).lower()] = {"maker": float(x["maker"]) * 100, "taker": float(x["taker"]) * 100}
            _cache.update(fees=out, fee_t=time.time(), err="")
        except Exception as e:
            _cache.update(err=f"수수료 조회 실패: {type(e).__name__}", fee_t=time.time() - FEE_TTL + 600)   # 10분 뒤 다시
        return _cache["fees"]


def balances(force: bool = False) -> list[dict] | None:
    """[{currency, available, limit, avg}] · 0 인 건 뺌 · 키 없으면 None (20초 보관) — 화면 표시용만"""
    if not has_keys():
        return None
    with _lock:
        if not force and _cache["bal"] is not None and time.time() - _cache["bal_t"] < BAL_TTL:
            return _cache["bal"]
        try:
            out = []
            for x in _post("/v2.1/account/balance/all").get("balances") or []:
                a, lim = float(x.get("available") or 0), float(x.get("limit") or 0)
                if a + lim > 0:
                    out.append({"currency": str(x["currency"]).upper(), "available": a, "limit": lim, "avg": float(x.get("average_price") or 0)})
            _cache.update(bal=out, bal_t=time.time(), err="")
        except Exception as e:
            _cache.update(err=f"잔고 조회 실패: {type(e).__name__}", bal_t=time.time())
        return _cache["bal"]


def account(tk: dict) -> dict:
    """🪙 화면용 (이 PC 에서만): 원화·코인별 평가액·평단 대비 % · 키 없으면 안내만"""
    if not has_keys():
        return {"keys": False, "msg": "🧰 도구 화면에 코인원 키(보기 전용 · 출금 권한 없이)를 넣으면 내 잔고가 보여요"}
    bal = balances()
    if bal is None:
        return {"keys": True, "msg": _cache["err"] or "조회 중"}
    rows, total = [], 0.0
    for b in bal:
        qty = b["available"] + b["limit"]
        if b["currency"] == "KRW":
            val, ret = qty, None
        else:
            px = float((tk.get(b["currency"].lower()) or {}).get("last") or 0)
            val = qty * px
            ret = round((px / b["avg"] - 1) * 100, 2) if px and b["avg"] else None
        total += val
        rows.append({"currency": b["currency"], "qty": qty, "value": round(val), "ret": ret, "locked": b["limit"] > 0})
    rows.sort(key=lambda r: -r["value"])
    return {"keys": True, "total": round(total), "rows": rows, "err": _cache["err"]}
