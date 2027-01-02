"""🎓 학생 AI — 선생(AI 리그 참가자)들의 '산다/안 산다' + 종목 특징(거래량 흐름·호가·체결 강도·상한가/VI 거리·시간대·지수)
→ 이길 확률을 스스로 배워서 **실전은 학생 하나가** 판단 (Claude 없이 · 계산만 · 주문 함수 안 부름).

- 학습 자료: AI 리그 채점 기록(graded) — 후보마다 선생 전원의 찬반 + 살 때 특징 + '샀다면' 결과(가운데 규칙 = 대조군 매도 규칙)
  · 선생 찬반은 선생마다 따로 입력 (누가 어떤 상황에서 맞는지를 배움) + 찬성 비율
  · 리그 기록은 800건만 남아서 여기 따로 모아 둠 (최근 MAX_ROWS)
- 검증 (자체 모델과 같은 '걸어가며 시험'): 시간 순서로 세 번, 앞으로 배우고 처음 보는 뒤로 시험
  ① 세 번 모두 학생이 고른 후보 평균 > 그 구간 전체 ② 합쳐서 +0.2%p↑ + 우연 범위(표준오차 2.3배) 넘음 ③ 확률 맞추기가 그냥 평균보다 나음
  ④ 지금 방식(실전 자격 선생 중 누구라도 '산다')보다 나아야 함
  → 통과하면 학생이 실전 판단을 맡음 (arena.live_vote 가 학생 판단을 돌려줌) · 못 넘으면 지금 방식 그대로
- 매일 복기 때 다시 학습 · 시장(미장/국장) 따로
기록: _cache/student_{US|KR}.json
"""

from __future__ import annotations

import math
import statistics as st
import threading
from datetime import datetime, timedelta, timezone

from . import selfmodel as sm
from . import store
from .agents import COMPANY_DIR

KST = timezone(timedelta(hours=9))
_lock = threading.Lock()
MAX_ROWS = 4000
MIN_ROWS = 150
P_MIN = 0.5            # 이 확률 미만이면 안 삼 (기대 수익도 + 여야)
MICRO = ("m_ob_imb", "m_spread", "m_wall_up", "m_wall_down", "m_buy_share", "m_big_share", "m_v1x", "m_v5x", "m_vtrend",
         "m_vwap_gap", "m_halts30", "m_up_room", "m_vi_room")
LABELS = {"yes_share": "선생 찬성 비율", "m_ob_imb": "호가 매수 잔량 비중", "m_spread": "호가 차이", "m_wall_up": "위 매도벽까지",
          "m_wall_down": "아래 매수벽까지", "m_buy_share": "체결 강도(매수 비중)", "m_big_share": "큰 체결 비중", "m_v1x": "1분 거래량 배수",
          "m_v5x": "5분 거래량 배수", "m_vtrend": "거래량 늘어남", "m_vwap_gap": "VWAP 거리", "m_halts30": "최근 멈춘 봉(VI)",
          "m_up_room": "상한가까지", "m_vi_room": "VI 까지", **sm.LABELS}


def _file(m: str):
    return COMPANY_DIR / "_cache" / f"student_{m}.json"


def load(m: str) -> dict:
    d = store.load(_file(m), lambda: {})
    d.setdefault("rows", []); d.setdefault("seen", [])
    return d


def x_of(feat: dict, votes: dict, minutes=None) -> dict:
    """후보 하나 → 학생 입력 (학습·판단 똑같이)"""
    f = feat or {}
    x = sm.feats(f, minutes if minutes is not None else f.get("minute"))
    for k in MICRO:
        v = f.get(k)
        x[k] = float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    asked = [v for k, v in (votes or {}).items() if k not in ("ctrl", "student") and v is not None]
    x["yes_share"] = (sum(1 for v in asked if v) / len(asked)) if asked else None
    for k, v in (votes or {}).items():
        if k in ("ctrl", "student"):
            continue
        x[f"v_{k}"] = None if v is None else (1.0 if v else 0.0)
    return x


def ingest(market: str) -> int:
    """AI 리그 채점 기록 → 학생 자료 (새 것만) · 더한 수"""
    from . import arena
    g = list((arena.load(market).get("graded") or []))
    with _lock:
        d = load(market)
        seen = set(d["seen"])
        add = 0
        for r in g:
            key = f"{r.get('day')}:{r.get('sym')}:{r.get('t')}"
            if key in seen or "ctrl" not in (r.get("res") or {}):
                continue
            feat = {**(r.get("feat") or {}), "spike_min": r.get("spike_min")}
            d["rows"].append({"k": key, "day": r.get("day"), "feat": feat, "votes": r.get("votes") or {}, "r": float(r["res"]["ctrl"]),
                              "res": {k: v for k, v in (r.get("res") or {}).items()}, "sit": r.get("sit", "")})
            seen.add(key); add += 1
        d["rows"] = sorted(d["rows"], key=lambda x: x["k"])[-MAX_ROWS:]
        d["seen"] = [x["k"] for x in d["rows"]]
        if add:
            store.save(_file(market), {k: v for k, v in d.items()})
    return add


def _rows(d: dict) -> list[dict]:
    rows = [{"x": x_of(r["feat"], r["votes"]), "y": 1.0 if r["r"] > 0 else 0.0, "r": r["r"], "votes": r["votes"]} for r in d["rows"]]
    keys = set().union(*(r["x"] for r in rows)) if rows else set()   # 선생이 바뀌어도 모든 입력 칸을 같게 (없으면 None)
    for r in rows:
        for k in keys:
            r["x"].setdefault(k, None)
    return rows


def train(market: str, live_ids: list[str] | None = None) -> str:
    """매일 복기 때: 자료 더하기 → 걸어가며 시험 → 실전 맡을지 판정 · 바뀌면 한 줄"""
    try:
        ingest(market)
    except Exception:
        pass
    if live_ids is None:
        try:
            from . import arena
            live_ids = list(arena.load(market).get("live") or [])
        except Exception:
            live_ids = []
    d = load(market)
    rows = _rows(d)
    old_usable = bool(d.get("usable"))
    out = {"t": datetime.now(KST).strftime("%Y-%m-%d %H:%M"), "n": len(rows), "usable": False}
    if len(rows) < MIN_ROWS:
        out["why"] = f"채점 기록 {len(rows)}건 — {MIN_ROWS}건부터 배워요 (그 전엔 지금 방식: 실전 자격 선생이 '산다'면 삼)"
    else:
        n = len(rows)
        ps_all, ys_all, base_all, pk, al, sk, cur = [], [], [], [], [], [], []
        folds_ok = 0
        for a_, b_ in sm.FOLDS:
            tr, te = rows[:int(n * a_)], rows[int(n * a_):int(n * b_)]
            if len(tr) < 60 or len(te) < 15:
                continue
            m = sm._fit(tr)
            ps = [sm._p(m, r["x"]) for r in te]
            p_ = [r["r"] for r, p in zip(te, ps) if p >= P_MIN and sm._ev(m, p) > 0]
            s_ = [r["r"] for r, p in zip(te, ps) if not (p >= P_MIN and sm._ev(m, p) > 0)]
            a_l = [r["r"] for r in te]
            if len(p_) >= 3 and st.fmean(p_) > st.fmean(a_l):
                folds_ok += 1
            pk += p_; sk += s_; al += a_l
            cur += [r["r"] for r in te if any(r["votes"].get(i) for i in live_ids)]
            ps_all += ps; ys_all += [r["y"] for r in te]
            base_all += [st.fmean(r["y"] for r in tr)] * len(te)
        ll, ll0 = sm._logloss(ps_all, ys_all), sm._logloss(base_all, ys_all)
        pa, aa, sa = (st.fmean(x) if x else 0.0 for x in (pk, al, sk))
        ca = st.fmean(cur) if len(cur) >= 5 else None
        se = (math.sqrt(st.pvariance(pk) / len(pk) + st.pvariance(sk) / len(sk)) if len(pk) >= 5 and len(sk) >= 5 else 9.9)
        beats_cur = ca is None or pa > ca
        out.update(test_n=len(al), picked_n=len(pk), picked_avg=round(pa, 2), all_avg=round(aa, 2), skip_avg=round(sa, 2),
                   cur_avg=None if ca is None else round(ca, 2), cur_n=len(cur), folds_ok=folds_ok, logloss=round(ll, 4), logloss_base=round(ll0, 4))
        out["usable"] = (folds_ok == len(sm.FOLDS) and ll <= ll0 and len(pk) >= 10 and pa - aa > sm.EDGE_NEED and pa - sa > 2.3 * se and beats_cur)
        out["why"] = (f"처음 보는 후보로 3번 시험({folds_ok}번 통과): 학생이 고른 {len(pk)}건 평균 {pa:+.2f}% · 전체 {aa:+.2f}% · 안 고른 {sa:+.2f}%"
                      + (f" · 지금 방식(실전 선생 찬성) {len(cur)}건 {ca:+.2f}%" if ca is not None else "")
                      + f" · 우연 범위 ±{2.3 * se:.2f}%p · 확률 오차 {ll:.3f}/{ll0:.3f}")
        if out["usable"]:
            out["model"] = sm._fit(rows)
        out["top"] = _top_feats(sm._fit(rows)) if len(rows) >= MIN_ROWS else []
    with _lock:
        d = load(market)
        d.update(out)
        if not out["usable"]:
            d.pop("model", None)
        store.save(_file(market), d)
    if old_usable != out["usable"]:
        return "🎓 학생 AI " + ("✅ 실전 판단 맡음" if out["usable"] else "⏸️ 아직 견습 (지금 방식으로 실전)") + f" — {out['why']}"
    return ""


def _names() -> dict:
    out = {}
    for mk in ("US", "KR"):
        try:
            from . import arena
            d = arena.load(mk)
            out.update({f"v_{a['id']}": f"선생 '{a['name']}' 찬성" for a in d["alive"] + d["dead"] if isinstance(a, dict) and a.get("id")})
        except Exception:
            pass
    return out


def label(k: str, names: dict | None = None) -> str:
    return LABELS.get(k) or (names or {}).get(k) or k


def _top_feats(m: dict, k: int = 6) -> list[str]:
    """이길 확률에 가장 크게 영향 주는 입력 (복기·토론에 씀)"""
    nm = _names()
    ws = sorted(m["w"].items(), key=lambda kv: -abs(kv[1]))[:k]
    return [f"{label(n, nm)}({'+' if w > 0 else '−'}{abs(w):.2f})" for n, w in ws]


def decide(market: str, feat: dict, votes: dict, minutes=None) -> dict | None:
    """학생이 실전 판단을 맡았으면 {buy, p, ev, size, why} · 아니면 None (지금 방식 그대로)"""
    d = load(market)
    m = d.get("model") if d.get("usable") else None
    if not m:
        return None
    x = x_of(feat, votes, minutes)
    p = sm._p(m, x)
    ev = sm._ev(m, p)
    contrib = sorted(((m["w"][k] * sm._z(m, x, k), k) for k in m["keys"]), key=lambda t: -abs(t[0]))[:3]
    nm = _names() if any(k.startswith("v_") for _, k in contrib) else {}
    why = " · ".join(f"{label(k, nm)}({'+' if c_ > 0 else '−'})" for c_, k in contrib if abs(c_) >= 0.05)
    size = round(min(1.0, max(0.25, (p - P_MIN) / 0.2 + 0.25)), 2)   # 확신(확률)이 높을수록 크게 · 0.25~1
    return {"buy": p >= P_MIN and ev > 0, "p": round(p, 3), "ev": round(ev, 2), "size": size, "why": why}


def text(market: str) -> str:
    d = load(market)
    if not d.get("t"):
        return "🎓 학생 AI: 아직 학습 전 (AI 리그 채점 기록이 쌓이면 매일 복기 때 배움)"
    return (f"🎓 학생 AI: {'✅ 실전 판단 중' if d.get('usable') else '⏸️ 견습'} · 자료 {d.get('n', 0)}건 · {d.get('why', '')}"
            + (f" · 크게 보는 것: {', '.join(d['top'][:4])}" if d.get("top") else ""))
