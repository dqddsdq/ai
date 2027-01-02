"""🎯 판단 질 점검 — 실전 엔진의 판단이 정말 돈이 되는지 숫자로 확인하고 자동으로 맞춤 (주문 함수 안 부름).

1. 🤖 AI 반대 판단 검증: AI 가 '안 산다'로 막은 종목을 그때 가격으로 샀다면(실전 규칙: 익절·손절·시간 손절·마감)
   어땠을지 채점 → 막은 종목 평균이 AI 가 산 거래보다 확실히 좋으면(20건↑·앞뒤 절반 모두) AI 반대를 '금액 50%로 사기'로 약하게,
   다시 막은 종목이 손해 쪽이면 원래대로 '안 삼'
2. 🚧 지는 구간 차단: 끝난 거래(실전+가상)를 구간(상승률·거래량 배수·시간대·프리장)별로 → 20건↑이고 앞·뒤 절반 모두 평균 마이너스인
   구간은 실전으로 안 삼 (가상으로는 계속 사서 배움 → 좋아지면 자동으로 풀림)
3. 🎲 승률 추정 보정: '승률 p' 라고 추정한 거래들이 실제로 얼마나 이겼는지 구간별로 → 금액 정할 때 추정 승률을 실제에 맞게 고침
기록: _cache/edge_{US|KR}.json (매일 복기 때 다시 계산)
"""

from __future__ import annotations

import statistics as st
import threading
import time
from datetime import datetime, timedelta, timezone

from . import store
from . import tradelearn as tl
from .agents import COMPANY_DIR

KST = timezone(timedelta(hours=9))
_lock = threading.Lock()
VETO_MIN, VETO_MARGIN = 20, 0.3      # 막은 종목 20건↑ · AI 가 산 거래보다 +0.3%p↑ 나으면 AI 반대 약하게
VETO_KEEP = 300                      # 채점 끝난 기록 보관
VETO_TRACK_MAX = 60                  # 동시에 지켜보는 막은 종목
BUCKET_MIN = 20
CAL_MIN = 20                         # 승률 구간마다 이만큼↑ 이어야 보정
CAL_BINS = ((0.0, 0.40), (0.40, 0.50), (0.50, 0.60), (0.60, 1.01))


def _file(m: str):
    return COMPANY_DIR / "_cache" / f"edge_{m}.json"


def _now() -> str:
    return datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S")


def load(m: str) -> dict:
    d = store.load(_file(m), lambda: {})
    for k, v in (("veto_open", []), ("veto_done", []), ("veto_mode", "skip"), ("blocked", {}), ("calib", {})):
        d.setdefault(k, v)
    return d


def _avg(xs: list[float]) -> float:
    return st.fmean(xs) if xs else 0.0


# ── 1. AI 반대 판단 검증 ──
def veto_mode(market: str) -> str:
    """'skip'(원래: AI 가 반대하면 안 삼) / 'shrink'(반대해도 금액 50%로 삼 — 막은 종목이 더 잘 됐을 때)"""
    return load(market).get("veto_mode", "skip")


def veto_add(market: str, sym: str, price: float, c: dict, day: str, kind: str = "AI 판단") -> None:
    if not price:
        return
    with _lock:
        d = load(market)
        if any(x["sym"] == sym and x["day"] == day for x in d["veto_open"] + d["veto_done"][-100:]):
            return   # 같은 종목·같은 날은 한 번만 (독립 표본)
        if len(d["veto_open"]) >= VETO_TRACK_MAX:
            return
        d["veto_open"].append({"sym": sym, "px": float(price), "t": time.time(), "at": _now(), "day": day, "kind": kind,
                               "tp": float(c.get("take_profit_pct", 5)), "sl": float(c.get("stop_loss_pct", 3)),
                               "hold": float(c.get("time_stop_min") or 60), "hold_up": float(c.get("time_stop_up_pct") or 0.5), "hi": float(price)})
        store.save(_file(market), d)


def veto_syms(market: str) -> list[str]:
    return [x["sym"] for x in load(market)["veto_open"]]


def veto_tick(market: str, quotes: dict, minutes, day: str) -> int:
    """막은 종목 채점: 실전 규칙대로 샀다면 언제 팔렸을지 (현재가로) · 끝난 수"""
    q = {k: float(v.get("price") if isinstance(v, dict) else v) for k, v in (quotes or {}).items() if v}
    now = time.time()
    done = 0
    with _lock:
        d = load(market)
        keep = []
        n0 = len(d["veto_open"])
        for x in d["veto_open"]:
            px = q.get(x["sym"])
            if not px:
                if x.get("day") != day:   # 날이 바뀌었는데 시세가 없으면 버림
                    continue
                keep.append(x); continue
            x["hi"] = max(x["hi"], px)
            r = (px / x["px"] - 1) * 100
            mins = (now - x["t"]) / 60
            hi_r = (x["hi"] / x["px"] - 1) * 100
            why = ("익절" if r >= x["tp"] else "손절" if r <= -x["sl"] else
                   "시간 손절" if mins >= x["hold"] and hi_r < x["hold_up"] else
                   "마감" if (minutes is not None and minutes >= 385) or x.get("day") != day else "")
            if why:
                fee = 0.2 if market == "US" else 0.21
                d["veto_done"].append({"sym": x["sym"], "day": x["day"], "kind": x["kind"], "at": x["at"], "why": why,
                                       "ret": round(r - fee - 0.2, 3)})   # 수수료 + 양쪽 0.1% 불리한 체결
                done += 1
            else:
                keep.append(x)
        d["veto_open"] = keep
        d["veto_done"] = d["veto_done"][-VETO_KEEP:]
        if done or len(keep) != n0:
            store.save(_file(market), d)
    return done


def _ai_bought(market: str, days: int = 45) -> list[float]:
    since = (datetime.now(KST) - timedelta(days=days)).strftime("%Y-%m-%d")
    with tl._lock:
        ts = [t for t in tl._load()["trades"] if t.get("closed") and tl._tm(t) == market and t.get("day", "") >= since]
    return [t["pnl_pct"] for t in ts if (t.get("features") or {}).get("ai_decide") == "산다" or (t.get("features") or {}).get("ai_chart") == "찬성"]


def veto_review(market: str) -> str:
    vs = [x["ret"] for x in load(market)["veto_done"]][-60:]
    if len(vs) < VETO_MIN:
        return ""
    bought = _ai_bought(market)
    va, ba = _avg(vs), _avg(bought) if bought else 0.0
    h = len(vs) // 2
    old = veto_mode(market)
    new = old
    if va > 0 and va > ba + VETO_MARGIN and _avg(vs[:h]) > 0 and _avg(vs[h:]) > 0:
        new = "shrink"   # AI 가 막은 종목이 더 잘 됨 → 반대를 '금액 줄이기'로
    elif va < 0 or va < ba:
        new = "skip"
    with _lock:
        d = load(market)
        d["veto_mode"] = new
        d["veto_stat"] = {"n": len(vs), "veto_avg": round(va, 2), "bought_n": len(bought), "bought_avg": round(ba, 2), "t": _now()}
        store.save(_file(market), d)
    if new == old:
        return ""
    return (f"🤖 AI 반대 판단 검증: 막은 종목 {len(vs)}건 평균 {va:+.2f}% vs AI 가 산 거래 {len(bought)}건 {ba:+.2f}% → "
            + ("AI 가 반대해도 금액 50%로 사요 (막은 게 손해였음)" if new == "shrink" else "AI 가 반대하면 다시 안 사요 (막은 게 맞았음)"))


# ── 2. 지는 구간 차단 ──
def bucket_keys(f: dict, minutes=None) -> list[str]:
    f = f or {}
    out = []
    ch = f.get("change")
    if ch is not None:
        ch = float(ch)
        out.append("상승률 " + ("~10%" if ch < 10 else "10~20%" if ch < 20 else "20~30%" if ch < 30 else "30%+"))
    rt = f.get("ratio") if f.get("ratio") is not None else f.get("vol_ratio")
    if rt is not None:
        rt = float(rt)
        out.append("거래량 " + ("~3배" if rt < 3 else "3~5배" if rt < 5 else "5~10배" if rt < 10 else "10배+"))
    if f.get("pre"):
        out.append("시간 프리장")
    else:
        mn = f.get("minute", minutes)
        if mn is not None:
            mn = float(mn)
            out.append("시간 " + ("장 초반 30분" if mn < 30 else "30~120분" if mn < 120 else "120분 뒤"))
    sp = f.get("spike_min")   # ⏱️ 거래량 폭발 뒤 경과 분 (사는 순간 기록 · 예전 기록엔 없음)
    if isinstance(sp, (int, float)) and not isinstance(sp, bool):
        late = sp >= 30 and ch is not None and ch >= 15
        out.append("진입 " + ("늦은 진입(폭발 30분↑·+15%↑)" if late else "폭발 ~10분" if sp < 10 else "폭발 10~30분" if sp < 30 else "폭발 30분↑"))
    return out


def bucket_review(market: str, days: int = 60) -> str:
    since = (datetime.now(KST) - timedelta(days=days)).strftime("%Y-%m-%d")
    with tl._lock:
        ts = [t for t in tl._load()["trades"] if t.get("closed") and tl._tm(t) == market and t.get("day", "") >= since and tl._ts(t) == "surge"
              and t.get("exit_kind") != "외부 정리"]
    ts.sort(key=lambda t: t.get("entry_time", ""))
    g: dict[str, list[float]] = {}
    for t in ts:
        for k in bucket_keys(t.get("features") or {}):
            g.setdefault(k, []).append(float(t["pnl_pct"]))
    blocked, boost = {}, {}
    all_avg = _avg([float(t["pnl_pct"]) for t in ts])
    for k, xs in g.items():
        h = len(xs) // 2
        if len(xs) >= BUCKET_MIN and _avg(xs) < 0 and _avg(xs[:h]) < 0 and _avg(xs[h:]) < 0:
            blocked[k] = {"n": len(xs), "avg": round(_avg(xs), 2)}
        elif (len(xs) >= BUCKET_MIN and _avg(xs) > 0 and _avg(xs[:h]) > 0 and _avg(xs[h:]) > 0
              and _avg(xs) >= all_avg + BOOST_EDGE):   # 📈 이기는 구간: 금액 더 (실전·가상 공통 · 한도 안에서)
            boost[k] = {"n": len(xs), "avg": round(_avg(xs), 2), "mult": BOOST_MULT}
    with _lock:
        d = load(market)
        old, old_b = set(d["blocked"]), set(d.get("boost") or {})
        d["blocked"] = blocked
        d["boost"] = boost
        d["blocked_t"] = _now()
        store.save(_file(market), d)
    new, gone = set(blocked) - old, old - set(blocked)
    bnew, bgone = set(boost) - old_b, old_b - set(boost)
    out = []
    if new or gone:
        out.append("🚧 지는 구간 차단" + (f" · 새로: {', '.join(f'{k}({blocked[k]['n']}건 {blocked[k]['avg']:+.2f}%)' for k in sorted(new))}" if new else "")
                   + (f" · 풀림: {', '.join(sorted(gone))}" if gone else "") + " (실전만 — 가상으로는 계속 배움)")
    if bnew or bgone:
        out.append(f"📈 이기는 구간 금액 {BOOST_MULT:g}배" + (f" · 새로: {', '.join(f'{k}({boost[k]['n']}건 {boost[k]['avg']:+.2f}%)' for k in sorted(bnew))}" if bnew else "")
                   + (f" · 풀림: {', '.join(sorted(bgone))}" if bgone else "") + " (종목당 한도·현금 안에서)")
    return " / ".join(out)


BOOST_MULT, BOOST_EDGE = 1.3, 0.5   # 이기는 구간: 전체 평균보다 +0.5%p↑ 이면 금액 1.3배


def bucket_boost(market: str, f: dict, minutes=None) -> tuple[float, str]:
    """사기 전: 이기는 구간이면 (배수, 이유) · 지는 구간이 하나라도 겹치면 안 키움"""
    d = load(market)
    keys = bucket_keys(f, minutes)
    if any(k in (d.get("blocked") or {}) for k in keys):
        return 1.0, ""
    b = d.get("boost") or {}
    hit = [k for k in keys if k in b]
    if not hit:
        return 1.0, ""
    k = max(hit, key=lambda x: b[x]["avg"])
    return float(b[k]["mult"]), f"📈 이기는 구간 '{k}' ({b[k]['n']}건 평균 {b[k]['avg']:+.2f}% · 앞뒤 모두 플러스) → 금액 {b[k]['mult']:g}배"


# ── 손절 체결 확인 ──
def stop_review(market: str, days: int = 30) -> str:
    """🧯 손절이 기준보다 얼마나 더 밀려 팔리는지 (실전 손절 체결 10건↑) · 바뀐 판정만 알림 (설정은 안 바꿈)"""
    since = (datetime.now(KST) - timedelta(days=days)).strftime("%Y-%m-%d")
    with tl._lock:
        ts = [t for t in tl._load()["trades"] if t.get("closed") and tl._tm(t) == market and t.get("mode") == "live"
              and t.get("exit_kind") == "손절" and t.get("day", "") >= since and isinstance(t.get("stop_slip_pct"), (int, float))]
    if len(ts) < 10:
        return ""
    slips = sorted(float(t["stop_slip_pct"]) for t in ts)
    med = slips[len(slips) // 2]
    bad = med <= -1.0
    with _lock:
        d = load(market)
        was = (d.get("stop_stat") or {}).get("bad")
        d["stop_stat"] = {"n": len(ts), "median": round(med, 2), "bad": bad, "t": _now()}
        store.save(_file(market), d)
    if bad and not was:
        return (f"🧯 손절이 기준 가격보다 중앙값 {med:+.2f}% 더 밀려 팔리고 있어요 ({len(ts)}건) — 급등주라 호가가 얇아서예요. "
                "손절 기준을 조금 좁히거나 거래량 많은 종목 위주로 하는 걸 검토해 보세요")
    if was and not bad:
        return f"🧯 손절 미끄러짐이 줄었어요 (중앙값 {med:+.2f}% · {len(ts)}건)"
    return ""


def bucket_block(market: str, f: dict, minutes=None) -> str:
    """실전 매수 전: 지는 구간이면 이유 (아니면 '')"""
    b = load(market).get("blocked") or {}
    for k in bucket_keys(f, minutes):
        if k in b:
            return f"🚧 지는 구간 '{k}' ({b[k]['n']}건 평균 {b[k]['avg']:+.2f}% · 앞뒤 모두 마이너스) → 실전 대신 가상으로"
    return ""


# ── 3. 승률 추정 보정 ──
def calib_review(market: str, days: int = 60) -> str:
    since = (datetime.now(KST) - timedelta(days=days)).strftime("%Y-%m-%d")
    with tl._lock:
        ts = [t for t in tl._load()["trades"] if t.get("closed") and tl._tm(t) == market and t.get("day", "") >= since
              and (t.get("features") or {}).get("p") is not None and t.get("exit_kind") != "외부 정리"]
    cal = {}
    for lo, hi in CAL_BINS:
        g = [t for t in ts if lo <= float(t["features"]["p"]) < hi]
        if len(g) < CAL_MIN:
            continue
        pred = _avg([float(t["features"]["p"]) for t in g])
        real = sum(float(t["pnl_pct"]) > 0 for t in g) / len(g)
        cal[f"{lo:.2f}-{hi:.2f}"] = {"n": len(g), "pred": round(pred, 3), "real": round(real, 3),
                                    "k": round(max(0.5, min(1.5, real / pred if pred else 1)), 3)}
    with _lock:
        d = load(market)
        d["calib"] = cal
        d["calib_t"] = _now()
        store.save(_file(market), d)
    off = [f"추정 {v['pred'] * 100:.0f}% → 실제 {v['real'] * 100:.0f}%({v['n']}건)" for v in cal.values() if abs(v["k"] - 1) >= 0.15]
    return ("🎲 승률 추정 보정: " + " · ".join(off)) if off else ""


def calib_p(market: str | None, p: float) -> float:
    """금액 정할 때 쓸 보정된 승률 (보정 기록 없으면 그대로)"""
    if not market:
        return p
    cal = load(market).get("calib") or {}
    for k, v in cal.items():
        lo, hi = (float(x) for x in k.split("-"))
        if lo <= p < hi:
            return max(0.0, min(0.95, p * float(v["k"])))
    return p


# ── 4. 매수 가뭄 (후보는 있는데 며칠째 0건 → 관문을 '가상으로 배우기'로) ──
DROUGHT_DAYS, DROUGHT_MIN_CANDS = 2, 10
_dr_cache: dict = {}


def drought(market: str) -> int:
    """끝난 거래일 중 최근 연속으로 '단타 후보 10개↑인데 단타 매수(실전·가상) 0건'인 날 수 (2일 미만이면 0) · 10분 보관"""
    hit = _dr_cache.get(market)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    from . import picker
    today = picker.session_date(market)
    with tl._lock:
        d = tl._load()
        days = sorted(k.split(":", 1)[1] for k, w in d["watch"].items()
                      if k.startswith(market + ":") and len(w) >= DROUGHT_MIN_CANDS and k.split(":", 1)[1] < today)
        bought = {t.get("day") for t in d["trades"] if tl._tm(t) == market and tl._ts(t) == "surge"}   # 후보가 단타 후보라 단타 매수만 셈
    n = 0
    for day in reversed(days):
        if day in bought:
            break
        n += 1
    n = n if n >= DROUGHT_DAYS else 0
    _dr_cache[market] = (time.time(), n)
    return n


def drought_review(market: str) -> str:
    _dr_cache.pop(market, None)
    n = drought(market)
    with _lock:
        d = load(market)
        was = int(d.get("drought") or 0)
        d["drought"] = n
        store.save(_file(market), d)
    if n and not was:
        return (f"🔁 매수 가뭄: 후보는 매일 있는데 {n}거래일째 매수 0건 → 오늘부터 부드러운 관문(시간대·추격·반등·분위기 등)에 걸린 후보도 "
                "가상으로 사서 그 관문이 맞는지 배워요 (실전 돈은 그대로 · 사면 자동으로 풀림)")
    if was and not n:
        return "🔁 매수 가뭄 풀림 — 관문이 원래대로 돌아왔어요"
    return ""


# ── 5. 기대 수익 vs 실제 수익 ──
EV_BINS = ((-99.0, 0.0, "마이너스"), (0.0, 1.0, "0~1%"), (1.0, 2.0, "1~2%"), (2.0, 99.0, "2%↑"))
EV_MIN = 20
EV_CLAMP = 3.0   # 보정 폭 최대 ±3%p


def ev_review(market: str, days: int = 60) -> str:
    """살 때 기대 수익(보정 전 ev_raw) 구간별로 실제 수익 평균과 비교 → 20건↑ · 앞뒤 절반 모두 같은 쪽으로 어긋나면 그 차이만큼 보정 (단타·스윙 따로)"""
    since = (datetime.now(KST) - timedelta(days=days)).strftime("%Y-%m-%d")
    with tl._lock:
        ts = [t for t in tl._load()["trades"] if t.get("closed") and tl._tm(t) == market and t.get("day", "") >= since
              and t.get("exit_kind") != "외부 정리" and isinstance((t.get("features") or {}).get("ev_raw", (t.get("features") or {}).get("ev")), (int, float))]
    ts.sort(key=lambda t: t.get("entry_time", ""))
    out, changed = {}, []
    for style in ("surge", "swing"):
        g = [t for t in ts if tl._ts(t) == style]
        for lo, hi, name in EV_BINS:
            b = [t for t in g if lo <= float(t["features"].get("ev_raw", t["features"].get("ev"))) < hi]
            if len(b) < EV_MIN:
                continue
            pred = [float(t["features"].get("ev_raw", t["features"].get("ev"))) for t in b]
            real = [float(t["pnl_pct"]) for t in b]
            h = len(b) // 2
            gap = _avg(real) - _avg(pred)
            g1, g2 = _avg(real[:h]) - _avg(pred[:h]), _avg(real[h:]) - _avg(pred[h:])
            shift = max(-EV_CLAMP, min(EV_CLAMP, gap)) if (g1 > 0) == (g2 > 0) and abs(gap) >= 0.3 else 0.0
            out[f"{style}:{name}"] = {"n": len(b), "pred": round(_avg(pred), 2), "real": round(_avg(real), 2), "shift": round(shift, 2)}
    with _lock:
        d = load(market)
        old = {k: v.get("shift") for k, v in (d.get("ev_calib") or {}).items()}
        d["ev_calib"] = out
        d["ev_calib_t"] = _now()
        store.save(_file(market), d)
    for k, v in out.items():
        if v["shift"] and abs(float(old.get(k) or 0) - v["shift"]) >= 0.3:
            changed.append(f"{'단타' if k.startswith('surge') else '스윙'} 기대 {k.split(':')[1]}: 기대 평균 {v['pred']:+.2f}% → 실제 {v['real']:+.2f}% ({v['n']}건)")
    return ("📏 기대 수익 vs 실제: " + " · ".join(changed) + " → 앞으로 그 차이만큼 보정해서 판단") if changed else ""


def ev_adjust(market: str, style: str, ev: float) -> tuple[float, str]:
    """기대 수익 보정 (보정 기록 없으면 그대로)"""
    cal = load(market).get("ev_calib") or {}
    for lo, hi, name in EV_BINS:
        if lo <= ev < hi:
            v = cal.get(f"{style}:{name}") or {}
            sh = float(v.get("shift") or 0)
            if sh:
                return ev + sh, f"실제 기록으로 기대 {sh:+.2f}%p 보정"
            break
    return ev, ""


def review(market: str) -> list[str]:
    """매일 복기 때: 세 가지 다시 계산 → 바뀐 것만 알림 문구"""
    out = []
    for fn in (drought_review, veto_review, bucket_review, calib_review, ev_review, stop_review, tl.core_check):
        try:
            m = fn(market)
            if m:
                out.append(m)
        except Exception as e:
            out.append(f"🎯 판단 점검 오류({fn.__name__}): {type(e).__name__}: {e}")
    return out


def text(market: str) -> str:
    d = load(market)
    vs = d.get("veto_stat") or {}
    parts = []
    if d.get("drought"):
        parts.append(f"🔁 매수 가뭄 {d['drought']}거래일 — 관문에 걸린 후보도 가상으로 사서 다시 배우는 중")
    if vs:
        parts.append(f"🤖 AI 반대 검증: 막은 종목 {vs['n']}건 평균 {vs['veto_avg']:+.2f}% vs AI 가 산 거래 {vs['bought_n']}건 {vs['bought_avg']:+.2f}% → "
                     + ("반대해도 금액 50%로 삼" if d.get("veto_mode") == "shrink" else "반대하면 안 삼"))
    elif d["veto_done"] or d["veto_open"]:
        parts.append(f"🤖 AI 반대 검증: 채점 {len(d['veto_done'])}건 · 지켜보는 중 {len(d['veto_open'])}건 (20건부터 판정)")
    if d.get("blocked"):
        parts.append("🚧 실전 차단 구간: " + ", ".join(f"{k}({v['n']}건 {v['avg']:+.2f}%)" for k, v in d["blocked"].items()))
    if d.get("boost"):
        parts.append("📈 금액 더 싣는 구간: " + ", ".join(f"{k}({v['n']}건 {v['avg']:+.2f}%)" for k, v in d["boost"].items()))
    evc = {k: v for k, v in (d.get("ev_calib") or {}).items()}
    if evc:
        parts.append("📏 기대 vs 실제: " + ", ".join(f"{'단타' if k.startswith('surge') else '스윙'} 기대 {k.split(':')[1]} → 기대 {v['pred']:+.2f}% 실제 {v['real']:+.2f}%({v['n']}건)"
                                                   + (f" 보정 {v['shift']:+.2f}" if v.get("shift") else "") for k, v in evc.items()))
    st_ = d.get("stop_stat") or {}
    if st_:
        parts.append(f"🧯 손절 체결: 기준보다 중앙값 {st_['median']:+.2f}% ({st_['n']}건)" + (" ⚠️" if st_.get("bad") else ""))
    cal = d.get("calib") or {}
    if cal:
        parts.append("🎲 승률 보정: " + ", ".join(f"추정 {v['pred'] * 100:.0f}%→실제 {v['real'] * 100:.0f}%" for v in cal.values()))
    return " · ".join(parts)
