"""📚 자동매매 학습 — 장중 기록·장중 조심 규칙·장 마감 후 복기·하루마다 규칙 조정 제안.

장중 (실시간)
- 거래 일지: 산 종목마다 산 뒤 최대 상승(MFE)·최대 하락(MAE)을 계속 갱신, 매수 시점 조건(상승률·거래량 배수·프리장 여부·시간) 기록
- 놓친 종목: 골랐지만 못 산 종목이 그 뒤 얼마나 움직였는지 추적
- 조심 규칙 (자동, 더 조심하는 방향만): 연속 손절 N번 → 잠시 매수 쉬기 / 오늘 프리장 매수가 2번 다 손실 → 오늘 프리장 매수 중단

장 마감 후
- 복기: 승률·평균 수익/손실·조건별 성적·놓친 종목 → AI 가 쉬운 말로 요약
- 조정 제안: 최근 거래(최대 30건)를 근거로 숫자 규칙 변경을 제안 → 사장님이 [적용]해야 바뀜 · [되돌리기] 가능

기록: _cache/trade_journal.json (git 에 안 올라감). 자기 개선 기능은 이 파일을 못 고침.
"""

from __future__ import annotations

import json
import re
import statistics as st
import threading
import uuid
from datetime import datetime, timedelta, timezone

from . import store
from .agents import COMPANY_DIR

FILE = COMPANY_DIR / "_cache" / "trade_journal.json"
KST = timezone(timedelta(hours=9))
_lock = threading.RLock()
TUNABLE = {"partial_tp_pct": "나눠 팔기 수익률(%)", "stop_loss_pct": "손절(%)", "trail_pct": "고점 대비 하락 매도(%)",
           "pre_volume_ratio": "프리장 거래량 기준", "us_premarket": "프리장 매매", "surge_min_change_pct": "급등 최소 상승률(%)",
           "surge_max_change_pct": "급등 최대 상승률(%)", "surge_volume_ratio": "거래량 배수 기준"}
MIN_TRADES = 5          # 이보다 적으면 규칙 조정 제안 안 함 (우연일 수 있어서)


def _load() -> dict:
    d = store.load(FILE)   # 메모리 보관 · 깨지면 백업에서 복구
    for k, v in (("trades", []), ("watch", {}), ("reviews", []), ("proposals", []), ("guard", {})):
        d.setdefault(k, v)
    for t in d["trades"]:   # 예전에 '기타'로 분류된 청산 사유를 다시 분류
        if t.get("closed") and t.get("exit_kind") == "기타" and t.get("exits"):
            t["exit_kind"] = _kind(t["exits"][-1].get("reason", ""))
            t["exit_kind_old"] = "기타"   # 📏 다시 분류한 기록 표시 (분류 기준 바뀌기 전 통계와 섞어 비교하지 않게)
            d.setdefault("relabel_at", _now())
    return d


def _save(d: dict) -> None:
    d["trades"] = d["trades"][-500:]
    d["reviews"] = d["reviews"][-60:]
    d["proposals"] = d["proposals"][-100:]
    store.save(FILE, d)


def _now() -> str:
    return datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S")


def _tm(t: dict) -> str:
    """거래의 시장 (예전 기록은 종목코드로 추정)"""
    m = (t.get("features") or {}).get("mkt")
    return m if m in ("US", "KR") else ("KR" if str(t.get("sym", "")).isdigit() else "US")


def _ts(t: dict) -> str:
    """거래의 종류: surge(단타) / swing(스윙)"""
    return (t.get("features") or {}).get("style") or "surge"


HOT_TAG = "hot30"         # 🚀 30% 초과 급등주 전략 태그
HOT_MIN_CHANGE = 30.0
HOT_GOAL_N, HOT_GOAL_PCT = 20, 50.0   # 확대 조건: 끝난 거래 20건 이상 + 누적 +50% 초과 (보고만, 자동 확대 안 함)


def _strategy(t_or_f: dict) -> str:
    """전략 태그: 30% 초과 급등주(그림자 급등 조합에서 넘어온 거래 포함) → hot30, 나머지는 ''"""
    f = (t_or_f.get("features", t_or_f) if "features" in t_or_f else t_or_f) or {}
    if t_or_f.get("strategy") == HOT_TAG or f.get("strategy") == HOT_TAG or f.get("hot_key"):
        return HOT_TAG
    if (f.get("style") or "surge") == "surge" and float(f.get("change") or 0) > HOT_MIN_CHANGE:
        return HOT_TAG
    return ""


REB_TAG, PLAIN_TAG = "rebound", "plain"   # 🔄 2호 진입 방식 태그: 반등 확인 진입 / 기존 진입
REB_GOAL_N = 20                            # 반등 진입이 이만큼 끝나면 비교 보고 (이후 20건마다)
TAG_NAMES = {REB_TAG: "반등 확인 진입", PLAIN_TAG: "기존 진입"}


def entry_tag(t: dict) -> str:
    """2호(단타) 거래의 진입 방식: 반등 근거(rb_) 기록이 있으면 반등 확인 진입, 없으면 기존 진입. 스윙은 ''"""
    if t.get("entry_tag") in (REB_TAG, PLAIN_TAG):
        return t["entry_tag"]
    f = t.get("features") or {}
    if (f.get("style") or "surge") != "surge":
        return ""
    return REB_TAG if any(str(k).startswith("rb_") for k in f) else PLAIN_TAG


def side_cost(cfg: dict, market: str, side: str) -> float:
    """한쪽 거래 비용(%): 미장 수수료 / 국장 수수료 (+ 매도 때 증권거래세)"""
    if market == "KR":
        return float(cfg.get("fee_kr_pct", 0.015)) + (float(cfg.get("tax_kr_pct", 0.18)) if side == "SELL" else 0.0)
    return float(cfg.get("fee_us_pct", 0.1))


def fill_px(cfg: dict, quote: float, side: str, limit: float | None = None) -> float:
    """가상 체결가 (가상 매매·그림자·백테스트 공통): 현재가에서 불리하게 미끄러진 값, 지정가보다 나쁘게는 안 됨
    — 실제 지정가 주문은 지정가 이하(매수)/이상(매도)에서만 체결되니까"""
    sl = float(cfg.get("sim_slip_pct", 0.1)) / 100
    px = quote * (1 + sl) if side == "BUY" else quote * (1 - sl)
    if limit:
        px = min(px, limit) if side == "BUY" else max(px, limit)
    return px


def rt_cost(cfg: dict, market: str) -> float:
    """사고팔기 한 번의 총비용(%)"""
    return side_cost(cfg, market, "BUY") + side_cost(cfg, market, "SELL")


def _pnl(t: dict) -> float:
    q = sum(x["qty"] for x in t["exits"])
    return sum(x["qty"] * (x["px"] / t["entry_px"] - 1) for x in t["exits"]) / q * 100 if q and t["entry_px"] else 0.0


# ── 장중 기록 ──
def open_trade(sym: str, qty: float, px: float, features: dict | None, mode: str, day: str) -> None:
    with _lock:
        d = _load()
        t = next((x for x in d["trades"] if x["sym"] == sym and not x["closed"] and x["mode"] == mode), None)
        if t:   # 같은 종목 추가 매수 → 평단 합치기
            tot = t["qty_in"] + qty
            t["entry_px"] = (t["entry_px"] * t["qty_in"] + px * qty) / tot
            t["qty_in"] = tot
        else:
            d["trades"].append({"id": uuid.uuid4().hex[:10], "day": day, "sym": sym, "mode": mode, "entry_time": _now(),
                                "entry_px": px, "qty_in": qty, "features": features or {}, "mfe": 0.0, "mae": 0.0,
                                "exits": [], "closed": False, "strategy": _strategy(features or {}),
                                "entry_tag": entry_tag({"features": features or {}})})
        d["watch"].get(day, {}).get(sym, {}).update(bought=True)
        _save(d)


SWING_FEATS = ("r20", "r60", "rsi", "value20", "volat", "chg1d", "vratio")   # 스윙 진입 조건 (단타 키 change·ratio 와 따로)


def swing_missing(mode: str, market: str) -> list[dict]:
    """진입 조건이 비어 있는 보유 중 스윙 거래 [{id, sym, entry_time, entry_px}]"""
    with _lock:
        return [{k: t[k] for k in ("id", "sym", "entry_time", "entry_px")} for t in _load()["trades"]
                if not t["closed"] and t["mode"] == mode and _tm(t) == market and _ts(t) == "swing"
                and any((t.get("features") or {}).get(k) is None for k in SWING_FEATS)]


def fill_features(tid: str, feats: dict, note: str = "") -> bool:
    """비어 있는(None) 진입 조건만 채움 (이미 있는 값은 안 바꿈)"""
    with _lock:
        d = _load()
        t = next((x for x in d["trades"] if x["id"] == tid), None)
        if not t:
            return False
        f = t.setdefault("features", {})
        new = {k: v for k, v in feats.items() if v is not None and f.get(k) is None}
        if not new:
            return False
        f.update(new)
        if note:
            f["feat_note"] = note
        _save(d)
        return True


def mark(prices: dict[str, float], mode: str) -> None:
    """보유 중인 거래의 최대 상승·하락 갱신 (10초마다)"""
    with _lock:
        d = _load()
        changed = False
        for t in d["trades"]:
            if t["closed"] or t["mode"] != mode or t["sym"] not in prices or not t["entry_px"]:
                continue
            r = (prices[t["sym"]] / t["entry_px"] - 1) * 100
            if r > t["mfe"]:
                t["mfe"] = round(r, 2); changed = True
            if r < t["mae"]:
                t["mae"] = round(r, 2); changed = True
        if changed:
            _save(d)


def on_sell(sym: str, qty: float, px: float, reason: str, mode: str, closed_all: bool, cfg: dict) -> None:
    with _lock:
        d = _load()
        t = next((x for x in d["trades"] if x["sym"] == sym and not x["closed"] and x["mode"] == mode), None)
        if not t:
            return
        t["exits"].append({"t": _now(), "qty": qty, "px": px, "reason": reason})
        r = (px / t["entry_px"] - 1) * 100 if t["entry_px"] else 0
        t["mfe"], t["mae"] = max(t["mfe"], round(r, 2)), min(t["mae"], round(r, 2))
        t["exits"][-1]["mfe"] = t["mfe"]   # 청산 시점까지 보유 중 최고 수익률 (익절 기준 점검용)
        if closed_all:
            t["closed"] = True
            t["gross_pct"] = round(_pnl(t), 2)
            t["cost_pct"] = round(rt_cost(cfg, _tm(t)), 3)
            t["pnl_pct"] = round(t["gross_pct"] - t["cost_pct"], 2)   # 수수료·세금 뺀 실제 수익률
            t["exit_kind"] = _kind(t["exits"][-1]["reason"])
            if cfg.get("_fx_now"):
                t["fx_close"] = float(cfg["_fx_now"])   # 미장 환율 효과 계산용
            # 원금·실현 손익 (거래 통화 기준, 수수료·세금 포함) — 전략별 누적 수익률용
            bc, sc = side_cost(cfg, _tm(t), "BUY") / 100, side_cost(cfg, _tm(t), "SELL") / 100
            t["invested"] = round(t["entry_px"] * t["qty_in"] * (1 + bc), 4)
            t["realized"] = round(sum(x["qty"] * x["px"] for x in t["exits"]) * (1 - sc) - t["invested"], 4)
            t.setdefault("strategy", _strategy(t))
            try:
                t["hold_min"] = round((datetime.strptime(t["exits"][-1]["t"], "%Y-%m-%d %H:%M:%S") -
                                       datetime.strptime(t["entry_time"], "%Y-%m-%d %H:%M:%S")).total_seconds() / 60)
            except ValueError:
                t["hold_min"] = None
            _update_guard(d, t, cfg)
        _save(d)


def note_stop(sym: str, mode: str, info: dict) -> None:
    """🧯 손절 체결 분석(지연·미끄러짐·원인)을 그 종목 최근 거래에 붙임 (기록만)"""
    with _lock:
        d = _load()
        t = next((x for x in reversed(d["trades"]) if x["sym"] == sym and x["mode"] == mode and x.get("exits")), None)
        if not t:
            return
        t["stop_info"] = dict(info)
        try:   # 🔻 목표 손절가 vs 실제 체결가 차이 (슬리피지) — 거래·마지막 청산에 바로 남김
            line, fpx = float(info.get("line") or 0), float(info.get("fill_px") or 0)
            if line > 0 and fpx > 0:
                sl = {"stop_target_px": round(line, 4), "stop_fill_px": round(fpx, 4),
                      "stop_slip_px": round(fpx - line, 4), "stop_slip_pct": round((fpx / line - 1) * 100, 2)}
                t.update(sl)
                t["exits"][-1].update(sl)
        except (TypeError, ValueError):
            pass
        _save(d)


EXIT_KINDS = (("외부 정리", "외부 정리"), ("시간 손절", "시간 손절"), ("급락", "급락 대응"), ("나눠", "나눠 익절"), ("안전장치", "수익 지키기"), ("AI 판단", "AI 판단"), ("🤖 AI", "AI 판단"), ("손절", "손절"), ("본전", "본전 정리"),
              ("고점 대비", "수익 지키기"), ("익절", "익절"), ("마감", "마감 정리"), ("장 끝", "마감 정리"),
              ("일 보유", "시간 초과"), ("보유 일수", "시간 초과"), ("시간 초과", "시간 초과"),
              ("20일선", "추세 이탈"), ("추세 이탈", "추세 이탈"), ("공시", "공시 악재"))


def _kind(reason: str) -> str:
    """청산 사유 분류 — '기타' 대신 규칙 이름이라도 남김 (복기용)"""
    r = reason or ""
    for key, name in EXIT_KINDS:   # 순서 중요: 안전장치·AI 를 익절·손절보다 먼저
        if key in r:
            return name
    head = re.sub(r"^\[[^\]]*\]\s*", "", r.splitlines()[0] if r.strip() else "").split(":")[0].split("(")[0].strip()[:20]
    return head or "사유 기록 없음"


def _update_guard(d: dict, t: dict, cfg: dict) -> None:
    """장중 조심 규칙 (자동): 연속 손실 → 잠시 쉬기 / 오늘 프리장 매수 2번 다 손실 → 오늘 프리장 매수 중단"""
    gk = f"{_tm(t)}:{t['day']}"
    if not isinstance(d["guard"].get(gk), dict) or "day" in d["guard"]:
        d["guard"] = {k: v for k, v in d["guard"].items() if isinstance(v, dict) and ":" in k}   # 예전 형식 정리
    for k in sorted(d["guard"])[:-6]:
        d["guard"].pop(k)
    g = d["guard"].setdefault(gk, {"day": gk})
    if t["pnl_pct"] < 0:
        g["streak"] = g.get("streak", 0) + 1
    else:
        g["streak"] = 0
    if g["streak"] >= int(cfg.get("loss_streak_pause", 3)):
        until = datetime.now(KST) + timedelta(minutes=int(cfg.get("pause_min", 30)))
        g["pause_until"] = until.strftime("%Y-%m-%d %H:%M:%S")
        g["pause_why"] = f"{g['streak']}번 연속 손실 → {cfg.get('pause_min', 30)}분 매수 쉬기"
        g["streak"] = 0
    if t.get("features", {}).get("pre"):
        pre = [x for x in d["trades"] if x["day"] == t["day"] and _tm(x) == _tm(t) and x["closed"] and x.get("features", {}).get("pre")]
        if len(pre) >= 2 and all(x["pnl_pct"] < 0 for x in pre):
            g["no_premarket"] = f"오늘 프리장 매수 {len(pre)}번 모두 손실 → 오늘은 프리장 매수 중단"


def guard(day: str, premarket_now: bool) -> str:
    """지금 매수를 쉬어야 하면 이유, 아니면 ''"""
    with _lock:
        g = _load()["guard"].get(day) or {}
    if not isinstance(g, dict) or not g:
        return ""
    if g.get("pause_until") and _now() < g["pause_until"]:
        return g.get("pause_why", "잠시 쉬기") + f" (~{g['pause_until'][11:16]})"
    if premarket_now and g.get("no_premarket"):
        return g["no_premarket"]
    return ""


def watch(day: str, picks: list[dict], prices: dict[str, float]) -> None:
    """고른 종목(산 것·못 산 것 모두)의 이후 움직임 기록"""
    with _lock:
        d = _load()
        w = d["watch"].setdefault(day, {})
        for p in picks:
            w.setdefault(p["symbol"], {"pick_px": p["price"], "t": _now(), "max": p["price"], "min": p["price"], "bought": False,
                                      "change": p.get("change"), "pre": p.get("pre"), "ratio": p.get("ratio")})
        for sym, x in w.items():
            if sym in prices:
                x["max"], x["min"] = max(x["max"], prices[sym]), min(x["min"], prices[sym])
        for k in sorted(d["watch"])[:-60]:   # 최근 30일(두 시장)만 보관 — 주말 긴 백테스트·놓친 종목 연구용
            d["watch"].pop(k)
        _save(d)


def flag_watch(day: str, sym: str, **kw) -> None:
    """고른 종목에 표시 (예: AI 차트 판단 찬성/반대) — 복기에서 'AI 가 반대한 종목은 그 뒤 어땠나' 비교용"""
    with _lock:
        d = _load()
        x = d["watch"].get(day, {}).get(sym)
        if x is not None:
            x.update(kw); _save(d)


def watch_symbols(day: str) -> list[str]:
    with _lock:
        return list(_load()["watch"].get(day, {}))[:30]


# ── 통계 ──
def _stats(ts: list[dict]) -> dict:
    if not ts:
        return {"n": 0}
    pn = [t["pnl_pct"] for t in ts]
    wins = [p for p in pn if p > 0]
    loss = [p for p in pn if p <= 0]
    return {"n": len(ts), "win_rate": round(len(wins) / len(ts) * 100), "avg": round(st.fmean(pn), 2),
            "avg_win": round(st.fmean(wins), 2) if wins else 0, "avg_loss": round(st.fmean(loss), 2) if loss else 0,
            "sum": round(sum(pn), 2), "mfe_med": round(st.median([t["mfe"] for t in ts]), 2),
            "mae_med": round(st.median([t["mae"] for t in ts]), 2)}


# ── 확률 추정 (비슷한 조건의 지난 거래로 승률·기대 수익) ──
SHADOW_W = 0.5           # '현재' 그림자 조합 거래의 가중치 (실전 거래는 1)
AGE_HALF_DAYS, AGE_MIN_W = 21, 0.2   # 우리 거래 무게: 21일마다 절반 · 최소 0.2
CHANGE_EDGES = [0, 8, 12, 20, 1e9]
RATIO_EDGES = [0, 3, 5, 10, 1e9]
PRE_RATIO_EDGES = [0, 0.3, 0.6, 1.5, 1e9]


def _bin(v, edges) -> int:
    if v is None:
        return -1
    for i, (lo, hi) in enumerate(zip(edges[:-1], edges[1:])):
        if lo <= v < hi:
            return i
    return -1


R20_EDGES = [-1e9, 5, 10, 20, 1e9]
RSI_EDGES = [0, 55, 62, 100]


def _key(f: dict) -> tuple:
    """비슷한 조건 묶음: 시장 · 종류(단타/스윙) · (단타) 프리장·상승률·거래량 구간 / (스윙) 20일 수익률·RSI 구간"""
    mkt, style = f.get("mkt") or "US", f.get("style") or "surge"
    if style == "swing":
        return (mkt, style, _bin(f.get("r20"), R20_EDGES), _bin(f.get("rsi"), RSI_EDGES))
    pre = bool(f.get("pre"))
    return (mkt, style, pre, _bin(f.get("change"), CHANGE_EDGES), _bin(f.get("ratio"), PRE_RATIO_EDGES if pre else RATIO_EDGES))


def _tkey(t: dict) -> tuple:
    f = dict(t.get("features") or {})
    f.setdefault("mkt", _tm(t)); f.setdefault("style", _ts(t))
    return _key(f)


def estimate(features: dict, cfg: dict) -> dict:
    """살 후보의 승률·기대 수익 추정. 기록이 적으면 전체 승률(없으면 40%) 쪽으로 보수적으로 당김.
    반환: {p, n, ev, avg_win, avg_loss, basis}"""
    f0 = dict(features); f0.setdefault("mkt", "US"); f0.setdefault("style", "surge")
    with _lock:   # 같은 시장·같은 종류(단타/스윙) 거래만 기준으로
        ts = [t for t in _load()["trades"] if t["closed"] and _tm(t) == f0["mkt"] and _ts(t) == f0["style"]
              and t.get("exit_kind") != "외부 정리"][-200:]   # 직접 판 것(값 추정)은 학습에서 뺌
    # ⏳ 오래된 우리 거래는 덜 침 (규칙이 바뀌어 왔으니 최근이 더 지금 모습) — 21일마다 절반, 최소 0.2
    def _age_w(t):
        try:
            age = (datetime.now(KST) - datetime.strptime(str(t.get("day", ""))[:10], "%Y-%m-%d").replace(tzinfo=KST)).days
        except ValueError:
            return 1.0
        return max(AGE_MIN_W, 0.5 ** (max(0, age) / AGE_HALF_DAYS))
    rows = [(t, _age_w(t)) for t in ts]
    hist_ids: set = set()
    if f0["style"] == "surge":   # 📚 과거 시장 표본 (거래 많은 종목의 과거 급등일 · 지금 매도 규칙으로 시뮬레이션) · 가중치 0.3
        try:
            from . import histsample as hs
            seen_ = {(t.get("sym"), t.get("day")) for t in ts}
            hrows = [t for t in hs.load(f0["mkt"]) if (t.get("sym"), t.get("day")) not in seen_]
            hist_ids = {id(t) for t in hrows}
            rows += [(t, hs.HIST_W) for t in hrows]
        except Exception:
            pass
    try:   # 🧪 실전 규칙과 같은 '현재' 그림자 조합 거래만 가중치 0.5 (실전 일지에 같은 날 같은 종목이 있으면 중복이라 뺌)
        from . import shadow
        seen = {(t.get("sym"), t.get("day")) for t in ts}
        rows += [(t, SHADOW_W) for t in shadow.base_samples(f0["mkt"])
                 if _ts(t) == f0["style"] and (t["sym"], t.get("day")) not in seen]
    except Exception:
        pass
    W = lambda rs: sum(w for _, w in rs)   # noqa: E731  가중 건수
    def wmean(vals):   # 가중 평균 [(값, 가중치)]
        tw = sum(w for _, w in vals)
        return sum(x * w for x, w in vals) / tw if tw else 0.0
    wins_all = [(t["pnl_pct"], w) for t, w in rows if t["pnl_pct"] > 0]
    loss_all = [(t["pnl_pct"], w) for t, w in rows if t["pnl_pct"] <= 0]
    base_p = W(wins_all) / W(rows) if W(rows) >= 10 else 0.4
    swing = f0["style"] == "swing"
    avg_win = wmean(wins_all) if W(wins_all) >= 3 else (float(cfg.get("swing_trail_pct", 8)) if swing else float(cfg.get("partial_tp_pct") or 5) * 0.8)
    avg_loss = wmean(loss_all) if W(loss_all) >= 3 else -float(cfg.get("swing_stop_pct", 6) if swing else cfg.get("stop_loss_pct", 3))
    k = _key(f0)
    exact = [(t, w) for t, w in rows if _tkey(t) == k]
    if swing:   # 스윙: 같은 시장·종류·20일 수익률 구간 (RSI 는 무시) — 예전엔 exact 와 같아서 넓혀지지 않았음
        part = [(t, w) for t, w in rows if _tkey(t)[:3] == k[:3]]
    else:
        part = [(t, w) for t, w in rows if _tkey(t)[:3] == k[:3] and _tkey(t)[-1] == k[-1]]   # 같은 시장·종류·(프리장/구간 하나) 묶음
    sample = exact if W(exact) >= 5 else (part if W(part) >= 5 else exact)
    n = round(W(sample), 1)
    n = int(n) if float(n).is_integer() else n
    from . import histsample as _hs
    own_ids = {id(t) for t in ts}
    n_hist = sum(1 for t, _ in sample if id(t) in hist_ids)
    n_sh = sum(1 for t, _ in sample if id(t) not in hist_ids and id(t) not in own_ids)
    w = W([(t, w_) for t, w_ in sample if t["pnl_pct"] > 0])
    prior = 4.0
    p = (w + base_p * prior) / (n + prior)
    if n >= 3:
        sw = [(t["pnl_pct"], w_) for t, w_ in sample if t["pnl_pct"] > 0]
        sl = [(t["pnl_pct"], w_) for t, w_ in sample if t["pnl_pct"] <= 0]
        avg_win = wmean(sw) if sw else avg_win
        avg_loss = wmean(sl) if sl else avg_loss
    ev = p * avg_win + (1 - p) * avg_loss
    ev_raw, ev_note = ev, ""
    try:   # 📏 '기대 +x% 라던 거래가 실제로 몇 %였나' 로 보정 (edge.ev_review · 보정 전 값은 ev_raw 로 따로 기록)
        from . import edge
        ev, ev_note = edge.ev_adjust(f0["mkt"], f0["style"], ev)
    except Exception:
        pass
    basis = (("같은 조건" if sample is exact else "비슷한 조건") + f" {n}건(가중)" + (f" · 그림자 {n_sh}건×{SHADOW_W:g}" if n_sh else "")
             + (f" · 과거 시장 {n_hist}건×{_hs.HIST_W:g}" if n_hist else "")) \
        if n else f"기록 없음 → 기본 {base_p * 100:.0f}%"
    lvl = "exact" if sample is exact and W(exact) >= 5 else "part" if sample is part else "exact_few"
    n_real = sum(1 for t, _ in sample if id(t) in own_ids)   # 🔒 우리 실제 거래 건수 (실전 증명·확신 집중엔 이것만)
    if ev_note:
        basis += f" · {ev_note}"
    return {"p": round(p, 3), "n": n, "n_real": n_real, "ev": round(ev, 2), "ev_raw": round(ev_raw, 2), "avg_win": round(avg_win, 2), "avg_loss": round(avg_loss, 2), "basis": basis,
            "group": group_desc(k, lvl, f0)}


def group_desc(k: tuple, lvl: str, f: dict) -> str:
    """묶음 기준을 사람이 읽게 (같은 기대값이 여러 종목에 찍힐 때 이유 설명용)"""
    def rng(i, edges, unit):
        if i < 0:
            return "값 없음"
        lo, hi = edges[i], edges[i + 1]
        return f"{lo:g}{unit} 이상" if hi >= 1e9 else f"{lo:g}~{hi:g}{unit}" if lo > -1e9 else f"{hi:g}{unit} 미만"
    if k[1] == "swing":
        parts = [k[0], "스윙", "20일 " + rng(k[2], R20_EDGES, "%")] + (["RSI " + rng(k[3], RSI_EDGES, "")] if lvl != "part" else ["RSI 무시"])
    else:
        rk = PRE_RATIO_EDGES if k[2] else RATIO_EDGES
        parts = [k[0], "단타", "프리장" if k[2] else "정규장"] + (["상승률 " + rng(k[3], CHANGE_EDGES, "%")] if lvl != "part" else ["상승률 무시"]) \
            + ["거래량 " + rng(k[4], rk, "배")]
    lv = {"exact": "같은 조건", "part": "넓힌 조건(같은 조건 5건 미만)", "exact_few": "같은 조건(5건 미만)"}[lvl]
    miss = [x for x in (("r20", "rsi") if k[1] == "swing" else ("change", "ratio")) if f.get(x) is None]
    return f"{lv}: " + " · ".join(parts) + (f" (특징값 없음: {', '.join(miss)})" if miss else "")


def size_ratio(est: dict, cfg: dict) -> tuple[float, str]:
    """승률 → 살 금액 비율 (min_size_ratio ~ 1.0). 기록이 충분한데 기대 수익이 마이너스면 0 (건너뛰기)"""
    lo = float(cfg.get("min_size_ratio", 0.25))
    if (est["n"] >= 5 and est["ev"] < 0) or (est["n"] >= 3 and est["ev"] < -1):
        return 0.0, f"비슷한 거래 {est['n']}건 기대 수익 {est['ev']:+.2f}% → 건너뜀"
    if cfg.get("min_win_prob") and est["p"] < cfg["min_win_prob"] / 100:
        return 0.0, f"추정 승률 {est['p'] * 100:.0f}% < 기준 {cfg['min_win_prob']}% → 건너뜀"
    p = est["p"]
    cal_note = ""
    try:   # 🎲 '승률 p' 라던 거래들이 실제로 얼마나 이겼는지로 보정 (edge.calib_review)
        from . import edge
        p2 = edge.calib_p(cfg.get("market"), p)
        if abs(p2 - p) >= 0.01:
            cal_note = f" → 실제 기록으로 보정 {p2 * 100:.0f}%"
            p = p2
    except Exception:
        pass
    r = lo + (1 - lo) * min(1.0, max(0.0, (p - 0.35) / 0.30))
    return round(r, 2), f"추정 승률 {est['p'] * 100:.0f}%{cal_note} ({est['basis']}) · 기대 {est['ev']:+.2f}% → 금액 {r * 100:.0f}%"


def _bucket(ts: list[dict], key, edges: list[float], unit: str) -> dict:
    out = {}
    for lo, hi in zip(edges[:-1], edges[1:]):
        g = [t for t in ts if t.get("features", {}).get(key) is not None and lo <= t["features"][key] < hi]
        if g:
            out[f"{lo:g}~{hi:g}{unit}" if hi < 1e9 else f"{lo:g}{unit}+"] = _stats(g)
    return out


def today_stats(day: str, mode: str, market: str | None = None) -> dict:
    with _lock:
        d = _load()
    ts = [t for t in d["trades"] if t["day"] == day and t["closed"] and t["mode"] == mode and (not market or _tm(t) == market)]
    open_ = [t for t in d["trades"] if not t["closed"] and t["mode"] == mode and (not market or _tm(t) == market)]
    s = _stats(ts)
    s["open"] = [{"sym": t["sym"], "mfe": t["mfe"], "mae": t["mae"]} for t in open_]
    g = d["guard"].get(f"{market}:{day}") if market else None
    s["guard"] = g if isinstance(g, dict) else {}
    return s


# ── 복기·제안 ──
def _propose(d: dict, cfg: dict, param: str, to, why: str, evidence: str) -> dict | None:
    cur = cfg.get(param)
    if cur == to or param not in TUNABLE:
        return None
    for p in d["proposals"]:   # 같은 규칙의 예전 대기 제안은 새 제안으로 교체
        if p["param"] == param and p["status"] == "pending":
            p["status"] = "replaced"
    p = {"id": uuid.uuid4().hex[:8], "param": param, "label": TUNABLE[param], "from": cur, "to": to, "why": why,
         "evidence": evidence, "created": _now(), "status": "pending"}
    d["proposals"].append(p)
    return p


def _r(x: float, step: float = 0.5) -> float:
    return round(round(x / step) * step, 2)


def _eod_mfe(ts: list[dict], cfg: dict) -> dict:
    """마감 정리 거래의 보유 중 최고 수익률(mfe) — 익절 기준이 너무 높은지 보는 용도 (기록만)"""
    eod = [t for t in ts if t.get("exit_kind") == "마감 정리"]
    if not eod:
        return {"n": 0}
    tp = float(cfg.get("take_profit_pct") or 0)
    mf = [float(t.get("mfe") or 0) for t in eod]
    return {"n": len(eod), "tp": tp, "mfe_med": round(st.median(mf), 2), "mfe_avg": round(st.fmean(mf), 2),
            "pnl_avg": round(st.fmean(t["pnl_pct"] for t in eod), 2),
            "reach_tp": sum(1 for m in mf if tp and m >= tp), "reach_half": sum(1 for m in mf if tp and m >= tp / 2),
            "items": [{"sym": t["sym"], "day": t["day"], "pnl": t["pnl_pct"], "mfe": t["mfe"]} for t in eod[-10:]]}


def daily_review(day: str, cfg: dict, mode: str, use_ai: bool = True) -> dict:
    """장 마감 후 복기 + 규칙 조정 제안. 같은 날 다시 부르면 덮어씀."""
    with _lock:
        d = _load()
    mk = cfg.get("market", "US")
    today = [t for t in d["trades"] if t["day"] == day and t["closed"] and t["mode"] == mode and _tm(t) == mk]
    closed_all = [t for t in d["trades"] if t["closed"] and t["mode"] == mode and _tm(t) == mk]
    recent = closed_all[-30:]   # 규칙 조정 제안용 (그대로)
    from . import statwin as sw
    rv_new, rv_old = sw.split(closed_all)   # 📏 표시용: 기준 이후만 · 이전은 학습용 표본
    rv = rv_new[-30:]
    w = d["watch"].get(f"{mk}:{day}") or d["watch"].get(day, {})
    missed = [(s, (x["max"] / x["pick_px"] - 1) * 100) for s, x in w.items() if not x.get("bought") and x.get("pick_px")]
    rep = {"day": day, "mode": mode, "market": mk, "created": _now(),
           "by_style": {k: v for k, v in (("단타", _stats([t for t in rv if _ts(t) == "surge"])), ("스윙", _stats([t for t in rv if _ts(t) == "swing"]))) if v["n"]}, "today": _stats(today),
           "recent": _stats(recent),   # 자동 조절(한도)용 — 그대로
           "recent_since": _stats(rv), "since": sw.view(closed_all), "learn": _stats(rv_old[-200:]),   # 📏 표시용
           "by_exit": {k: _stats([t for t in today if t.get("exit_kind") == k]) for k in {t.get("exit_kind") for t in today}},
           "by_change": _bucket(rv, "change", [0, 8, 12, 20, 1e9], "%"),
           "by_ratio": _bucket(rv, "ratio", [0, 3, 5, 10, 1e9], "배"),
           "by_session": {k: v for k, v in (("프리장", _stats([t for t in rv if t.get("features", {}).get("pre")])),
                                            ("정규장", _stats([t for t in rv if not t.get("features", {}).get("pre")]))) if v["n"]},
           "missed": {"n": len(missed), "avg_max_up": round(st.fmean([m for _, m in missed]), 2) if missed else None,
                      "top": sorted(missed, key=lambda x: -x[1])[:3]},
           "by_prob": _bucket(rv, "p", [0, 0.4, 0.5, 0.6, 1.01], ""),   # 추정 승률 구간별 실제 성적 (추정이 맞는지)
           "ai_chart": {"찬성해서 산 거래": _stats([t for t in rv if (t.get("features") or {}).get("ai_chart") == "찬성"]),
                        "반대한 종목 그 뒤 최대 상승 평균": round(st.fmean([(x["max"] / x["pick_px"] - 1) * 100 for x in w.values()
                                                             if x.get("ai") == "반대" and x.get("pick_px")]), 2)
                        if any(x.get("ai") == "반대" for x in w.values()) else None},
           "best": max(today, key=lambda t: t["pnl_pct"], default=None), "worst": min(today, key=lambda t: t["pnl_pct"], default=None)}
    for k in ("best", "worst"):
        if rep[k]:
            t = rep[k]; rep[k] = {"sym": t["sym"], "pnl": t["pnl_pct"], "mfe": t["mfe"], "mae": t["mae"], "exit": t.get("exit_kind")}
    rep["eod_mfe"] = _eod_mfe(rv, cfg)

    proposals = []
    with _lock:
        d = _load()
        if len(recent) >= MIN_TRADES:
            n = len(recent)
            mfes = sorted(t["mfe"] for t in recent)
            # 1) 나눠 팔기 수익률: 거의 안 닿으면 낮추고, 대부분 닿으면 높임
            if cfg.get("partial_tp_pct"):
                reach = sum(1 for m in mfes if m >= cfg["partial_tp_pct"]) / n
                if reach < 0.25 and st.median(mfes) >= 2:
                    to = max(3.0, min(cfg["partial_tp_pct"] - 0.5, _r(mfes[int(n * 0.6)])))
                    proposals.append(_propose(d, cfg, "partial_tp_pct", to, "나눠 팔기 가격에 닿는 거래가 너무 적어요",
                                              f"최근 {n}건 중 +{cfg['partial_tp_pct']}% 도달 {reach * 100:.0f}% · 산 뒤 최대 상승 중간값 {st.median(mfes):+.1f}%"))
                elif reach > 0.7:
                    proposals.append(_propose(d, cfg, "partial_tp_pct", min(cfg["take_profit_pct"] - 1, cfg["partial_tp_pct"] + 1),
                                              "대부분 나눠 팔기 가격을 넘어 더 올라요 — 조금 더 들고 가기",
                                              f"최근 {n}건 중 +{cfg['partial_tp_pct']}% 도달 {reach * 100:.0f}%"))
            # 2) 손절: 결국 수익 난 거래도 손절선 근처까지 자주 빠졌다면 → 손절이 너무 빡빡
            winners = [t for t in recent if t["pnl_pct"] > 0]
            if len(winners) >= 3:
                near = sum(1 for t in winners if t["mae"] <= -cfg["stop_loss_pct"] * 0.8) / len(winners)
                if near >= 0.3 and cfg["stop_loss_pct"] < 8:
                    proposals.append(_propose(d, cfg, "stop_loss_pct", _r(cfg["stop_loss_pct"] + 0.5), "수익 난 거래도 손절선 근처까지 자주 빠졌어요 — 조금 여유",
                                              f"수익 거래 {len(winners)}건 중 {near * 100:.0f}%가 -{cfg['stop_loss_pct'] * 0.8:.1f}% 이하까지 하락 후 반등"))
            # 3) 고점 대비 하락 매도: 최고점에서 너무 많이 돌려주면 → 더 빨리 팔기
            trail = [t for t in recent if t.get("exit_kind") == "수익 지키기"]
            if len(trail) >= 3:
                give = st.fmean(t["mfe"] - t["pnl_pct"] for t in trail)
                if give > cfg["trail_pct"] * 1.2 and cfg["trail_pct"] > 2:
                    proposals.append(_propose(d, cfg, "trail_pct", _r(cfg["trail_pct"] - 0.5), "최고점에서 수익을 많이 돌려주고 팔고 있어요",
                                              f"'수익 지키기' 매도 {len(trail)}건 평균: 최고 +{st.fmean(t['mfe'] for t in trail):.1f}% → 판 가격 {st.fmean(t['pnl_pct'] for t in trail):+.1f}%"))
            # 4) 프리장 성적
            pre = [t for t in recent if t.get("features", {}).get("pre")]
            if len(pre) >= 3:
                s_ = _stats(pre)
                if s_["win_rate"] < 20 and len(pre) >= 5 and cfg.get("us_premarket"):
                    proposals.append(_propose(d, cfg, "us_premarket", False, "프리장 매수 성적이 계속 나빠요 — 정규장부터만",
                                              f"프리장 {len(pre)}건 승률 {s_['win_rate']}% · 평균 {s_['avg']:+.2f}%"))
                elif s_["win_rate"] < 35 and s_["avg"] < 0:
                    proposals.append(_propose(d, cfg, "pre_volume_ratio", round(min(5, cfg.get("pre_volume_ratio", 0.2) * 1.5), 2),
                                              "프리장은 거래가 더 많이 몰린 종목만", f"프리장 {len(pre)}건 승률 {s_['win_rate']}% · 평균 {s_['avg']:+.2f}%"))
            # 5) 매수 시점 상승률: 덜 오른 걸 산 게 나쁘면 기준 올리고, 너무 오른 걸 산 게 나쁘면 상한 내림
            ch = [t for t in recent if t.get("features", {}).get("change") is not None]
            if len(ch) >= 6:
                med = st.median(t["features"]["change"] for t in ch)
                low = [t["pnl_pct"] for t in ch if t["features"]["change"] < med]
                high = [t["pnl_pct"] for t in ch if t["features"]["change"] >= med]
                if low and high and st.fmean(low) < 0 < st.fmean(high) and st.fmean(high) - st.fmean(low) > 2:
                    proposals.append(_propose(d, cfg, "surge_min_change_pct", _r(max(cfg["surge_min_change_pct"] + 0.5, med)),
                                              "덜 오른 종목을 산 게 성적이 나빠요", f"상승률 {med:.1f}% 미만에서 산 거래 평균 {st.fmean(low):+.2f}% vs 이상 {st.fmean(high):+.2f}%"))
                elif low and high and st.fmean(high) < 0 < st.fmean(low) and st.fmean(low) - st.fmean(high) > 2:
                    proposals.append(_propose(d, cfg, "surge_max_change_pct", _r(max(cfg["surge_min_change_pct"] + 3, med), 1),
                                              "이미 너무 오른 종목을 산 게 성적이 나빠요", f"상승률 {med:.1f}% 이상에서 산 거래 평균 {st.fmean(high):+.2f}% vs 미만 {st.fmean(low):+.2f}%"))
            # 6) 거래량 배수
            rt = [t for t in recent if t.get("features", {}).get("ratio") is not None and not t["features"].get("pre")]
            if len(rt) >= 6:
                med = st.median(t["features"]["ratio"] for t in rt)
                low = [t["pnl_pct"] for t in rt if t["features"]["ratio"] < med]
                high = [t["pnl_pct"] for t in rt if t["features"]["ratio"] >= med]
                if low and high and st.fmean(low) < 0 < st.fmean(high) and st.fmean(high) - st.fmean(low) > 2:
                    proposals.append(_propose(d, cfg, "surge_volume_ratio", _r(max(cfg["surge_volume_ratio"] + 0.5, med)),
                                              "거래량이 덜 붙은 종목을 산 게 성적이 나빠요", f"거래량 {med:.1f}배 미만 평균 {st.fmean(low):+.2f}% vs 이상 {st.fmean(high):+.2f}%"))
        rep["proposals"] = [p["id"] for p in proposals if p]
        rep["note"] = "" if len(recent) >= MIN_TRADES else f"거래가 {len(recent)}건뿐이라 규칙 조정 제안은 {MIN_TRADES}건 이상 쌓이면 시작해요"
        d["reviews"] = [r for r in d["reviews"] if not (r["day"] == day and r["mode"] == mode and r.get("market", "US") == mk)] + [rep]
        _save(d)

    if use_ai and (today or missed):
        rep["text"] = (_ai_text(rep, [p for p in proposals if p]) if cfg.get("claude_trading", True) is not False
                       else _plain_text(rep, [p for p in proposals if p]))   # 🧠 Claude 없이: 숫자로 쓴 복기
        with _lock:
            d = _load()
            for r in d["reviews"]:
                if r["day"] == day and r["mode"] == mode and r.get("market", "US") == mk:
                    r["text"] = rep["text"]
            _save(d)
    return rep


def _plain_text(rep: dict, proposals: list[dict]) -> str:
    """Claude 없이 쓰는 하루 복기 (숫자만)"""
    t = rep.get("today") or {}
    out = [f"오늘 거래 {t.get('n', 0)}건" + (f" · 승률 {t['win_rate']}% · 평균 {t['avg']:+.2f}%" if t.get("n") else "")]
    for name, key in (("청산 유형", "by_exit"), ("상승률 구간", "by_change"), ("거래량 구간", "by_ratio")):
        g = {k: v for k, v in (rep.get(key) or {}).items() if isinstance(v, dict) and v.get("n")}
        if g:
            best = max(g.items(), key=lambda kv: kv[1].get("avg", 0)); worst = min(g.items(), key=lambda kv: kv[1].get("avg", 0))
            out.append(f"{name}: 좋음 {best[0]}({best[1]['n']}건 {best[1]['avg']:+.2f}%) · 나쁨 {worst[0]}({worst[1]['n']}건 {worst[1]['avg']:+.2f}%)")
    e = rep.get("eod_mfe") or {}
    if e.get("n"):   # 마감 정리 건의 보유 중 최고 수익률
        out.append(f"마감 정리 {e['n']}건: 보유 중 최고 중간값 {e['mfe_med']:+.2f}% · 익절 +{e['tp']:g}% 도달 {e['reach_tp']}건")
    if proposals:
        out.append("규칙 조정 제안: " + ", ".join(f"{p.get('label', '')} {p.get('from')}→{p.get('to')}" for p in proposals[:3]))
    return "\n".join(out)


def _ai_text(rep: dict, proposals: list[dict]) -> str:
    from . import providers as pv
    from . import team as tm
    data = {k: rep.get(k) for k in ("today", "recent_since", "since", "by_exit", "by_change", "by_ratio", "by_session", "missed", "best", "worst", "eod_mfe")}
    from . import statwin as sw
    prompt = ("자동매매 하루 기록이에요. 사장님께 5~7줄로 쉬운 말 복기를 써 주세요: 오늘 결과, 잘된 점, 아쉬운 점, 내일 주의할 점. "
              "숫자는 아래 값만 쓰고 지어내지 마세요. 투자 권유 문구는 빼고요.\n"
              f"📏 recent_since·by_* 는 집계 기준({sw.since()}) 이후 거래만이에요. 기준 이전 거래는 '학습용 표본'(since.old)이라 성적에 섞지 마세요. "
              f"거래가 {sw.MIN_N}건 미만인 묶음은 승률 대신 '표본 부족(n건)'이라고 쓰세요.\n"
              f"기록: {json.dumps(data, ensure_ascii=False)}\n제안된 규칙 조정: {json.dumps([{k: p[k] for k in ('label', 'from', 'to', 'why')} for p in proposals], ensure_ascii=False)}")
    try:
        return pv.chat(tm.fast_spec(), "너는 트레이딩 복기 담당이다. 짧고 정확하게.", [{"role": "user", "content": prompt}],
                       effort="low", timeout=120).strip()
    except Exception as e:
        return f"(AI 요약 실패: {type(e).__name__} — 숫자 표는 그대로 보세요)"


def record_auto(param: str, label: str, frm, to, why: str, evidence: str) -> dict:
    """자동 조정 기록 (이미 적용된 상태로 저장 → 화면에서 [되돌리기] 가능)"""
    with _lock:
        d = _load()
        p = {"id": uuid.uuid4().hex[:8], "param": param, "label": label, "from": frm, "to": to, "why": why, "evidence": evidence,
             "created": _now(), "status": "applied", "prev": frm, "applied": _now(), "auto": True}
        d["proposals"].append(p)
        _save(d)
    return p


def decide(pid: str, action: str, auto: bool = False, to=None) -> dict:
    """제안 적용/거절/되돌리기 (auto=True 면 자동 조정으로 적용, to 로 범위 안 값으로 바꿔 적용 가능)"""
    from . import autotrade as at
    with _lock:
        d = _load()
        p = next((x for x in d["proposals"] if x["id"] == pid), None)
        if not p:
            return {"ok": False, "message": "없는 제안이에요"}
        if action == "apply" and p["status"] == "pending":
            if to is not None:
                p["to"] = to
            prev = at.config().get(p["param"])
            if prev == p["to"]:
                p.update(status="rejected", why=p["why"] + " (이미 범위 끝이라 그대로)")
                _save(d)
                return {"ok": False, "message": "범위 끝이라 그대로"}
            r = at.save_config({p["param"]: p["to"]}, _by_auto=auto)
            if auto:
                p["auto"] = True
            if not r.get("ok"):
                return r
            p.update(status="applied", prev=prev, applied=_now())
        elif action == "reject" and p["status"] == "pending":
            p.update(status="rejected")
        elif action == "revert" and p["status"] == "applied":
            r = at.save_config({p["param"]: p["prev"]})
            if p["param"] == "mode":
                at.note_user_mode(p["prev"])
            if not r.get("ok"):
                return r
            p.update(status="reverted")
        else:
            return {"ok": False, "message": "지금 상태에서는 할 수 없어요"}
        _save(d)
    at.event("자동 조정" if auto else "학습", f"{'자동 적용' if auto else '제안 ' + dict(apply='적용', reject='거절', revert='되돌림')[action]}: {p['label']} {p['from']} → {p['to']}"
             + (f" — {p['why']}" if auto else ""))
    return {"ok": True, "proposal": p}


def overview(day: str, mode: str, market: str | None = None) -> dict:
    with _lock:
        d = _load()
    revs = [r for r in d["reviews"] if r["mode"] == mode and (not market or r.get("market", "US") == market)]
    from . import statwin as sw
    ss = sw.view([t for t in d["trades"] if t["closed"] and t["mode"] == mode and (not market or _tm(t) == market)])
    return {"today": today_stats(day, mode, market), "review": revs[-1] if revs else None, "since": ss,   # 📏 기준 이후 누적
            "proposals": [p for p in d["proposals"] if p["status"] in ("pending", "applied")][-20:][::-1],
            "trades": [t for t in d["trades"] if t["mode"] == mode and (not market or _tm(t) == market)][-30:][::-1],
            "rebound": rebound_stats(market or "US", d)}


# ── 🔄 2호 반등 확인 진입 vs 기존 진입 비교 (기록·보고만, 매매엔 영향 없음) ──
def _grp(ts: list[dict]) -> dict:
    n = len(ts)
    if not n:
        return {"n": 0, "win_rate": 0, "avg": 0.0, "mfe_avg": 0.0}
    return {"n": n, "win_rate": round(sum(1 for t in ts if float(t.get("pnl_pct") or 0) > 0) / n * 100),
            "avg": round(st.fmean(float(t.get("pnl_pct") or 0) for t in ts), 2),
            "mfe_avg": round(st.fmean(float(t.get("mfe") or 0) for t in ts), 2)}


def rebound_stats(market: str, d: dict | None = None) -> dict:
    """끝난 2호 거래(실전+가상)를 진입 방식별로 집계: 건수·승률·평균 손익(수수료 뺀)·평균 MFE"""
    if d is None:
        with _lock:
            d = _load()
    g = {REB_TAG: [], PLAIN_TAG: []}
    for t in d.get("trades") or []:
        if not t.get("closed") or _tm(t) != market:
            continue
        k = entry_tag(t)
        if k in g:
            g[k].append(t)
    r, p = _grp(g[REB_TAG]), _grp(g[PLAIN_TAG])
    from . import statwin as sw   # 📏 표시용: 기준 이후만 (이전은 학습용 표본)
    since = {"rebound": sw.view(g[REB_TAG]), "plain": sw.view(g[PLAIN_TAG])}
    return {"rebound": r, "plain": p, "since": since, "goal_n": REB_GOAL_N, "ready": r["n"] >= REB_GOAL_N,
            "diff": {"win_rate": r["win_rate"] - p["win_rate"], "avg": round(r["avg"] - p["avg"], 2),
                     "mfe_avg": round(r["mfe_avg"] - p["mfe_avg"], 2)} if r["n"] and p["n"] else {}}


def rebound_text(market: str) -> str:
    s = rebound_stats(market)
    r, p = s["rebound"], s["plain"]
    from . import statwin as sw
    line = lambda name, x: f"{name} {x['n']}건 · {sw.win_text(x['n'], x['win_rate'])} · 평균 {x['avg']:+.2f}% · 평균 MFE {x['mfe_avg']:+.2f}%"
    if not s["ready"]:
        return f"🔄 반등 확인 진입 비교: {r['n']}/{REB_GOAL_N}건 쌓는 중 (기존 진입 {p['n']}건)"
    ss = s.get("since") or {}
    if ss:   # 📏 기준 이후만
        return f"🔄 2호 진입 비교 — 반등 확인 {ss['rebound']['text']} / 기존 {ss['plain']['text']}"
    out = f"🔄 2호 진입 비교 — {line('반등 확인', r)} / {line('기존', p)}"
    if s["diff"]:
        dd = s["diff"]
        out += f" → 차이 승률 {dd['win_rate']:+d}%p · 평균 {dd['avg']:+.2f}%p · MFE {dd['mfe_avg']:+.2f}%p"
    return out


def rebound_goal_check(market: str) -> str:
    """반등 진입이 20건·40건… 처음 도달하면 보고문 한 번 (규칙·비중은 안 바꿈)"""
    s = rebound_stats(market)
    n = s["rebound"]["n"]
    step = n // REB_GOAL_N * REB_GOAL_N
    if step < REB_GOAL_N:
        return ""
    with _lock:
        d = _load()
        g = d.get("reb_goal")
        if not isinstance(g, dict):
            g = d["reb_goal"] = {}
        if int(g.get(market) or 0) >= step:
            return ""
        g[market] = step
        _save(d)
    return (rebound_text(market) + "\n(기록 보고만 해요 — 반등 진입을 계속 쓸지는 사장님이 정해 주세요"
            + ("" if s["plain"]["n"] else " · 기존 진입 거래가 없어 비교 대상 없음") + ")")


# ── 🧾 급등 유형(공시·뉴스 유무)별 다음날·3일 뒤 성적 (가상 2호만 · 기록·보고만, 규칙은 안 바꿈) ──
FLOW_DISC, FLOW_NEWS, FLOW_SUPPLY, FLOW_UNK = "공시형", "뉴스형", "수급형(이유 불명)", "확인 못 함"
FLOW_GOAL_N = 20


def _flow_rows(d: dict, market: str) -> list[dict]:
    return [t for t in d.get("trades") or [] if t.get("mode") == "paper" and _tm(t) == market and _ts(t) == "surge"
            and (t.get("features") or {}).get("flow_type")]


def flow_fill(market: str, max_syms: int = 40) -> int:
    """일봉 종가로 진입가 대비 다음날·3일 뒤 수익률 채움 (가상 기록만 · 채운 건수)"""
    from . import toss   # 시세 조회만
    with _lock:
        todo = [(t["id"], t["sym"], t["day"], float(t["entry_px"])) for t in _flow_rows(_load(), market)
                if t.get("flow_d3") is None and t.get("entry_px")]
    got: dict[str, dict] = {}
    for sym in list(dict.fromkeys(x[1] for x in todo))[:max_syms]:
        try:
            cl, _, ds = toss.daily(sym, 15)
        except Exception:
            continue
        for tid, s_, day, px in todo:
            if s_ != sym:
                continue
            nxt = [cl[i] for i, dd in enumerate(ds) if str(dd)[:10] > day]
            r = {}
            if len(nxt) >= 1:
                r["flow_d1"] = round((nxt[0] / px - 1) * 100, 2)
            if len(nxt) >= 3:
                r["flow_d3"] = round((nxt[2] / px - 1) * 100, 2)
            if r:
                got[tid] = r
    if not got:
        return 0
    with _lock:
        d = _load()
        for t in d["trades"]:
            if t.get("id") in got:
                t.update(got[t["id"]])
        _save(d)
    return len(got)


def _flow_agg(ts: list[dict]) -> dict:
    d1 = [float(t["flow_d1"]) for t in ts if t.get("flow_d1") is not None]
    d3 = [float(t["flow_d3"]) for t in ts if t.get("flow_d3") is not None]
    return {"n1": len(d1), "d1": round(st.fmean(d1), 2) if d1 else None, "d1_up": round(sum(x > 0 for x in d1) / len(d1) * 100) if d1 else None,
            "n3": len(d3), "d3": round(st.fmean(d3), 2) if d3 else None}


def flow_stats(market: str) -> dict:
    with _lock:
        rows = [t for t in _flow_rows(_load(), market) if t.get("flow_d1") is not None]
    by_type = {k: _flow_agg([t for t in rows if t["features"]["flow_type"] == k]) for k in (FLOW_SUPPLY, FLOW_NEWS, FLOW_DISC, FLOW_UNK)}
    sup = [t for t in rows if t["features"]["flow_type"] == FLOW_SUPPLY]   # 수급형 안에서 폭발 뒤 고점 실패/갱신 비교
    by_hi = {k: _flow_agg([t for t in sup if t["features"].get("spike_hi_fail") == k]) for k in ("실패", "갱신")}
    return {"n": len(rows), "by_type": by_type, "supply_by_hi": by_hi}


def flow_text(market: str) -> str:
    s = flow_stats(market)
    fmt = lambda x: (f"{x['n1']}건 다음날 {x['d1']:+.2f}%(오른 비율 {x['d1_up']}%)" + (f" · 3일 뒤 {x['d3']:+.2f}%({x['n3']}건)" if x["n3"] else "")
                     if x["n1"] else "0건")
    out = f"🧾 급등 유형별 성적(가상·진입가 대비 종가) {s['n']}건 — " + " / ".join(f"{k} {fmt(v)}" for k, v in s["by_type"].items() if v["n1"])
    hi = s["supply_by_hi"]
    if hi["실패"]["n1"] or hi["갱신"]["n1"]:
        out += f" · 수급형 중 폭발 뒤 고점 실패 {fmt(hi['실패'])} / 갱신 {fmt(hi['갱신'])}"
    return out


def flow_goal_check(market: str) -> str:
    """기록 20건·40건… 처음 도달하면 보고문 한 번 (규칙·비중은 안 바꿈)"""
    n = flow_stats(market)["n"]
    step = n // FLOW_GOAL_N * FLOW_GOAL_N
    if step < FLOW_GOAL_N:
        return ""
    with _lock:
        d = _load()
        g = d.get("flow_goal")
        if not isinstance(g, dict):
            g = d["flow_goal"] = {}
        if int(g.get(market) or 0) >= step:
            return ""
        g[market] = step
        _save(d)
    return flow_text(market) + " (기록 보고만 · 참고용)"


def day_sums(mode: str, n: int = 5, market: str | None = None) -> list[float]:
    """최근 복기 n일의 하루 손익 합(%) — 오래된 것 → 최근"""
    with _lock:
        revs = [r for r in _load()["reviews"] if r["mode"] == mode and r["today"].get("n") and (not market or r.get("market", "US") == market)]
    return [r["today"]["sum"] for r in revs[-n:]]


def trades_since(mode: str, since: str, market: str | None = None) -> list[dict]:
    with _lock:
        return [t for t in _load()["trades"] if t["mode"] == mode and t["closed"] and t["entry_time"] >= since and (not market or _tm(t) == market)]


def month_closed_stats(market: str, month_key: str) -> dict:
    """그 달(YYYY-MM)에 끝난 거래의 건수·승률 (실전+가상, 읽기만)"""
    with _lock:
        ts = [t for t in _load()["trades"] if t["closed"] and t.get("exits") and _tm(t) == market
              and str(t["exits"][-1].get("t", "")).startswith(month_key)]
    n = len(ts)
    wins = sum(1 for t in ts if float(t.get("pnl_pct") or 0) > 0)
    return {"n": n, "wins": wins, "win_rate": round(wins / n * 100) if n else 0}


# ── 🚀 30% 초과 급등주 전략만의 실전 성적 ──
def hot_stats(market: str, mode: str = "live") -> dict:
    """누적 수익률 = 실현 손익 합 ÷ 투입 원금 합 (수수료·세금 포함), 건수, 승률, 최고점 대비 최대 하락(누적 수익률 곡선, %p)"""
    with _lock:
        ts = [t for t in _load()["trades"] if t["mode"] == mode and t["closed"] and _tm(t) == market
              and (t.get("strategy") or _strategy(t)) == HOT_TAG]
    ts.sort(key=lambda t: (t["exits"][-1]["t"] if t.get("exits") else t["entry_time"]))
    inv = rl = peak = mdd = 0.0
    wins = 0
    for t in ts:
        i = t.get("invested")
        if i is None:   # 예전 기록: 원금·실현 손익을 수익률로 추정
            i = t["entry_px"] * t["qty_in"]
        r = t.get("realized")
        if r is None:
            r = i * t.get("pnl_pct", 0) / 100
        inv += i; rl += r; wins += r > 0
        cur = rl / inv * 100 if inv else 0.0
        peak = max(peak, cur)
        mdd = max(mdd, peak - cur)
    n = len(ts)
    ret = round(rl / inv * 100, 2) if inv else 0.0
    from . import statwin as sw   # 📏 표시용 기준 이후 집계
    return {"since": sw.view(ts), "n": n, "ret_pct": ret, "win_rate": round(wins / n * 100) if n else 0, "mdd_pct": round(mdd, 2),
            "realized": round(rl, 2), "invested": round(inv, 2), "goal": n >= HOT_GOAL_N and ret > HOT_GOAL_PCT}


def hot_text(market: str) -> str:
    s = hot_stats(market)
    if not s["n"]:
        return "🚀 30%초과 급등 전략(실전): 끝난 거래 없음"
    return (f"🚀 30%초과 급등 전략(실전): 전체 {s['n']}건 · 누적 {s['ret_pct']:+.2f}% · 최대 하락 {s['mdd_pct']:.2f}%p"
            f" (확대 조건 {HOT_GOAL_N}건·+{HOT_GOAL_PCT:g}% {'도달 ✅' if s['goal'] else '미달'}) · 📏 {s['since']['text']}")


def hot_goal_check(market: str) -> str:
    """확대 조건에 새로 도달했으면 보고문 (한 번만 · 조건이 깨지면 다시 보고 가능). 비중은 안 바꿈"""
    s = hot_stats(market)
    with _lock:
        d = _load()
        g = d.setdefault("hot_goal", {})
        if not isinstance(g, dict):
            g = d["hot_goal"] = {}
        was = bool(g.get(market))
        if was == s["goal"]:
            return ""
        g[market] = s["goal"]
        _save(d)
    if not s["goal"]:
        return ""
    return (f"🚀 확대 조건 도달: 30% 초과 급등 전략 실전 {s['n']}건 · 누적 {s['ret_pct']:+.2f}% "
            f"(실현 {s['realized']:+,.2f} ÷ 원금 {s['invested']:,.2f}, 수수료·세금 포함) · 승률 {s['win_rate']}% · 최대 하락 {s['mdd_pct']:.2f}%p"
            "\n※ 비중 확대는 자동으로 하지 않아요 — 사장님이 직접 정해 주세요")


# ── 📒 공유 노트 (두 AI 가 같이 쓰는 교훈 — 교차 복기가 적고, 매수·매도 판단과 채팅이 읽음) ──
LESSONS = COMPANY_DIR / "_cache" / "lessons.json"


REPEAT_TO_RULE = 3   # 같은 교훈이 이만큼 반복되면 → 규칙 반영 개선 제안으로


def _similar(a: str, b: str) -> bool:
    import difflib
    na, nb = (re.sub(r"[\s\[\]()·,.'\"]+", "", x).lower() for x in (a, b))
    return bool(na and nb) and (na == nb or difflib.SequenceMatcher(None, na, nb).ratio() >= 0.75)


def add_lesson(market: str, text: str, by: str = "") -> None:
    """공유 노트에 교훈 추가 (원본은 그대로 쌓음 — 합치기는 📒 노트 정리 회의가 함)
    🔁 비슷한 교훈이 REPEAT_TO_RULE 번 쌓였는데 아직 제안 안 했으면 → '규칙에 반영' 개선 제안을 자동으로 (한 번만)"""
    text = text.strip()
    with _lock:
        d = store.load(LESSONS, lambda: {"items": []})
        sim = [x for x in d["items"] if x.get("market") == market and x.get("kind") != "owner_ref" and _similar(x.get("text", ""), text)]
        n_rep = len(sim) + 1
        today = _now()[:10]
        # 하루 1건까지만 (자동 개선 하루 한도를 교훈 제안이 다 쓰지 않게)
        propose = n_rep >= REPEAT_TO_RULE and not any(x.get("proposed") for x in sim) \
            and not any(str(x.get("proposed", "")).startswith(today) for x in d["items"])
        item = {"t": _now(), "market": market, "text": text[:300], "by": by}
        if propose:
            item["proposed"] = _now()
        d["items"] = (d["items"] + [item])[-200:]
        store.save(LESSONS, d)
    if propose:
        try:
            from . import improve
            improve.create(f"반복되는 교훈을 매매 규칙(코드나 설정)에 반영: {text[:200]}",
                           f"공유 노트에 비슷한 교훈이 {n_rep}번 쌓였는데 규칙은 그대로예요 ({'미장' if market == 'US' else '국장'} · {by}). "
                           "근거 숫자를 학습 기록에서 확인하고, 맞으면 규칙에 반영 · 틀리면 교훈을 고쳐 주세요", team="자동매매 팀")
        except Exception:
            pass
    try:   # 자동매매 팀 기억에도 한 줄 (채팅 AI 가 항상 보게)
        from .agents import Agent
        Agent("trader").remember(f"📒 교훈({'미장' if market == 'US' else '국장'}): {text[:200]}")
    except Exception:
        pass


def add_owner_note(market: str, text: str, to: str) -> str:
    """💬 사장님 참고 의견 — 검증 전이라 '교훈'과 구분해서 공유 노트에만 (팀 기억엔 안 넣음). 기록한 문구 반환"""
    line = f"💬 사장님 참고 의견(→{to[:20]}, 검증 전): {text.strip()[:240]}"
    with _lock:
        d = store.load(LESSONS, lambda: {"items": []})
        d["items"] = (d["items"] + [{"t": _now(), "market": market, "text": line, "by": "owner", "kind": "owner_ref"}])[-200:]
        store.save(LESSONS, d)
    return line


def lessons(market: str | None = None, n: int = 10) -> list[dict]:
    with _lock:
        items = store.load(LESSONS, lambda: {"items": []}).get("items", [])
    return [x for x in items if not market or x.get("market") == market][-n:][::-1]


def lessons_text(market: str | None, n: int = 6) -> str:
    """AI 들이 판단할 때 읽는 공유 노트.
    📒 노트 정리 회의가 합의한 핵심 노트가 있으면: 핵심 노트(중요한 순) 앞 n개 + 그 뒤 새로 생긴 교훈 몇 개
    없으면: 최근 교훈 n개"""
    c = core(market) if market else {}
    if c.get("items"):
        newer = [x for x in lessons(market, 50) if x.get("t", "") > c.get("t", "")][: max(1, n // 3)]
        return " / ".join([x["text"] for x in c["items"][:n]] + [x["text"] for x in newer[::-1]])
    return " / ".join(x["text"] for x in lessons(market, n)[::-1])


# ── 📒 핵심 노트 (노트 정리 회의 합의본 · 원본 교훈은 그대로 보관) ──
CORE = COMPANY_DIR / "_cache" / "notes_core.json"


def core(market: str) -> dict:
    """{"t": 정리한 시각, "items": [{"text", "from", "evidence", "votes"}], ...} — 없으면 {}"""
    with _lock:
        return (store.load(CORE, lambda: {}).get(market) or {}).get("cur") or {}


def set_core(market: str, items: list[dict], **meta) -> None:
    with _lock:
        d = store.load(CORE, lambda: {})
        slot = d.setdefault(market, {})
        if slot.get("cur"):
            slot["prev"] = slot["cur"]
        slot["cur"] = {"t": _now(), "items": items, **meta}
        store.save(CORE, d)


def undo_core(market: str) -> dict:
    """마지막 정리 되돌리기 (그 전 핵심 노트로 · 없으면 핵심 노트 없이 최근 교훈으로)"""
    with _lock:
        d = store.load(CORE, lambda: {})
        slot = d.get(market) or {}
        if not slot.get("cur"):
            return {"ok": False, "message": "되돌릴 정리가 없어요"}
        slot["cur"], slot["prev"] = slot.get("prev"), None
        d[market] = slot
        store.save(CORE, d)
    return {"ok": True, "message": "노트 정리를 되돌렸어요" + ("" if slot["cur"] else " (이제 최근 교훈을 그대로 읽어요)")}


def core_check(market: str) -> str:
    """📒 노트 정리 효과 자동 판단 (사장님 버튼 대신) — 정리한 뒤 같은 시장 끝난 거래(실전+가상) 20건↑이면
    정리 전 최근 40건(최소 20건)과 비교: 평균 마이너스 · 0.5%p↑ 나쁨 · 우연 범위(표준오차 2배) 넘으면 자동으로 되돌림.
    우연 범위면 60건까지 더 지켜보고 유지 확정. 바뀐 결과만 문구로"""
    import math
    cur = core(market)
    if not cur or (cur.get("check") or {}).get("done"):
        return ""
    with _lock:
        ts = [t for t in _load()["trades"] if t.get("closed") and t.get("exits") and _tm(t) == market]
    after = [t for t in ts if t["exits"][-1]["t"] >= cur["t"]]
    before = [t for t in ts if t["exits"][-1]["t"] < cur["t"]][-40:]
    res, done, undo = "", False, False
    if len(after) < 20:
        res = f"효과 확인 중 (정리 뒤 {len(after)}/20건)"
    elif len(before) < 20:
        res, done = "비교할 이전 거래가 적어서 유지", True
    else:
        a_ = [float(t["pnl_pct"]) for t in after]; b_ = [float(t["pnl_pct"]) for t in before]
        aa, ba = st.fmean(a_), st.fmean(b_)
        se = math.sqrt(st.pvariance(a_) / len(a_) + st.pvariance(b_) / len(b_))
        diff = aa - ba
        ev = f"정리 전 {len(b_)}건 평균 {ba:+.2f}% → 정리 뒤 {len(a_)}건 {aa:+.2f}% (차이 {diff:+.2f}%p · 우연 범위 ±{2 * se:.2f}%p)"
        if aa < 0 and diff < -0.5 and diff < -2 * se:
            res, done, undo = f"나빠져서 자동으로 되돌림 ({ev})", True, True
        elif len(after) >= 60 or diff >= 0:
            res, done = f"유지 ({ev})", True
        else:
            res = f"판단 보류 — 차이가 아직 우연 범위 ({ev})"
    with _lock:
        d = store.load(CORE, lambda: {})
        slot = (d.get(market) or {})
        if slot.get("cur") and slot["cur"].get("t") == cur["t"]:
            slot["cur"]["check"] = {"result": res, "done": done, "t": _now()}
            store.save(CORE, d)
    if undo:
        undo_core(market)
    return f"📒 노트 정리 효과: {res}" if done else ""


def last_review_text(mode: str, market: str | None = None) -> str:
    with _lock:
        revs = [r for r in _load()["reviews"] if r["mode"] == mode and (not market or r.get("market", "US") == market)]
    if not revs:
        return ""
    r = revs[-1]
    t = r["today"]
    from . import statwin as sw
    head = f"최근 복기({r['day']}): 거래 {t.get('n', 0)}건" + (f" · {sw.win_text(t['n'], t['win_rate'])} · 평균 {t['avg']:+.2f}%" if t.get("n") else "")
    try:   # 📏 기준 이후 누적 (이전 기록은 학습용 표본으로 따로)
        with _lock:
            ts = [x for x in _load()["trades"] if x["closed"] and x["mode"] == mode and (not market or _tm(x) == market)]
        head += "\n📏 누적 성적 " + sw.view(ts)["text"]
    except Exception:
        pass
    return head + ("\n" + r["text"] if r.get("text") else "")
