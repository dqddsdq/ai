"""📚 과거 시장 표본 — 기대 수익 계산에 '우리 거래' 말고 시장 전체의 과거 급등까지 넣기 (토스 1분봉만 · 주문 안 함).

- 만드는 법: 거래 많은 150종목의 최근 과거 급등일(일봉 상승률·거래량 기준) → 1분봉에서 실전과 같은 진입 시점(기준을 처음 넘은 봉)에 샀다고 보고
  → **지금 실전 매도 규칙**(손절·나눠 팔기·익절·고점 대비 하락·시간 손절·마감 정리)으로 팔았을 때 수익(수수료·세금·불리한 체결 포함)
- 기대 수익 계산(tradelearn.estimate)에 가중치 HIST_W(0.3)로 들어감 — 우리 실제 거래는 1 (시뮬레이션이라 덜 믿음)
- 진입 필터(반등 확인·고점 추격 등)는 재현 못 함 → 참고용 무게만 · 실전 자격·검증엔 안 씀
- 매일 장 끝나고 복기 뒤 뒤에서 (1분봉은 받아 둔 것 다시 씀) · 최근 MAX_KEEP 건 보관
기록: _cache/hist_samples_{US|KR}.json
"""

from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

from . import store
from .agents import COMPANY_DIR

KST = timezone(timedelta(hours=9))
HIST_W = 0.3
MAX_KEEP = 600
PER_RUN = 120
RULE_KEYS = ("stop_loss_pct", "partial_tp_pct", "partial_tp_ratio", "take_profit_pct", "trail_pct", "trail_wide_after_pct", "trail_wide_pct",
             "time_stop_min", "time_stop_up_pct", "limit_slip_pct")
_running = threading.Event()


def _file(m: str):
    return COMPANY_DIR / "_cache" / f"hist_samples_{m}.json"


def load(m: str) -> list[dict]:
    return list(store.load(_file(m), lambda: {}).get("rows") or [])


def build(c: dict, market: str, signal_surge, log=print, want: int = PER_RUN) -> str:
    """과거 급등일 표본 더하기 (이미 있는 날·종목은 건너뜀) · 요약 한 줄"""
    if _running.is_set():
        return ""
    _running.set()
    try:
        from . import arena_replay
        from . import backtest as bt
        from . import tradelearn as tl
        d = store.load(_file(market), lambda: {})
        rules = {k: c.get(k) for k in RULE_KEYS}
        rows = list(d.get("rows") or []) if d.get("rules") == rules else []   # 매도 규칙이 바뀌면 새 규칙으로 다시 만듦
        have = {f"{r['day']}:{r['sym']}:m" for r in rows}
        evs = arena_replay._market_events(c, market, have, want, log)
        cost = tl.rt_cost(c, market)
        added = 0
        for e in evs:
            before, after = e["_bars"]
            if len(after) < 5:
                continue
            path = [b for b in after if "t" in b]
            try:
                r = bt._sim_surge(path, float(before[-1]["c"]), {}, c, signal_surge, market)
            except Exception:
                r = None
            if r is None:
                continue
            mins = None
            try:
                from . import picker
                mins = picker.session_minutes(market, bt._ts(before[-1]["t"]))
            except Exception:
                pass
            rows.append({"day": e["day"], "sym": e["sym"], "pnl_pct": round(r - cost, 3),
                         "features": {"mkt": market, "style": "surge", "change": e.get("change"), "ratio": e.get("ratio"),
                                      "pre": False, "minute": mins}})
            added += 1
        rows = sorted(rows, key=lambda r: r["day"])[-MAX_KEEP:]
        store.save(_file(market), {"rows": rows, "t": datetime.now(KST).strftime("%Y-%m-%d %H:%M"), "rules": rules})
        if not added:
            return ""
        avg = sum(r["pnl_pct"] for r in rows) / len(rows)
        msg = f"📚 과거 시장 표본 +{added}건 (모두 {len(rows)}건 · 지금 매도 규칙으로 평균 {avg:+.2f}%) → 기대 수익 계산에 가중치 {HIST_W:g} 로"
        log(msg)
        return msg
    finally:
        _running.clear()


def start(c: dict, market: str, signal_surge, log=print) -> None:
    def go():
        from . import autotrade as at
        try:
            with at.in_market(market):
                build(at.config(), market, signal_surge, log)
        except Exception as e:
            log(f"📚 과거 시장 표본 오류: {type(e).__name__}: {e}")
    threading.Thread(target=go, daemon=True, name=f"hist-{market}").start()
