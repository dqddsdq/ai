"""🧠 자체 학습 모델 — Claude 없이 매매 판단 (파이썬 기본 기능만 · 학습 1초 · 판단 0.001초 · 메모리 몇 MB).

- 학습 자료: 끝난 단타 거래(실전+가상) — 살 때 숫자(상승률·거래량 배수·프리장·장 시작 뒤 분·점수·공시 여부) → 이겼나(수수료 뺀 수익 > 0)
- 모델: 로지스틱 회귀 (구간 나눈 값 + 원래 값 · L2 규제) → 이길 확률 p · 기대 수익 = p×평균 이익 + (1−p)×평균 손실
- 검증(운 거르기): 시간 순서로 앞 70% 로 배우고 뒤 30%(처음 보는 거래)로 시험 →
  ① 확률 맞추기가 '그냥 평균 승률' 보다 나아야 하고 ② 모델이 '산다'고 한 거래 평균이 전체 평균보다 +0.2%p↑ 이어야 '쓸 수 있음'
  → 통과하면 전체 기록으로 다시 배워서 씀 · 못 넘으면 안 씀(규칙·통계 그대로)
- 매일 장 끝나고 복기 때 다시 학습 · 시장(미장/국장)마다 따로
- 판단 이유는 코드가 씀: 어떤 숫자가 확률을 얼마나 올리고 내렸는지
- 주문 함수 안 부름 (계산만)
기록: _cache/selfmodel_{US|KR}.json
"""

from __future__ import annotations

import math
import statistics as st
import threading
from datetime import datetime, timedelta, timezone

from . import store
from . import tradelearn as tl
from .agents import COMPANY_DIR

KST = timezone(timedelta(hours=9))
_lock = threading.Lock()
MIN_TRAIN, MIN_TEST, MIN_PICKED = 80, 30, 10
EDGE_NEED = 0.2          # 모델이 고른 거래가 전체보다 이만큼(%p)↑
L2, ITERS, LR = 0.05, 400, 0.3

LABELS = {"change": "오늘 상승률", "ratio": "거래량 배수", "pre": "프리장", "minute": "장 시작 뒤 분", "score": "후보 점수",
          "news_yes": "공시·뉴스 있음", "news_none": "이유 모를 급등",
          "chg_lo": "상승률 ~15%", "chg_mid": "상승률 15~30%", "chg_hi": "상승률 30%↑",
          "rt_lo": "거래량 ~3배", "rt_mid": "거래량 3~10배", "rt_hi": "거래량 10배↑",
          "early": "장 초반 30분", "late": "장 시작 2시간 뒤"}


def _file(m: str):
    return COMPANY_DIR / "_cache" / f"selfmodel_{m}.json"


def _num(x, d=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def feats(f: dict, minutes=None) -> dict:
    """살 때 숫자 → 모델 입력 (판단할 때와 학습할 때 똑같이)"""
    f = f or {}
    ch, rt = _num(f.get("change")), _num(f.get("ratio"))
    mn = _num(f.get("minute"), _num(minutes, 60)) if f.get("minute") is not None or minutes is not None else 60.0
    pre = 1.0 if f.get("pre") else 0.0
    nw = str(f.get("news") or "")
    return {"change": min(ch, 100.0), "ratio": math.log1p(max(rt, 0.0)), "pre": pre, "minute": min(max(mn, -330.0), 390.0) / 60,
            "score": _num(f.get("score")), "news_yes": 1.0 if nw == "있음" else 0.0, "news_none": 1.0 if nw == "없음" else 0.0,
            "chg_lo": 1.0 if ch < 15 else 0.0, "chg_mid": 1.0 if 15 <= ch < 30 else 0.0, "chg_hi": 1.0 if ch >= 30 else 0.0,
            "rt_lo": 1.0 if rt < 3 else 0.0, "rt_mid": 1.0 if 3 <= rt < 10 else 0.0, "rt_hi": 1.0 if rt >= 10 else 0.0,
            "early": 1.0 if (not pre and mn < 30) else 0.0, "late": 1.0 if (not pre and mn >= 120) else 0.0}


def _rows(market: str, days: int = 180) -> list[dict]:
    since = (datetime.now(KST) - timedelta(days=days)).strftime("%Y-%m-%d")
    with tl._lock:
        ts = [t for t in tl._load()["trades"] if t.get("closed") and tl._tm(t) == market and tl._ts(t) == "surge"
              and t.get("day", "") >= since and t.get("pnl_pct") is not None]
    ts.sort(key=lambda t: t.get("entry_time", ""))
    return [{"x": feats(t.get("features") or {}), "y": 1.0 if float(t["pnl_pct"]) > 0 else 0.0, "r": float(t["pnl_pct"])} for t in ts]


def _sig(z: float) -> float:
    return 1 / (1 + math.exp(-max(-30.0, min(30.0, z))))


def _fit(rows: list[dict]) -> dict:
    keys = sorted(rows[0]["x"])
    mu = {k: st.fmean(r["x"][k] for r in rows) for k in keys}
    sd = {k: (st.pstdev([r["x"][k] for r in rows]) or 1.0) for k in keys}
    Z = [[(r["x"][k] - mu[k]) / sd[k] for k in keys] for r in rows]
    Y = [r["y"] for r in rows]
    n, m = len(Z), len(keys)
    w, b = [0.0] * m, math.log((sum(Y) + 1) / (n - sum(Y) + 1))
    for _ in range(ITERS):   # 경사 하강 (작은 데이터라 충분)
        gw, gb = [0.0] * m, 0.0
        for z, y in zip(Z, Y):
            e = _sig(b + sum(wi * zi for wi, zi in zip(w, z))) - y
            gb += e
            for i in range(m):
                gw[i] += e * z[i]
        b -= LR * gb / n
        w = [wi - LR * (gwi / n + L2 * wi) for wi, gwi in zip(w, gw)]
    wins = [r["r"] for r in rows if r["y"]]
    loss = [r["r"] for r in rows if not r["y"]]
    return {"keys": keys, "mu": mu, "sd": sd, "w": dict(zip(keys, w)), "b": b,
            "avg_win": st.fmean(wins) if wins else 2.0, "avg_loss": st.fmean(loss) if loss else -2.0}


def _p(model: dict, x: dict) -> float:
    return _sig(model["b"] + sum(model["w"][k] * (x.get(k, model["mu"][k]) - model["mu"][k]) / model["sd"][k] for k in model["keys"]))


def _ev(model: dict, p: float) -> float:
    return p * model["avg_win"] + (1 - p) * model["avg_loss"]


def _logloss(ps: list[float], ys: list[float]) -> float:
    return -st.fmean(y * math.log(max(p, 1e-6)) + (1 - y) * math.log(max(1 - p, 1e-6)) for p, y in zip(ps, ys))


def train(market: str) -> str:
    """매일 복기 때: 학습 → 처음 보는 거래로 시험 → 쓸 수 있는지 판정 · 바뀐 것만 문구로"""
    rows = _rows(market)
    old = load(market)
    out = {"t": datetime.now(KST).strftime("%Y-%m-%d %H:%M"), "n": len(rows), "usable": False}
    if len(rows) < MIN_TRAIN + MIN_TEST:
        out["why"] = f"기록 {len(rows)}건 — {MIN_TRAIN + MIN_TEST}건부터 학습해요 (그 전엔 규칙·통계로)"
    else:
        k = int(len(rows) * 0.7)
        tr, te = rows[:k], rows[k:]
        m = _fit(tr)
        ps = [_p(m, r["x"]) for r in te]
        ys = [r["y"] for r in te]
        base = st.fmean(r["y"] for r in tr)
        ll, ll0 = _logloss(ps, ys), _logloss([base] * len(te), ys)
        picked = [r["r"] for r, p in zip(te, ps) if _ev(m, p) > 0]
        all_avg = st.fmean(r["r"] for r in te)
        pk_avg = st.fmean(picked) if picked else 0.0
        out.update(test_n=len(te), logloss=round(ll, 4), logloss_base=round(ll0, 4), picked_n=len(picked),
                   picked_avg=round(pk_avg, 2), all_avg=round(all_avg, 2))
        out["usable"] = ll <= ll0 and len(picked) >= MIN_PICKED and pk_avg > all_avg + EDGE_NEED
        out["why"] = (f"처음 보는 {len(te)}건 시험: 모델이 고른 {len(picked)}건 평균 {pk_avg:+.2f}% vs 전체 {all_avg:+.2f}% · "
                      f"확률 오차 {ll:.3f} (그냥 평균이면 {ll0:.3f})")
        if out["usable"]:
            out["model"] = _fit(rows)   # 통과하면 전체 기록으로 다시 배워서 씀
    with _lock:
        store.save(_file(market), out)
    if bool(old.get("usable")) != out["usable"] or not old:
        return ("🧠 자체 모델 " + ("✅ 사용 시작" if out["usable"] else "⏸️ 아직 안 씀 (규칙·통계로 판단)") + f" — {out['why']}")
    return ""


def load(market: str) -> dict:
    return store.load(_file(market), lambda: {})


def predict(market: str, f: dict, minutes=None) -> dict | None:
    """쓸 수 있는 모델이면 {p, ev, why} · 아니면 None"""
    d = load(market)
    m = d.get("model") if d.get("usable") else None
    if not m:
        return None
    x = feats(f, minutes)
    p = _p(m, x)
    contrib = sorted(((m["w"][k] * (x[k] - m["mu"][k]) / m["sd"][k], k) for k in m["keys"]), key=lambda t: -abs(t[0]))[:3]
    why = " · ".join(f"{LABELS.get(k, k)}({'+' if c_ > 0 else '−'})" for c_, k in contrib if abs(c_) >= 0.05)
    return {"p": round(p, 3), "ev": round(_ev(m, p), 2), "why": why}


def decide(market: str, cd: dict, minutes=None):
    """실전 엔진 매수 판단 (Claude 대신): (살지, 금액 배수 0.25~1, 이유, '') · 모델 못 쓰면 None (규칙대로)"""
    r = predict(market, (cd or {}).get("features") or {}, minutes)
    if not r:
        return None
    ok = r["ev"] > 0 and r["p"] >= 0.35
    size = max(0.25, min(1.0, 0.25 + (r["p"] - 0.4) * 2.5))
    return ok, size, f"🧠 자체 모델: 이길 확률 {r['p'] * 100:.0f}% · 기대 {r['ev']:+.2f}%" + (f" ({r['why']})" if r["why"] else ""), ""


# ── AI 리그 (Claude 없이): 참가자 성격 글에서 규칙 카드를 만들어 판단 ──
def _card(persona: str) -> list[tuple[str, object]]:
    s = persona or ""
    rules = []
    has = lambda *ws: any(w in s for w in ws)   # noqa: E731
    if has("프리장", "장 초반"):
        rules.append(("이른 시간", lambda f, e: bool(f.get("pre")) or _num(f.get("minute"), 999) < 30))
    if has("거래량") and has("5배", "폭발", "터지"):
        rules.append(("거래량 5배↑", lambda f, e: _num(f.get("ratio")) >= 5))
    if has("눌림", "VWAP", "되돌림"):
        rules.append(("눌림 구간", lambda f, e: 10 <= _num(f.get("change")) <= 30 and _num(f.get("minute"), 0) >= 30))
    if has("공시", "뉴스", "이유"):
        rules.append(("이유 있는 급등", lambda f, e: str(f.get("news") or "") == "있음"))
    if has("보수", "확신", "승률"):
        rules.append(("확신", lambda f, e: _num(e.get("p")) >= 0.55 and _num(e.get("ev")) > 0))
    if has("추세", "고점을 계속"):
        rules.append(("강한 추세", lambda f, e: _num(f.get("change")) >= 20 and _num(f.get("ratio")) >= 3))
    if has("역발상", "덜 오른", "과열"):
        rules.append(("덜 오른 구간", lambda f, e: 10 <= _num(f.get("change")) <= 25))
    if has("속공", "속도", "빠른"):
        rules.append(("빠른 순간", lambda f, e: _num(f.get("minute"), 999) < 60 and _num(f.get("ratio")) >= 5))
    if has("돌파"):
        rules.append(("돌파", lambda f, e: _num(f.get("change")) >= 15 and _num(f.get("ratio")) >= 3))
    if has("통계", "숫자", "표본"):
        rules.append(("통계 확신", lambda f, e: _num(e.get("n")) >= 10 and _num(e.get("p")) >= 0.5))
    return rules or [("기대 플러스", lambda f, e: _num(e.get("ev")) > 0)]


def arena_votes(market: str, asked: list[dict], cd: dict) -> dict:
    """리그 참가자 판단 (Claude 대신): 성격 글의 규칙을 모두 만족하면 '산다' · 자체 모델이 확실히 지는 후보(기대 −1%↓)면 다 '안 삼'"""
    f = (cd or {}).get("features") or {}
    e = dict((cd or {}).get("est") or {})
    r = predict(market, f)
    if r:
        e.update(p=r["p"], ev=r["ev"])
        if r["ev"] <= -1:
            return {a["id"]: False for a in asked}
    return {a["id"]: all(fn(f, e) for _, fn in _card(a.get("persona", ""))) for a in asked}


def text(market: str) -> str:
    d = load(market)
    if not d:
        return ""
    return ("🧠 자체 모델 " + ("✅ 사용 중" if d.get("usable") else "⏸️ 대기") + f" ({d.get('t', '')}) — {d.get('why', '')}")
