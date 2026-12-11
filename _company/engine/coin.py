"""🪙 코인 가상 매매 (코인원 공개 시세 · 키 필요 없음 · 주문 코드 없음 — 실제 돈은 절대 안 씀).

- 시세: 코인원 공개 API (모든 원화 코인 한 번에 + 후보만 1분봉) · 24시간
- 전략 8개를 동시에 가상으로: 모멘텀 4 · 눌림 2 · 대형 코인 추세 1 · 🎲 무작위 대조군 1 — 각자 가상 100만 원 (돈 단위는 화면에 안 씀, % 로만 비교)
- 체결은 불리하게: 사기 = 그 순간 매도 1호가 + 0.05% · 팔기 = 매수 1호가 − 0.05% · 수수료 양쪽 coin_fee_pct
  (코인원 수수료 안내: 앱·웹 기본 0.25% · Open API 기본 0.02% (지금 이벤트 0%) — 자동매매는 Open API 라 0.02% 로 계산)
  (코인원은 거래가 얇은 코인이 많아서 '현재가'로 계산하면 실제보다 좋게 나옴)
- 거르기: 하루 거래대금 coin_min_value 원↑ · 스테이블코인 제외 · 호가 차이 0.5%↑ 제외 · 손해 본 코인은 30분 재진입 금지
- 기록: _cache/coin_state.json · 성적은 % 로만 (perfreport 가 GitHub 요약에 넣음)
- 실전: coinlive.py (🪙 화면에서 사장님이 직접 켤 때만 · 이 파일엔 주문 코드 없음)
"""

from __future__ import annotations

import json
import random
import statistics as st
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone

from . import store
from .agents import COMPANY_DIR

KST = timezone(timedelta(hours=9))
API = "https://api.coinone.co.kr/public/v2"
STABLE = {"usdt", "usdc", "dai", "tusd", "busd", "krwx", "usde", "fdusd", "pyusd"}
BOOK = 1_000_000.0
MAX_POS = 3
SLIP = 0.05          # % 한쪽 (호가 위에 더)
LOSS_COOLDOWN = 30 * 60
MAKER_WAIT = 30      # 초 · 지정가 매수가 이 안에 안 채워지면 취소
SCAN_EVERY = 15      # 초 · 1분봉·호가창 후보 확인 간격 (따로 도는 스레드 · 보유 정리는 1초마다)
SCAN_TOP = 25        # 오늘 많이 오른 순 이만큼만 1분봉 받음
_lock = threading.Lock()
_thread = None
_cache: dict = {"t": 0.0, "tickers": {}, "scan_t": 0.0, "feats": {}}

# 전략: 진입 조건 + 매도 규칙 (익절 tp · 손절 sl · 수익 지키기 trail(최고 수익이 trail 이상 난 뒤 고점 대비 −trail) · 최대 보유 hold 분 ·
#       시간 손절: time_min 분 안에 최고 수익이 익절 목표의 절반(최대 +0.5%)도 못 갔고 지금 본전 이하면 정리)
STRATS = [
    {"id": "M1", "name": "모멘텀 기본", "ret5": 1.5, "vol": 3, "tp": 3.0, "sl": 2.0, "trail": 1.5, "hold": 60, "time_min": 20},
    {"id": "M2", "name": "모멘텀 강하게", "ret5": 2.0, "vol": 4, "tp": 5.0, "sl": 3.0, "trail": 2.0, "hold": 90, "time_min": 30},
    {"id": "M3", "name": "짧게 치고 빠지기", "ret5": 1.0, "vol": 2, "tp": 2.0, "sl": 1.5, "trail": 1.0, "hold": 20, "time_min": 10},
    {"id": "M4", "name": "큰 폭발만", "ret5": 3.0, "vol": 5, "tp": 8.0, "sl": 4.0, "trail": 3.0, "hold": 180, "time_min": 45},
    {"id": "P1", "name": "눌림 반등", "day": 8, "pull": (-4.0, -1.5), "ret5": 0.3, "tp": 3.0, "sl": 2.0, "trail": 1.5, "hold": 60, "time_min": 30},
    {"id": "P2", "name": "큰 상승 뒤 눌림", "day": 15, "pull": (-6.0, -2.0), "ret5": 0.5, "tp": 5.0, "sl": 3.0, "trail": 2.0, "hold": 120, "time_min": 45},
    {"id": "B1", "name": "대형 코인 추세", "majors": ["btc", "eth", "xrp", "sol"], "ret30": 1.0, "tp": 2.0, "sl": 1.5, "trail": 1.0, "hold": 120, "time_min": 60},
    {"id": "R0", "name": "🎲 무작위 대조군", "rand": 0.15, "tp": 3.0, "sl": 2.0, "trail": 1.5, "hold": 60, "time_min": 20},
    # ⚡ 잦은 매매 (수수료가 낮을 때): 호가 차이가 아주 좁은 코인만 · 작게 먹고 바로 나옴 · 이익 보고 판 코인은 바로 다시 살 수 있음
    {"id": "S1", "name": "잦은 매매 +0.4%", "ret5": 0.3, "vol": 1.5, "max_spread": 0.12, "tp": 0.4, "sl": 0.4, "trail": 9.0, "hold": 10, "time_min": 5},
    {"id": "S2", "name": "잦은 매매 +0.6%", "ret5": 0.3, "vol": 1.5, "max_spread": 0.12, "tp": 0.6, "sl": 0.5, "trail": 9.0, "hold": 15, "time_min": 8},
    {"id": "S3", "name": "잦은 매매 +0.8%", "ret5": 0.5, "vol": 2.0, "max_spread": 0.12, "tp": 0.8, "sl": 0.6, "trail": 9.0, "hold": 20, "time_min": 10},
    {"id": "S4", "name": "잦은 매매 +1.0%", "ret5": 0.5, "vol": 2.0, "max_spread": 0.12, "tp": 1.0, "sl": 0.8, "trail": 9.0, "hold": 30, "time_min": 15},
    # 📚 호가창: 매수 물량이 매도보다 두꺼울 때(불균형)만 · 익절은 위쪽 매도벽 바로 앞 (벽이 없으면 기본 익절)
    {"id": "O1", "name": "호가 불균형", "ob_imb": 0.65, "ret5": 0.1, "max_spread": 0.12, "tp": 0.8, "tp_wall": 1.2, "sl": 0.5, "trail": 9.0,
     "hold": 20, "time_min": 8},
    {"id": "O2", "name": "호가 불균형 강하게", "ob_imb": 0.75, "ret5": 0.2, "max_spread": 0.12, "tp": 1.2, "tp_wall": 2.0, "sl": 0.8, "trail": 9.0,
     "hold": 30, "time_min": 12},
    # 📉 짧은 눌림 매수 (잦은 매매·호가 쪽 성적이 쫓아 사기에선 비용을 못 넘어서): 5분 급락 + 매수 물량 받침 → 작은 반등
    {"id": "V1", "name": "눌림 반등 짧게", "dip": 0.8, "ob_min": 0.55, "max_spread": 0.15, "tp": 0.6, "sl": 0.8, "trail": 9.0, "hold": 20, "time_min": 10},
    {"id": "V2", "name": "급락 반등", "dip": 1.5, "ob_min": 0.55, "max_spread": 0.2, "tp": 1.0, "sl": 1.2, "trail": 9.0, "hold": 30, "time_min": 15},
    {"id": "V3", "name": "급락 반등 강하게", "dip": 2.5, "ob_min": 0.6, "max_spread": 0.25, "tp": 1.5, "sl": 1.8, "trail": 9.0, "hold": 45, "time_min": 20},
    # 📌 지정가(메이커): 매수1호가에 걸어 두고 누가 팔아 줄 때만 삼(30초 안 채워지면 취소) · 익절도 목표가에 걸어 둠 → 호가 차이·미끄러짐 안 냄
    #    (손절·시간 손절·최대 보유는 바로 팔기) · 채워지는 건 주로 값이 내려올 때라 불리하게 채워지는 것도 그대로 반영
    {"id": "K1", "name": "📌 호가 불균형 지정가", "maker": True, "ob_imb": 0.6, "ret5": 0.0, "max_spread": 0.15, "tp": 0.5, "sl": 0.5, "trail": 9.0,
     "hold": 20, "time_min": 8},
    {"id": "K2", "name": "📌 눌림 지정가", "maker": True, "dip": 0.8, "ob_min": 0.55, "max_spread": 0.15, "tp": 0.5, "sl": 0.8, "trail": 9.0,
     "hold": 20, "time_min": 10},
    {"id": "K3", "name": "📌 잦은 매매 지정가", "maker": True, "ret5": 0.3, "vol": 1.5, "max_spread": 0.12, "tp": 0.4, "sl": 0.4, "trail": 9.0,
     "hold": 10, "time_min": 5},
    {"id": "R1", "name": "🎲 잦은 매매 대조군", "rand": 0.2, "max_spread": 0.12, "tp": 0.6, "sl": 0.5, "trail": 9.0, "hold": 15, "time_min": 8},
]


def _file():
    return COMPANY_DIR / "_cache" / "coin_state.json"


def _now() -> str:
    return datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S")


def _get(path: str, timeout: int = 10) -> dict:
    req = urllib.request.Request(API + path, headers={"Accept": "application/json", "User-Agent": "auto-trader/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode("utf-8"))
    if d.get("result") != "success":
        raise RuntimeError(f"코인원 응답 오류 {d.get('error_code')}")
    return d


def tickers() -> dict:
    """{코인: {last, first, high, low, value(하루 거래대금 원), ask, bid}} · 1초 보관 (한 번에 원화 코인 전체)"""
    if time.time() - _cache["t"] < 0.9 and _cache["tickers"]:
        return _cache["tickers"]
    out = {}
    for x in _get("/ticker_new/KRW").get("tickers") or []:
        try:
            ask = float((x.get("best_asks") or [{}])[0].get("price") or 0)
            bid = float((x.get("best_bids") or [{}])[0].get("price") or 0)
            out[x["target_currency"]] = {"last": float(x["last"]), "first": float(x["first"] or 0), "high": float(x["high"] or 0),
                                         "low": float(x["low"] or 0), "value": float(x["quote_volume"] or 0), "ask": ask, "bid": bid}
        except (KeyError, ValueError, TypeError, IndexError):
            continue
    _cache.update(t=time.time(), tickers=out)
    return out


def candles(coin: str, n: int = 60) -> list[dict]:
    """1분봉 (오래된 것 → 최신)"""
    cs = _get(f"/chart/KRW/{coin.upper()}?interval=1m&size={n}").get("chart") or []
    return sorted(({"t": int(c["timestamp"]), "c": float(c["close"]), "h": float(c["high"]), "l": float(c["low"]),
                    "v": float(c.get("quote_volume") or 0)} for c in cs), key=lambda c: c["t"])


def orderbook(coin: str, size: int = 15) -> dict:
    d = _get(f"/orderbook/KRW/{coin.upper()}?size={size}")
    f = lambda xs: [(float(x["price"]), float(x["qty"])) for x in xs or []]   # noqa: E731
    return {"bids": f(d.get("bids")), "asks": f(d.get("asks"))}


def ob_features(ob: dict, last: float) -> dict:
    """📚 호가창 숫자: 위아래 5호가 물량 불균형(매수 비중 0~1) · 위쪽 매도벽까지 거리(%) · 아래쪽 매수벽까지 거리(%)
    (벽 = 그 쪽 15호가 금액 중앙값의 4배↑ 인 칸)"""
    bids, asks = ob.get("bids") or [], ob.get("asks") or []
    if not bids or not asks:
        return {}
    last = (bids[0][0] + asks[0][0]) / 2   # 기준은 호가창 가운데 값 (마지막 체결가가 늦을 수 있어서)
    bv5 = sum(p * q for p, q in bids[:5]); av5 = sum(p * q for p, q in asks[:5])
    out = {"ob_imb": round(bv5 / (bv5 + av5), 3) if bv5 + av5 else 0.5}
    for side, rows, key in (("ask", asks, "wall_up"), ("bid", bids, "wall_down")):
        vals = [p * q for p, q in rows]
        if len(vals) >= 5:
            med = st.median(vals)
            hit = next((p for p, q in rows if p * q >= med * 4), None)
            if hit:
                out[key] = round((hit / last - 1) * 100, 3)
    return out


def features(coin: str, tk: dict, bars: list[dict]) -> dict | None:
    if len(bars) < 40 or not tk.get("last"):
        return None
    last = bars[-1]["c"]
    v5 = sum(b["v"] for b in bars[-5:])
    base = sum(b["v"] for b in bars[-60:-5]) / max(1, len(bars[-60:-5])) * 5
    hi60 = max(b["h"] for b in bars[-60:])
    return {"coin": coin, "day": round((tk["last"] / tk["first"] - 1) * 100, 2) if tk["first"] else 0.0,
            "ret5": round((last / bars[-6]["c"] - 1) * 100, 2), "ret30": round((last / bars[-31]["c"] - 1) * 100, 2),
            "vol": round(v5 / base, 2) if base else 0.0, "from_high": round((last / hi60 - 1) * 100, 2),
            "spread": round((tk["ask"] / tk["bid"] - 1) * 100, 3) if tk.get("bid") else 9.9,
            "value_eok": round(tk["value"] / 1e8, 1), "hour": datetime.now(KST).hour}


def time_bar(tp: float) -> float:
    """시간 손절 기준: 최고 수익이 이만큼도 못 갔으면 (익절 목표의 절반 · 최대 0.5%) — 작은 익절 전략이 늘 시간 손절로 잘리던 문제"""
    return min(0.5, float(tp) / 2)


def slip() -> float:
    """🤖 가상 체결 불리함(%) — 실전 체결이 10건↑ 쌓이면 실제 값(중앙값)으로 맞춤 (0.02~0.1) · 없으면 0.05"""
    v = _cache.get("slip")
    return float(v) if isinstance(v, (int, float)) else SLIP


def _wants(s: dict, f: dict, rnd: random.Random) -> bool:
    if s.get("max_spread") is not None and float(f.get("spread", 9.9)) > s["max_spread"]:   # 호가 차이가 넓으면 작게 먹는 전략은 손해
        return False
    if s.get("rand") is not None:
        return rnd.random() < s["rand"]
    if s.get("dip") is not None:   # 📉 눌림 매수: 5분 사이 dip% 이상 빠졌는데 매수 물량이 받쳐 줌 (호가 불균형) · 하루 흐름은 크게 무너지지 않음
        return f["ret5"] <= -s["dip"] and float(f.get("ob_imb") or 0) >= s.get("ob_min", 0.55) and f["day"] >= s.get("day_min", -8)
    if s.get("ob_imb") is not None:
        return float(f.get("ob_imb") or 0) >= s["ob_imb"] and f["ret5"] >= s["ret5"]
    if s.get("majors"):
        return f["coin"] in s["majors"] and f["ret30"] >= s["ret30"]
    if s.get("pull"):
        lo, hi = s["pull"]
        return f["day"] >= s["day"] and lo <= f["from_high"] <= hi and f["ret5"] >= s["ret5"]
    return f["ret5"] >= s["ret5"] and f["vol"] >= s["vol"]


CONTROLS = ("R0", "R1")
EVOLVE_EVERY = 6 * 3600   # 🧬 6시간마다 전략 진화
EVO_MIN_N = 30            #    이만큼 거래한 전략끼리만 비교
EVO_MAX = 10              #    변형 전략 최대 수
MIN_ACTIVE = 6            #    살아 있는 전략(대조군 빼고) 최소 수
MUT_KEYS = ("tp", "sl", "trail", "hold", "time_min", "ret5", "vol", "ob_imb", "tp_wall", "max_spread", "ret30", "day", "dip", "ob_min")


def all_strats(d: dict | None = None) -> list[dict]:
    """기본 전략 + 🧬 진화로 생긴 변형 (기록 파일에 있음)"""
    d = d if d is not None else store.load(_file(), lambda: {})
    return STRATS + [x for x in (d.get("evolved") or []) if isinstance(x, dict) and x.get("id")]


def active(d: dict) -> list[dict]:
    """새로 살 수 있는 전략 (은퇴한 건 빼고 · 이미 산 건 규칙대로 마저 정리)"""
    ret = set(d.get("retired") or [])
    return [s for s in all_strats(d) if s["id"] not in ret]


def _ctrl(s: dict) -> str:
    return s.get("ctrl") or ("R1" if s["id"][0] in "SOVK" else "R0")


def evolve(d: dict, rnd: random.Random | None = None) -> list[str]:
    """🧬 자동 학습: 30건↑ 전략 중 대조군보다 못한 꼴찌는 은퇴 → 가장 잘하는 전략을 조금씩 바꾼 변형을 새로 넣음.
    (대조군은 안 건드림 · 살아 있는 전략 MIN_ACTIVE 개 유지 · 은퇴해도 기록은 남음)"""
    rnd = rnd or random.Random()
    rows = {r["id"]: r for r in _rows(d)}
    alive = [s for s in active(d) if s["id"] not in CONTROLS]
    ranked = [s for s in alive if rows.get(s["id"], {}).get("n", 0) >= EVO_MIN_N]
    out: list[str] = []
    if len(ranked) < 2:
        return out
    key = lambda s: rows[s["id"]]["avg"]   # noqa: E731
    best, worst = max(ranked, key=key), min(ranked, key=key)
    if rows[best["id"]]["avg"] <= 0 and (rows[best["id"]].get("edge") or 0) <= 0:
        return out   # 잘하는 게 하나도 없으면 변형도 안 만듦 (나쁜 걸 퍼뜨리지 않게)
    if best["id"] != worst["id"] and (rows[worst["id"]].get("edge") or 0) < 0 and len(alive) > MIN_ACTIVE:
        d.setdefault("retired", []).append(worst["id"])
        out.append(f"🧬 코인 전략 은퇴: {worst['name']} ({rows[worst['id']]['n']}건 평균 {rows[worst['id']]['avg']:+.2f}% · 대조군보다 못함)")
    evo = list(d.get("evolved") or [])
    k = int(d.get("evo_k", 0)) + 1
    child = {kk: vv for kk, vv in best.items() if kk not in ("id", "name", "parent", "born")}
    for kk in MUT_KEYS:
        if isinstance(child.get(kk), (int, float)) and not isinstance(child.get(kk), bool):
            child[kk] = round(child[kk] * rnd.uniform(0.75, 1.3), 3)
    if isinstance(child.get("pull"), (list, tuple)):
        child["pull"] = [round(x * rnd.uniform(0.8, 1.25), 2) for x in child["pull"]]
    for kk in ("hold", "time_min"):
        child[kk] = max(1, int(round(child[kk])))
    child["sl"] = max(0.2, child["sl"]); child["tp"] = max(0.2, child["tp"])
    child.update(id=f"E{k}", name=f"🧬 {best['name'].replace('🧬 ', '')} 변형{k}", parent=best["id"], ctrl=_ctrl(best), born=_now())
    evo.append(child)
    retired = set(d.get("retired") or [])
    while len([x for x in evo if x["id"] not in retired]) > EVO_MAX:   # 변형이 너무 많으면 가장 못한 변형 은퇴
        live_evo = [x for x in evo if x["id"] not in retired and x["id"] != child["id"]]
        w = min(live_evo, key=lambda x: rows.get(x["id"], {}).get("avg", 0) if rows.get(x["id"], {}).get("n", 0) >= 10 else 9)
        retired.add(w["id"])
    d["evolved"], d["retired"], d["evo_k"] = evo[-60:], sorted(retired), k
    out.append(f"🧬 코인 새 변형: {child['name']} (익절 {child['tp']:g}% · 손절 {child['sl']:g}% · 부모 {rows[best['id']]['n']}건 평균 {rows[best['id']]['avg']:+.2f}%)")
    return out


def load() -> dict:
    d = store.load(_file(), lambda: {})
    d.setdefault("strats", {})
    for s in all_strats(d):
        v = d["strats"].setdefault(s["id"], {})
        v.setdefault("pos", {}); v.setdefault("trades", []); v.setdefault("cash", BOOK); v.setdefault("cool", {}); v.setdefault("wait", {})
    d.setdefault("t", "")
    return d


def _fees(c: dict, coin: str | None = None, maker: bool = False) -> tuple[float, float]:
    """(판단용, 실제) 수수료 비율 — 🤖 알아서: 코인원 키가 있으면 내 실제 수수료(코인별 taker)를 받아 씀
    · 판단용 = max(실제, 기본 coin_fee_pct) → 이벤트 0% 가 끝나도 전략이 안 망가지게 보수적으로
    · 실제 = 지금 내 수수료 (이벤트였다면 성적 ret_ev 에 씀) · 키 없으면 설정값 그대로"""
    base = float(c.get("coin_fee_pct", 0.02))
    real = float(c.get("coin_fee_event_pct", 0.0))
    if c.get("coin_fee_auto", True):
        try:
            from . import coinone_ro
            f = coinone_ro._cache.get("fees") or {}
        except Exception:
            f = {}
        x = f.get(coin) if coin else None
        if x is None and f:
            x = {"taker": st.median(v["taker"] for v in f.values()), "maker": st.median(v.get("maker", v["taker"]) for v in f.values())}
        if x is not None:
            real = float(x.get("maker", x["taker"]) if maker else x["taker"])
            base = max(base, real)
    return base / 100, real / 100


def fee_info(c: dict) -> dict:
    """화면용: 지금 쓰는 수수료(%)와 어디서 왔는지"""
    j, r = _fees(c)
    try:
        from . import coinone_ro
        auto = bool(coinone_ro._cache.get("fees")) and c.get("coin_fee_auto", True)
    except Exception:
        auto = False
    return {"judge": round(j * 100, 4), "real": round(r * 100, 4), "auto": auto}


def exits(c: dict) -> list[str]:
    """보유 정리만 (1초마다) — 시세는 원화 전체 한 번(1초 보관)으로 · 바뀐 게 있을 때만 파일 저장"""
    out = []
    tk = tickers()
    now = time.time()
    with _lock:
        d = load()
        dirty = False
        for s in all_strats(d):
            v = d["strats"][s["id"]]
            for coin, w in list((v.get("wait") or {}).items()):   # 📌 걸어 둔 지정가 매수: 누가 그 값까지 팔아 줬으면 채움 · 30초 지나면 취소
                t = tk.get(coin) or {}
                if t.get("ask") and (t["ask"] <= w["px"] or float(t.get("last") or 9e18) < w["px"]):
                    fee_m, _ = _fees(c, coin, maker=True)
                    qty = w["cost"] * (1 - fee_m) / w["px"]
                    v["pos"][coin] = {"px": w["cost"] / qty, "qty": qty, "cost": w["cost"], "t": now, "at": _now(), "hi": w["cost"] / qty, "f": w.get("f", {}),
                                      "maker": True, "wait_s": round(now - w["t"])}
                    del v["wait"][coin]
                    dirty = True
                    out.append(f"🪙 {s['name']} {coin.upper()} 지정가 채워짐 ({round(now - w['t'])}초)")
                elif now - w["t"] > MAKER_WAIT:
                    v["cash"] += w["cost"]
                    v["n_expire"] = int(v.get("n_expire", 0)) + 1
                    del v["wait"][coin]
                    dirty = True
            for coin, p in list(v["pos"].items()):
                t = tk.get(coin)
                if not t or not t.get("bid"):
                    continue
                fee, ev_fee = _fees(c, coin)
                bid = t["bid"] * (1 - slip() / 100)
                tgt = p["px"] * (1 + float(p.get("tp") or s["tp"]) / 100)
                if p.get("maker") and (t["bid"] >= tgt or float(t.get("last") or 0) > tgt):   # 📌 익절 지정가가 채워짐 (미끄러짐 없음 · 메이커 수수료)
                    bid = tgt
                    fee, ev_fee = _fees(c, coin, maker=True)
                r = (bid / p["px"] - 1) * 100
                if bid > float(p.get("hi") or p["px"]):
                    p["hi"] = bid
                    _cache["hi_dirty"] = True
                peak = (p["hi"] / p["px"] - 1) * 100
                drop = (bid / p["hi"] - 1) * 100
                mins = (now - p["t"]) / 60
                why = ("익절" if r >= float(p.get("tp") or s["tp"]) - 1e-9 else "손절" if r <= -s["sl"] else
                       "수익 지키기" if peak >= s["trail"] and drop <= -s["trail"] else
                       "시간 손절" if mins >= s["time_min"] and peak < time_bar(p.get("tp") or s["tp"]) and r <= 0.05 else "최대 보유" if mins >= s["hold"] else "")
                if why:
                    gross = p["qty"] * bid * (1 - fee)
                    ret = (gross / p["cost"] - 1) * 100
                    v["cash"] += gross
                    ret_ev = ((p["qty"] * bid * (1 - ev_fee)) / (p["cost"] * (1 - fee) / (1 - ev_fee)) - 1) * 100   # 실제 수수료였다면
                    v["trades"].append({"coin": coin, "in": p["at"], "out": _now(), "ret": round(ret, 3), "ret_ev": round(ret_ev, 3), "why": why,
                                        "mins": round(mins), "secs": round(now - p["t"]), "f": p.get("f", {})})
                    v["trades"] = v["trades"][-500:]
                    if ret < 0:
                        v["cool"][coin] = now + LOSS_COOLDOWN
                    del v["pos"][coin]
                    dirty = True
                    out.append(f"🪙 {s['name']} {coin.upper()} {why} {ret:+.2f}%")
        if dirty or (_cache.get("hi_dirty") and now - _cache.get("save_t", 0) >= 30):   # 고점만 바뀐 건 30초에 한 번
            d["t"] = _now()
            store.save(_file(), d)
            _cache.update(hi_dirty=False, save_t=now)
    try:   # 💰 실전 보유 (있을 때만 · 봇이 산 수량만)
        from . import coinlive
        out += coinlive.tick(c, tk)
    except Exception as e:
        out.append(f"💰🪙 실전 확인 오류: {type(e).__name__}")
    return out


def scan(c: dict, rnd: random.Random | None = None) -> list[str]:
    """새 후보: 1분봉 + 호가창 받고 → 전략별 가상 매수 (SCAN_EVERY 초마다 · 따로 도는 스레드)"""
    rnd = rnd or random.Random()
    out = []
    tk = tickers()
    minv = float(c.get("coin_min_value", 3e8))
    pool = [(k, t) for k, t in tk.items() if k not in STABLE and t["value"] >= minv and t.get("bid") and t.get("ask")
            and (t["ask"] / t["bid"] - 1) * 100 <= 0.5]
    pool.sort(key=lambda kt: -((kt[1]["last"] / kt[1]["first"] - 1) if kt[1]["first"] else 0))
    majors = {"btc", "eth", "xrp", "sol"}
    by_value = sorted(pool, key=lambda kt: -kt[1]["value"])[:15]   # ⚡ 잦은 매매용: 거래 많은(호가 촘촘한) 코인
    picks = [k for k, _ in pool[:SCAN_TOP]] + [k for k, _ in pool if k in majors] + [k for k, _ in by_value]
    feats = {}
    for coin in dict.fromkeys(picks):
        try:
            f = features(coin, tk[coin], candles(coin, 60))
        except Exception:
            f = None
        if f:
            try:   # 📚 호가창 (실패해도 다른 전략은 그대로)
                f.update(ob_features(orderbook(coin), tk[coin]["last"]))
            except Exception:
                pass
            feats[coin] = f
        time.sleep(0.05)
    _cache["feats"] = feats
    tk = tickers()   # 후보 보는 사이 값이 바뀌었을 수 있음 → 산 값은 지금 호가로
    now = time.time()
    signals: list = []
    with _lock:
        d = load()
        for s in active(d):
            v = d["strats"][s["id"]]
            per = BOOK / MAX_POS
            for coin, f in sorted(feats.items(), key=lambda kv: -kv[1]["ret5"]):
                if len(v["pos"]) + len(v.get("wait") or {}) >= MAX_POS or coin in v["pos"] or coin in (v.get("wait") or {}) \
                        or float(v["cool"].get(coin, 0)) > now or v["cash"] < per * 0.5:
                    continue
                t = tk.get(coin) or {}
                if not (t.get("ask") and t.get("bid")):
                    continue
                fee, _ = _fees(c, coin, maker=bool(s.get("maker")))
                cost_rt = (fee * 2) * 100 + (0 if s.get("maker") else slip() * 2 + (t["ask"] / t["bid"] - 1) * 100)   # 🤖 한 번 사고팔 때 드는 비용(%) · 지정가는 수수료만
                if float(s["tp"]) < cost_rt * 1.5:   # 익절 목표가 비용을 못 넘으면 그 전략은 이 코인 안 삼
                    continue
                if not _wants(s, f, rnd):
                    continue
                if s.get("maker"):   # 📌 매수1호가에 걸어 둠 (채워지면 exits 가 보유로 옮김)
                    cost = min(per, v["cash"])
                    v["cash"] -= cost
                    w_ = {"px": t["bid"], "cost": cost, "t": now, "f": f}
                    v.setdefault("wait", {})[coin] = w_
                    signals.append((s, coin, {"tp": s["tp"], "limit": t["bid"]}))
                    out.append(f"🪙 {s['name']} {coin.upper()} 지정가 걸어 둠")
                    continue
                ask = t["ask"] * (1 + slip() / 100)
                cost = min(per, v["cash"])
                qty = cost * (1 - fee) / ask
                v["cash"] -= cost
                pos_ = {"px": cost / qty, "qty": qty, "cost": cost, "t": now, "at": _now(), "hi": cost / qty, "f": f}
                if s.get("tp_wall") and isinstance(f.get("wall_up"), (int, float)) and f["wall_up"] > 0.3:   # 매도벽 바로 앞에서 익절
                    pos_["tp"] = round(min(s["tp_wall"], f["wall_up"] - 0.05), 3)
                v["pos"][coin] = pos_
                signals.append((s, coin, pos_))
                out.append(f"🪙 {s['name']} {coin.upper()} 가상 매수 (5분 {f['ret5']:+.1f}% · 거래량 {f['vol']:.1f}배)")
        for v in d["strats"].values():   # 끝난 재진입 금지는 지움
            v["cool"] = {k: t for k, t in v["cool"].items() if t > now}
        d["t"] = _now()
        store.save(_file(), d)
    if signals and c.get("coin_live"):   # 💰 실전: 증명된 전략이 가상으로 샀을 때만 따라 삼 (🪙 화면에서 켰을 때만)
        try:
            from . import coinlive
            rows = overview()["rows"]
            for s, coin, pos_ in signals:
                m = coinlive.on_signal(c, s["id"], coin, pos_, s, tk, rows)
                if m:
                    out.append(m)
        except Exception as e:
            out.append(f"💰🪙 실전 매수 확인 오류: {type(e).__name__}")
    return out


def step(c: dict, log=print, rnd: random.Random | None = None) -> list[str]:
    """한 바퀴 (테스트·수동용): 보유 정리 + SCAN_EVERY 초 지났으면 새 후보"""
    out = exits(c)
    now = time.time()
    if now - _cache["scan_t"] >= SCAN_EVERY:
        _cache["scan_t"] = now
        out += scan(c, rnd)
    return out


def stats(trades: list[dict]) -> dict:
    r = [float(t["ret"]) for t in trades]
    if not r:
        return {"n": 0}
    re_ = [float(t.get("ret_ev", t["ret"])) for t in trades]
    h = len(r) // 2
    return {"n": len(r), "avg": round(st.fmean(r), 2), "win": round(sum(x > 0 for x in r) / len(r) * 100),
            "front": round(st.fmean(r[:h]), 2) if h else None, "back": round(st.fmean(r[h:]), 2),
            "sum": round(sum(r) / MAX_POS, 2), "avg_ev": round(st.fmean(re_), 2)}   # 한 거래에 장부의 1/3 씩 → 장부 전체 대비 누적 % (대략)


def _rows(d: dict) -> list[dict]:
    rows = []
    ret = set(d.get("retired") or [])
    for s in all_strats(d):
        v = d["strats"].get(s["id"]) or {"pos": {}, "trades": []}
        st_ = stats(v["trades"])
        st_["recent"] = stats(v["trades"][-30:]).get("avg")   # 최근 30건 (요즘 실력)
        rows.append({"id": s["id"], "name": s["name"], "held": len(v["pos"]), **st_, "retired": s["id"] in ret, "ctrl": _ctrl(s),
                     "rule": f"익절 {s['tp']:g}% · 손절 {s['sl']:g}% · 최대 {s['hold']}분"
                             + (f" · 📌 지정가 (대기 {len(v.get('wait') or {})} · 안 채워져 취소 {int(v.get('n_expire', 0))})" if s.get("maker") else "")})
    by_id = {r["id"]: r for r in rows}
    for r in rows:   # 잦은 매매(S)·호가(O)·눌림(V) 와 그 변형은 잦은 매매 대조군(R1) 과, 나머지는 R0 과 비교
        ctrl = by_id.get(r["ctrl"], {})
        r["edge"] = round(r["avg"] - ctrl["avg"], 2) if r.get("n", 0) >= 5 and ctrl.get("n", 0) >= 5 and r["id"] not in CONTROLS else None
    return rows


def overview() -> dict:
    d = load()
    rows = _rows(d)
    rows.sort(key=lambda r: (r["retired"], -(r.get("n", 0) >= 5), -(r.get("avg") or -99)))
    now = time.time()
    run = {"exit_ago": round(now - _cache["ok_매도 확인"]) if _cache.get("ok_매도 확인") else None,
           "scan_ago": round(now - _cache["ok_후보 찾기"]) if _cache.get("ok_후보 찾기") else None,
           "err": _cache.get("err_후보 찾기") or _cache.get("err_매도 확인") or "", "thread": bool(_thread and _thread.is_alive())}
    return {"rows": rows, "t": d.get("t", ""), "candidates": len(_cache.get("feats") or {}), "run": run,
            "evolved": len(d.get("evolved") or []), "retired": len(d.get("retired") or []), "evo_t": d.get("evo_at", "")}


def detail() -> dict:
    """🪙 코인 화면용: 전략 성적 + 지금 보유(전략·코인·지난 분·지금 수익률) + 최근 거래 (% 만)"""
    d = load()
    tk = _cache.get("tickers") or {}
    names = {s["id"]: s["name"] for s in all_strats(d)}
    now = time.time()
    pos, recent = [], []
    for sid, v in d["strats"].items():
        for coin_, p in v["pos"].items():
            bid = float((tk.get(coin_) or {}).get("bid") or 0)
            pos.append({"strat": names.get(sid, sid), "coin": coin_.upper(), "mins": round((now - p["t"]) / 60),
                        "ret": round((bid * (1 - slip() / 100) / p["px"] - 1) * 100, 2) if bid else None, "tp": p.get("tp")})
        for t in v["trades"][-40:]:
            recent.append({"strat": names.get(sid, sid), "coin": t["coin"].upper(), "ret": t["ret"], "ret_ev": t.get("ret_ev"),
                           "why": t.get("why"), "mins": t.get("mins"), "out": t.get("out", "")})
    recent.sort(key=lambda x: x["out"], reverse=True)
    return {**overview(), "positions": sorted(pos, key=lambda x: x["mins"]), "recent": recent[:30]}


def text() -> str:
    ov = overview()
    rows = [r for r in ov["rows"] if r.get("n")]
    if not rows:
        return "🪙 코인 가상 매매: 아직 끝난 거래 없음"
    run = ov.get("run") or {}
    tail = f" · 🧬 변형 {ov.get('evolved', 0)}개·은퇴 {ov.get('retired', 0)}개" + ("" if run.get("thread") else " · ⚠️ 코인 엔진 멈춤")
    return "🪙 코인 가상 매매(전략끼리 경쟁·6시간마다 자동 진화): " + " · ".join(
        f"{r['name']} {r['n']}건 {r['avg']:+.2f}%{' (은퇴)' if r.get('retired') else ''}" for r in rows[:6]) + tail


def start(log=print) -> None:
    """24시간 뒤에서 — ⚡ 보유 정리는 1초마다 (원화 전체 시세 1번) · 새 후보는 15초마다 따로 (1분봉·호가창)
    · 코인원 공개 API 한도 분당 1200 회 중 대략 350 회 이하 · 오류가 나도 주식 매매 엔진엔 영향 없음"""
    global _thread
    if _thread and _thread.is_alive():
        return

    def guard(name, fn, every_key, default, floor):
        from . import autotrade as at
        fails = 0
        while True:
            c = at.config()
            t0 = time.time()
            if c.get("coin_on", True):
                try:
                    for m in fn(c):
                        log(m)
                    fails = 0
                    _cache[f"ok_{name}"] = time.time()   # 🔎 화면 진단: 마지막으로 잘 돈 시각
                except Exception as e:
                    fails += 1
                    _cache[f"err_{name}"] = f"{datetime.now(KST).strftime('%m-%d %H:%M:%S')} {type(e).__name__}: {str(e)[:100]}"
                    if fails in (1, 10, 100, 1000):
                        log(f"🪙 코인 {name} 오류 ({fails}번째): {type(e).__name__}: {str(e)[:120]}")
            every = max(floor, float(c.get(every_key, default)))
            time.sleep(max(0.2, every - (time.time() - t0)))

    def scan_job(c):
        try:   # 🤖 내 실제 수수료 (키 있을 때만 · 6시간 보관)
            from . import coinone_ro
            coinone_ro.fees()
        except Exception:
            pass
        _cache["scan_t"] = time.time()
        try:   # 🤖 실전 체결로 가상 불리함 맞추기
            from . import coinlive
            v = coinlive.slip_est()
            if v is not None:
                _cache["slip"] = v
        except Exception:
            pass
        out = scan(c)
        with _lock:   # 🧬 6시간마다 전략 진화 (자동 학습)
            d = load()
            if time.time() - float(d.get("evo_ts", 0)) >= EVOLVE_EVERY:
                msgs = evolve(d)
                d["evo_ts"], d["evo_at"] = time.time(), _now()
                store.save(_file(), d)
                out += msgs
        return out

    _thread = threading.Thread(target=guard, args=("매도 확인", exits, "coin_exit_sec", 1, 1), daemon=True, name="coin")
    _thread.start()
    threading.Thread(target=guard, args=("후보 찾기", scan_job, "coin_scan_sec", SCAN_EVERY, 10), daemon=True, name="coin-scan").start()
