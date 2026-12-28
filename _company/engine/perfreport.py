"""📊 성적 요약 (Claude 가 GitHub 에서 읽고 개선하는 용) — 사장님이 '% 요약만 올리기' 로 허락함.

- 들어가는 것: 수익률(%)·건수·승률·구간별 성적·안 산 이유·판단 질 점검·자체 모델·AI 리그·그림자 상위 조합·설정 일부(%·분·배수)
- 절대 안 들어가는 것: 금액(원·달러)·잔고·현금·수량·가격·계좌번호·토큰·키·종목별 보유 내역 → 맨 끝에 다시 검사해서 섞이면 안 씀
- 매일 복기 뒤 _company/reports/perf_{US|KR}.json 에 쓰고 GitHub 동기화로 올라감 (이 폴더만 올라감 · _cache 는 그대로 안 올라감)
"""

from __future__ import annotations

import json
import re
import statistics as st
from datetime import datetime, timedelta, timezone

from .agents import COMPANY_DIR

KST = timezone(timedelta(hours=9))
REPORT_DIR = COMPANY_DIR / "reports"
# 설정 중 %·분·배수·켜기끄기만 (금액·한도 원화·계좌 관련은 안 넣음)
SAFE_CFG = ("mode", "strategy", "stop_loss_pct", "partial_tp_pct", "partial_tp_ratio", "take_profit_pct", "trail_pct", "trail_wide_after_pct",
            "trail_wide_pct", "time_stop_min", "time_stop_up_pct", "limit_slip_pct", "surge_min_change_pct", "surge_max_change_pct",
            "surge_volume_ratio", "surge_min_change_regular", "surge_buy_cutoff_min", "live_needs_proof", "live_proof_n", "live_quality",
            "lane_swing_mode", "lane_surge_mode", "claude_trading", "ai_decide", "paper_learn", "relook", "arena_on", "arena_live",
            "arena_live_n", "monthly_target_pct", "pick_count", "max_daily_loss_pct", "shadow_on", "shadow_count", "prob_sizing",
            "no_rebuy_after_loss", "stop_slip_pct", "exit_check_sec", "hist_samples", "us_premarket")
MONEY_RE = re.compile(r"(\d[\d,]*\s*원|\$\s*\d|\d+(\.\d+)?\s*달러|[0-9]{1,3}(,[0-9]{3})+)")   # 금액처럼 보이면 거름


def _avg(xs):
    return round(st.fmean(xs), 2) if xs else None


def _grp(ts: list[dict]) -> dict:
    r = [float(t["pnl_pct"]) for t in ts]
    if not r:
        return {"n": 0}
    h = len(r) // 2
    return {"n": len(r), "avg": _avg(r), "win": round(sum(x > 0 for x in r) / len(r) * 100), "front": _avg(r[:h]), "back": _avg(r[h:]),
            "worst": round(min(r), 2), "best": round(max(r), 2)}


def build(market: str) -> dict:
    from . import autotrade as at
    from . import edge, selfmodel
    from . import tradelearn as tl
    with at.in_market(market):
        c = at.config()
    now = datetime.now(KST)
    since = (now - timedelta(days=30)).strftime("%Y-%m-%d")
    with tl._lock:
        d = tl._load()
        allt = [t for t in d["trades"] if tl._tm(t) == market]
    closed = sorted([t for t in allt if t.get("closed") and t.get("day", "") >= since and t.get("exit_kind") != "외부 정리"],
                    key=lambda t: t.get("entry_time", ""))
    rep: dict = {"market": market, "generated": now.strftime("%Y-%m-%d %H:%M KST"), "window_days": 30,
                 "config": {k: c.get(k) for k in SAFE_CFG}}
    by = lambda key: {k: _grp([t for t in closed if key(t) == k]) for k in sorted({key(t) for t in closed}, key=str)}   # noqa: E731
    rep["all"] = _grp(closed)
    rep["by_book"] = by(lambda t: t.get("mode"))
    rep["by_style"] = by(lambda t: tl._ts(t))
    rep["by_exit"] = by(lambda t: t.get("exit_kind") or "?")
    rep["by_day"] = by(lambda t: t.get("day"))
    sg = [t for t in closed if tl._ts(t) == "surge"]
    buckets: dict = {}
    for t in sg:
        for k in edge.bucket_keys(t.get("features") or {}):
            buckets.setdefault(k, []).append(t)
    rep["surge_buckets"] = {k: _grp(v) for k, v in sorted(buckets.items())}
    rep["surge_mfe"] = {"never_plus1": sum(1 for t in sg if float(t.get("mfe") or 0) < 1), "n": len(sg),
                        "plus3_then_loss": sum(1 for t in sg if float(t.get("mfe") or 0) >= 3 and float(t["pnl_pct"]) <= 0),
                        "avg_mfe": _avg([float(t.get("mfe") or 0) for t in sg]), "avg_mae": _avg([float(t.get("mae") or 0) for t in sg])}
    slips = [float(t["stop_slip_pct"]) for t in closed if isinstance(t.get("stop_slip_pct"), (int, float))]
    rep["stop_slip"] = {"n": len(slips), "median": round(st.median(slips), 2) if slips else None}
    op = [t for t in allt if not t.get("closed")]
    rep["open_trades"] = {"n": len(op), "by_book": {m: sum(1 for t in op if t.get("mode") == m) for m in ("live", "paper")},
                          "oldest_days": max(((now - datetime.strptime(t.get("day", now.strftime("%Y-%m-%d"))[:10], "%Y-%m-%d").replace(tzinfo=KST)).days
                                              for t in op), default=0)}
    # 후보·안 산 이유 (종목 이름 없이 숫자만)
    days = sorted(k.split(":", 1)[1] for k in d["watch"] if k.startswith(market + ":"))[-7:]
    rep["candidates"] = {day: {"n": len(d["watch"].get(f"{market}:{day}") or {}),
                               "bought": sum(1 for x in (d["watch"].get(f"{market}:{day}") or {}).values() if x.get("bought"))} for day in days}
    try:
        from . import extras, store
        g = store.load(extras.GATE_FILE, lambda: {})
        rep["skip_reasons"] = {day: {k: len(v) for k, v in (g.get(f"{market}:{day}") or {}).items()} for day in days}
    except Exception:
        rep["skip_reasons"] = {}
    ed = edge.load(market)
    rep["edge"] = {"drought_days": ed.get("drought", 0), "veto_mode": ed.get("veto_mode"), "veto_stat": ed.get("veto_stat"),
                   "blocked": ed.get("blocked"), "boost": ed.get("boost"), "calib": ed.get("calib"), "ev_calib": ed.get("ev_calib"), "stop_stat": ed.get("stop_stat")}
    sm = selfmodel.load(market)
    rep["selfmodel"] = {k: sm.get(k) for k in ("usable", "n", "why", "folds_ok", "picked_n", "picked_avg", "all_avg", "t")}
    try:
        from . import student
        sd_ = student.load(market)
        rep["student"] = {k: sd_.get(k) for k in ("usable", "n", "why", "folds_ok", "picked_n", "picked_avg", "all_avg", "skip_avg", "cur_avg", "cur_n", "top", "t")}
    except Exception:
        rep["student"] = {}
    try:
        from . import arena
        rep["arena"] = [{k: r.get(k) for k in ("name", "live", "n", "avg", "wavg", "win", "m30", "m30_n", "edge", "ctrl", "why_not")}
                        for r in arena.board(market, c)]
    except Exception:
        rep["arena"] = []
    try:
        from . import shadow
        ov = shadow.overview(c, market)
        rows = [r for r in ov.get("rows", []) if r.get("n_all")]
        rep["shadow_top"] = [{k: r.get(k) for k in ("name", "diff", "n_all", "win_all", "avg_all", "worst")}
                             for r in sorted(rows, key=lambda r: -float(r.get("avg_all") or 0))[:8]]
        rep["shadow_current"] = next(({k: r.get(k) for k in ("n_all", "win_all", "avg_all")} for r in ov.get("rows", []) if r.get("name") == "현재"), None)
    except Exception:
        rep["shadow_top"] = []
    try:
        from . import histsample as hs
        hr = [float(r["pnl_pct"]) for r in hs.load(market)]
        rep["hist_samples"] = {"n": len(hr), "avg": _avg(hr)}
    except Exception:
        pass
    try:
        from . import extras
        rep["rule_changes"] = [{"t": x.get("t"), "before": x.get("before"), "after": x.get("after"), "result": x.get("result")}
                               for x in extras.rule_history(8)]
    except Exception:
        rep["rule_changes"] = []
    with at.in_market(market):
        evs = (at.state().get("events") or [])[-300:]
    errs: dict = {}
    for e in evs:
        if e.get("kind") == "오류":
            k = re.sub(r"[\d.,]+", "#", str(e.get("text", "")))[:60]
            errs[k] = errs.get(k, 0) + 1
    rep["errors_recent"] = errs
    rep["health"] = _health(at, market, evs)
    rep["health"]["improve"] = _improve_health()
    return rep


def _improve_health() -> list:
    """🛠️ 최근 개선 작업 상태·실패 이유 (Claude 가 원인 보려고) — 긴 문자열(키·토큰처럼 보이는 것)·숫자 금액은 가림"""
    try:
        from . import improve as im
        out = []
        for r in sorted(im._load(), key=lambda r: r.get("time") or "")[-6:]:
            why = ""
            if r.get("status") in ("failed", "blocked", "conflict"):
                why = re.sub(r"[A-Za-z0-9_\-]{24,}", "…", str(r.get("summary") or ""))
                why = re.sub(r"\d{1,3}(,\d{3})+원?", "#", why)[-240:]
            bad = [str(c.get("name", ""))[:40] + ": " + re.sub(r"[A-Za-z0-9_\-]{24,}", "…", str(c.get("detail", "")))[-160:]
                   for c in r.get("checks") or [] if not c.get("ok")]   # ❌ 어떤 검사에서 막혔는지 (요약보다 이게 원인)
            out.append({"t": (r.get("time") or "")[:16], "status": r.get("status"), "tries": r.get("tries"), "why": why, "failed_checks": bad[:3]})
        return out
    except Exception as e:
        return [{"err": type(e).__name__}]


def _health(at, market: str, evs: list) -> dict:
    """🩺 왜 안 사는지 원인 찾기용 (횟수·시각·상태만 · 종목·금액 없음)"""
    out: dict = {}
    try:
        with at.in_market(market):
            s = at.state()
            pf = s.get("preflight") or {}
            out["preflight"] = {"day": pf.get("day"), "at": pf.get("at"), "closed": pf.get("closed"), "ok": pf.get("ok"),
                                "fails": [x.get("name") for x in pf.get("checks") or [] if x.get("critical") and not x.get("ok")]}
            out["halted_today"] = str(s.get("halted_today") or "")[:120]
            out["state_day"] = s.get("day")
            from . import picker
            out["base_ready"] = bool(picker.base_ready(market))
        out["diag"] = dict(at._diag.get(market) or {})
        out["lap"] = dict(at._lap.get(market) or {})
    except Exception as e:
        out["err"] = type(e).__name__
    kinds: dict = {}
    for e in evs[-300:]:
        kinds[e.get("kind", "?")] = kinds.get(e.get("kind", "?"), 0) + 1
    out["event_kinds"] = kinds
    out["status_events"] = [f"{str(e.get('t', ''))[5:16]} {e.get('kind')}: {str(e.get('text', ''))[:100]}"
                            for e in evs if e.get("kind") in ("휴장", "실데이터", "정지", "복구", "설정")][-8:]
    return out


def _clean(rep: dict) -> dict:
    """마지막 검사: 금액처럼 보이는 글자가 섞인 값은 지움 (숫자 % 값은 그대로)"""
    def walk(x):
        if isinstance(x, dict):
            return {k: walk(v) for k, v in x.items() if not re.search(r"krw|cash|qty|price|_px|amount|balance|account|token|key", str(k), re.I)}
        if isinstance(x, list):
            return [walk(v) for v in x]
        if isinstance(x, str) and MONEY_RE.search(x):
            return MONEY_RE.sub("·", x)
        return x
    return walk(rep)


def write_coin() -> str:
    """🪙 코인 가상 매매 요약 (% 만) → reports/perf_COIN.json"""
    from . import coin
    ov = coin.overview()
    d = coin.load()
    rep = {"market": "COIN", "generated": datetime.now(KST).strftime("%Y-%m-%d %H:%M KST"), "paper_only": True,
           "strats": [{k: r.get(k) for k in ("id", "name", "rule", "n", "avg", "avg_ev", "win", "front", "back", "sum", "edge", "held")} for r in ov["rows"]]}
    by_why: dict = {}
    for v in d["strats"].values():
        for t in v["trades"][-300:]:
            by_why.setdefault(t.get("why", "?"), []).append(float(t["ret"]))
    rep["by_exit"] = {k: {"n": len(x), "avg": _avg(x)} for k, x in by_why.items()}
    try:   # 💰 실전 (% 만 · 코인 이름·금액 없음)
        from . import coinlive
        rep["live"] = coinlive.pct_summary()
    except Exception:
        rep["live"] = {}
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    f = REPORT_DIR / "perf_COIN.json"
    f.write_text(json.dumps(_clean(rep), ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return str(f)


def write(market: str) -> str:
    rep = _clean(build(market))
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    f = REPORT_DIR / f"perf_{market}.json"
    f.write_text(json.dumps(rep, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return str(f)
