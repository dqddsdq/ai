"""🧪 그림자 가상 매매 — 여러 규칙 조합을 실전과 동시에 가상으로 돌려 보고, 확실히 나은 조합을 실전 규칙으로 자동 교체.

- 조합: '현재'(지금 실전 규칙) + 백테스트 상위 조합 + 격자 주변 조합 → 설정 shadow_count 개 (기본 60, 최대 1000)
- 조합이 많으면 한 바퀴 STEP_BUDGET_SEC 안에서만 돌아가며 처리 · 파일 저장은 SAVE_EVERY_SEC 마다 (매매 루프 안 느려지게)
- 실전 엔진이 매 바퀴 찾은 후보·시세를 그대로 받아서 모든 조합이 공유 (추가 조회는 보유 종목 시세 한 번에 묶어서만, AI 호출 없음)
- 체결은 실전 가상 매매와 같게: 0.1% 불리한 체결·수수료·세금·손해 본 종목 재진입 금지·공시 악재 제외
- 교체 조건 (조합이 많아 운으로 1등이 나오는 걸 막으려고 강화):
  조합별 끝난 거래 20건 이상 → 앞쪽 70% 거래로 '현재'보다 나은 조합 1개만 고르고 →
  뒤쪽 30% 거래(최근)에서도 같은 기간 '현재'·실전 기록보다 수수료 뺀 평균 수익이 높고 플러스일 때만 실전 규칙 교체
- 정리: 20건 이상 쌓인 조합 중 하위 25% 는 빼고 새 조합으로 채워 20개 안팎 유지 (매일 복기 뒤)
- '현재' 조합 거래만 '비슷한 거래' 표본에 가중치 0.5 로 들어감 (tradelearn.estimate)
- 30% 초과 급등 검증 조합(HOT)은 별도 보관 · 교체·정리 대상 아님
- 급락 검증 조합(FLASH: 급락청산·급락반등)도 별도 보관 · 교체·정리 대상 아님 · 20건마다 텔레그램 보고
- 💰 100만 원 가상 계좌: '현재' 조합 손익을 누적(규칙 바뀌어도 이어짐) · 확정 +10% 넘으면 텔레그램 알림만 (실전 자동 전환 없음)
기록: _cache/shadow_US.json / shadow_KR.json
"""

from __future__ import annotations

import hashlib
import json
import random
import statistics as st
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

from . import store
from . import extras
from . import tradelearn as tl
from .agents import COMPANY_DIR

KST = timezone(timedelta(hours=9))
VIRTUAL = 1_000_000
TUNE_KEYS = ["stop_loss_pct", "partial_tp_pct", "take_profit_pct", "trail_pct", "trail_wide_after_pct", "trail_wide_pct",
             "surge_min_change_pct", "surge_max_change_pct", "surge_volume_ratio", "pre_volume_ratio", "swing_stop_pct",
             "swing_trail_pct", "news_unknown_ratio", "swing_trail_vol", "time_stop_min", "surge_min_change_regular", "surge_buy_cutoff_min"]
GRID = {"stop_loss_pct": [2, 2.5, 3, 4, 5], "partial_tp_pct": [0, 2, 3, 4, 5, 6, 8], "take_profit_pct": [1.5, 2, 3, 4, 6, 8, 10, 15, 20],
        "trail_pct": [3, 4, 5, 6], "trail_wide_after_pct": [8, 10, 15], "trail_wide_pct": [5, 6, 8],
        "surge_min_change_pct": [5, 7, 10, 15], "surge_max_change_pct": [15, 20, 25, 30, 40], "surge_volume_ratio": [2, 3, 5, 8],
        "pre_volume_ratio": [0.1, 0.2, 0.4], "swing_stop_pct": [4, 6, 8], "swing_trail_pct": [5, 8, 12],
        "news_unknown_ratio": [1, 0.5, 0.25], "time_stop_min": [0, 10, 15, 20], "surge_min_change_regular": [8, 12, 16, 20],
        "surge_buy_cutoff_min": [0, 90, 150, 180, 240]}
LABEL = {"stop_loss_pct": "손절", "partial_tp_pct": "나눠팔기", "take_profit_pct": "전부익절", "trail_pct": "고점대비",
         "trail_wide_after_pct": "넓힘기준", "trail_wide_pct": "넓은고점대비", "surge_min_change_pct": "급등최소",
         "surge_max_change_pct": "급등최대", "surge_volume_ratio": "거래량배수", "pre_volume_ratio": "프리장거래량",
         "swing_stop_pct": "스윙손절", "swing_trail_pct": "스윙고점대비", "news_unknown_ratio": "이유모를때금액",
         "swing_trail_vol": "스윙변동성기준", "time_stop_min": "시간손절(분)", "surge_min_change_regular": "정규장급등최소",
         "surge_buy_cutoff_min": "급등매수마감(분)"}
N_VARIANTS = 60        # 일반 조합 목표 개수 기본값 (설정 shadow_count 가 있으면 그 값)
N_MAX = 80             # 기본 목표일 때 이보다 많으면 거래 적은 조합부터 정리
N_HARD_MAX = 1000      # shadow_count 최대
STEP_BUDGET_SEC = 1.5  # 한 바퀴에 일반 조합 처리에 쓸 최대 시간 (넘으면 다음 바퀴에 이어서 · 매매 루프 안 느려지게)
SAVE_EVERY_SEC = 180   # 조합이 많을 때 파일 저장 간격 (메모리엔 바로 반영 · 30MB+ 라 1분마다 쓰면 하루 20GB · 끌 때는 flush 로 다 씀)
_last_save: dict = {}
PROMOTE_N = 20         # 교체 후보가 되려면 끝난 거래 최소 건수
HOLDOUT = 0.3          # 뒤쪽(최근) 검증 비율
CMP_MIN = 5            # 같은 기간 비교 대상('현재'·실전) 최소 건수
PRUNE_N = 20           # 이 건수 이상 쌓인 조합끼리 하위 PRUNE_FRAC 정리
PRUNE_FRAC = 0.25
_lock = threading.RLock()
# 🚀 30% 넘게 오른 급등주 검증용 (실전 상한 surge_max_change_pct 는 그대로 · 자동 교체 대상 아님 · 따로 보관)
HOT = [{"key": "A", "name": "급등A 30~50%·손절4%", "lo": 30, "hi": 50, "params": {"stop_loss_pct": 4}},
       {"key": "B", "name": "급등B 30~50%·손절6%", "lo": 30, "hi": 50, "params": {"stop_loss_pct": 6}},
       {"key": "C", "name": "급등C 50%초과·손절6%", "lo": 50, "hi": None, "params": {"stop_loss_pct": 6}}]
HOT_REPORT_EVERY = 20   # 조합마다 이 건수 쌓일 때마다 텔레그램 보고
# 📉 급락 신호 검증용 (가상 전용 · 자동 교체 대상 아님 · 따로 보관 · 실전 매수 조건 안 바꿈)
FLASH = [{"key": "FX", "name": "급락청산 (현재 규칙+급락 매도)", "origin": "거래량 급감·1분 -2% 급락 시 매도"},
         {"key": "FR", "name": "급락반등 진입", "origin": "1~3분 -5%·거래량 3배 뒤 반등 진입 · 손절은 급락 저점 아래"},
         {"key": "VE", "name": "거래량 증가 초기 진입 (2호)", "origin": "1분봉 거래량 급증 시작·상승 3% 이하·VWAP 위 (정점 후 감소 제외) · 매도는 현재 규칙"},
         {"key": "VW", "name": "거래량 감소+VWAP 아래 매도", "origin": "'현재'와 같이 삼 · 현재 규칙+최근 3봉 거래량 60%↓·VWAP 아래면 매도"},
         {"key": "OB", "name": "호가 약화 매도", "origin": "'현재'와 같이 삼 · 현재 규칙+매수/매도 잔량 0.5↓(산 직후의 60%↓)면 매도"},
         {"key": "PB", "name": "눌림 반등 진입 (1호 비교)", "origin": "거래대금 큰 상승 추세 종목이 20일선 근처까지 눌린 뒤 전일 고가 돌파 시 진입 · 과열·고점 근처·급등 제외 · 매도는 현재 스윙 규칙"},
         {"key": "ST", "name": "정체 조기 청산", "origin": "'현재'와 같이 삼 · 현재 규칙+산 뒤 10분 안에 +0.3% 못 가면 매도"}]
EXIT_KEYS = ("FX", "VW", "OB", "ST")   # '현재' 단타 진입을 따라 사서 매도 시점만 비교하는 조합
STALL_MIN, STALL_TP_PCT = 10, 0.3     # 정체 조기 청산: 산 뒤 N분 안에 최고가가 +X% 못 가면 매도 (가상 전용)
STALL_CAND_N, STALL_CAND_EDGE = 20, 0.3   # 짝 비교 이만큼 쌓이고 평균이 이만큼(%p) 나으면 '적용 후보' (자동 적용 안 함)
VE_MAX_SYMS = 30              # 거래량 초기 진입: 한 바퀴에 1분봉 볼 후보 수
FLASH_REPORT_EVERY = 20
FLASH_WINDOWS = (5, 15, 30)   # 신호 뒤 최고/최저 기록 구간(분)
FLASH_MAX_SYMS = 10_000       # 한 바퀴에 반등을 살펴볼 종목 수 (제한 없음 · 조회 속도는 toss.py 가 지킴)
REB_TP_PCT, REB_TRAIL_PCT, REB_MAX_MIN = 3.0, 2.0, 30   # 반등 진입 익절·고점 대비·최대 보유(분)
_bars_cache: dict = {}


def _file(m: str):
    return COMPANY_DIR / "_cache" / f"shadow_{m}.json"


def _load(m: str) -> dict:
    d = store.load(_file(m))
    d.setdefault("variants", []); d.setdefault("promotions", []); d.setdefault("base_hash", "")
    d.setdefault("seq", 0); d.setdefault("pruned", [])
    if not isinstance(d.get("retired"), list):
        d["retired"] = []
    if not isinstance(d.get("hot"), list):
        d["hot"] = []
    have = {v.get("key") for v in d["hot"]}
    for h in HOT:   # 급등 검증 조합은 실전 규칙이 바뀌어도 기록 유지
        if h["key"] not in have:
            v = _new_variant(h["name"], dict(h["params"]), "30% 초과 급등 검증")
            v.update(key=h["key"], reported=0)
            d["hot"].append(v)
    a = d.get("acct")
    if not isinstance(a, dict) or not a.get("start"):   # 💰 실전 규칙('현재') 따라가는 100만 원 가상 계좌
        d["acct"] = {"start": _now(), "base": VIRTUAL, "realized": 0.0, "unreal": 0.0, "n": 0, "alerted": False, "t": ""}
    if not isinstance(d.get("flash"), list):
        d["flash"] = []
    have = {v.get("key") for v in d["flash"]}
    for h in FLASH:   # 급락 검증 조합도 따로 보관
        if h["key"] not in have:
            v = _new_variant(h["name"], {}, h["origin"])
            v.update(key=h["key"], reported=0, signals=[], copied={}, seen={})
            d["flash"].append(v)
    return d


def _target(c: dict) -> int:
    """일반 조합 목표 개수 (설정 shadow_count, 2~1000)"""
    try:
        n = int(c.get("shadow_count", N_VARIANTS))
    except (TypeError, ValueError):
        n = N_VARIANTS
    return max(2, min(N_HARD_MAX, n))


def _cap_n(c: dict) -> int:
    """이보다 많으면 거래 적은 조합부터 정리"""
    return _target(c) + (N_MAX - N_VARIANTS)


def _save(m: str, d: dict, force: bool = True) -> None:
    n = len(d["variants"])
    if not force and n > N_MAX and time.time() - _last_save.get(m, 0) < SAVE_EVERY_SEC:
        return   # 조합이 많으면 파일 쓰기는 가끔만 (store 메모리엔 이미 반영됨)
    _last_save[m] = time.time()
    keep = max(100, min(3000, 180_000 // max(1, n)))   # 조합이 많으면 일반 조합 거래 기록을 줄여 파일 크기 제한
    for v in d.get("flash", []):
        v["signals"] = v.get("signals", [])[-300:]
    for v in d["variants"] + d.get("hot", []) + d.get("flash", []):
        v["trades"] = v["trades"][-(3000 if _is_base(v) or v.get("key") else keep):]
    d["promotions"] = d["promotions"][-50:]
    d["retired"] = d["retired"][-max(300, n * 2):]
    d["pruned"] = d["pruned"][-30:]
    store.save(_file(m), d)


def flush() -> None:
    """앱 다시 켜기 전: 가끔만 쓰던 그림자 매매 기록을 지금 디스크에 씀"""
    with _lock:
        for m in list(_last_save):
            _save(m, _load(m), force=True)


def _now() -> str:
    return datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S")


def base_params(c: dict) -> dict:
    return {k: c[k] for k in TUNE_KEYS if k in c}


def _hash(p: dict) -> str:
    return hashlib.md5(json.dumps(p, sort_keys=True).encode()).hexdigest()[:10]


def _full(p: dict, c: dict) -> dict:
    """비교용: 조합에 없는 값은 실전 값으로 채움 (예전 조합 호환)"""
    return {k: p.get(k, c.get(k)) for k in TUNE_KEYS if k in p or k in c}


_ph_cache: dict = {}


def _phash(p: dict, c: dict) -> str:
    """조합 지문 (⚡ 같은 조합·같은 실전 값이면 다시 계산 안 함)"""
    try:
        key = (tuple(sorted(p.items())), tuple(c.get(k) for k in TUNE_KEYS))
        hit = _ph_cache.get(key)
        if hit is not None:
            return hit
    except TypeError:   # 목록 같은 값이 섞이면 그냥 계산
        key = None
    h = _phash_calc(p, c)
    if key is not None:
        if len(_ph_cache) > 5000:
            _ph_cache.clear()
        _ph_cache[key] = h
    return h


def _phash_calc(p: dict, c: dict) -> str:
    f = _full(p, c)
    if not f.get("swing_trail_vol"):   # 꺼짐(기본)은 예전 조합과 같은 값으로 (기존 기록·정리 목록 유지)
        f.pop("swing_trail_vol", None)
    return _hash({k: float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else v for k, v in f.items()})


def _caps(c: dict) -> dict:
    """조합이 넘으면 안 되는 범위: 손절은 자동 범위 안, 급등 최대는 실전 상한 이하 (후보가 실전 상한까지만 오니까)"""
    return {"stop_loss_pct": (float(c.get("stop_min", 2)), float(c.get("stop_max", 6))),
            "surge_max_change_pct": (0.0, float(c.get("surge_max_change_pct", 40)))}


def _clean(p: dict, c: dict) -> dict | None:
    """범위 안으로 자르고, 말이 안 되는 조합(최대≤최소+3, 전부익절≤나눠팔기)은 버림"""
    q = dict(p)
    for k, (lo, hi) in _caps(c).items():
        if k in q and q[k] is not None:
            q[k] = lo if q[k] < lo else hi if q[k] > hi else q[k]
    if q.get("surge_max_change_pct") is not None and q.get("surge_min_change_pct") is not None \
            and q["surge_max_change_pct"] < q["surge_min_change_pct"] + 3:
        return None
    if q.get("partial_tp_pct") and q.get("take_profit_pct") and q["take_profit_pct"] <= q["partial_tp_pct"]:
        return None
    return q


def _neighbor(p: dict, rnd: random.Random, n_changes: int, c: dict) -> dict | None:
    q = dict(p)
    caps = _caps(c)
    for k in rnd.sample([k for k in TUNE_KEYS if k in GRID], n_changes):
        lo, hi = caps.get(k, (-1e18, 1e18))
        opts = [o for o in GRID[k] if lo <= o <= hi] or GRID[k][:1]
        cur = q.get(k, opts[len(opts) // 2])
        idx = min(range(len(opts)), key=lambda i: abs(opts[i] - cur))
        q[k] = opts[max(0, min(len(opts) - 1, idx + rnd.choice([-1, 1])))]
    return _clean(q, c)


def _diff(p: dict, base: dict) -> str:
    ch = [f"{LABEL[k]} {base.get(k)}→{p[k]}" for k in TUNE_KEYS if k in p and p[k] != base.get(k)]
    return ", ".join(ch) or "지금 실전 규칙 그대로"


def _new_variant(name: str, params: dict, origin: str) -> dict:
    return {"id": uuid.uuid4().hex[:6], "name": name, "params": params, "origin": origin, "created": _now(),
            "cash": VIRTUAL, "pos": {}, "trades": [], "day": "", "buys_today": 0}


def _ret(t: dict) -> float:
    """한 거래 전체 수익률(수수료·세금·미끄러짐 뺀 값). 예전 기록은 마지막 매도 수익률"""
    return float(t.get("trade_pct", t.get("pnl_pct", 0)))


def _fin(v: dict) -> list[dict]:
    return [t for t in v.get("trades", []) if t.get("final")]


def _avg(ts: list[dict]) -> float:
    return st.fmean(_ret(t) for t in ts) if ts else 0.0


def _is_base(v: dict) -> bool:
    return v.get("name") == "현재"


def _fill(d: dict, c: dict, market: str, target: int | None = None) -> int:
    """조합을 target 개까지 채움: 백테스트 상위 조합 먼저, 그다음 격자 주변 조합 (예전에 뺀 조합은 다시 안 넣음)"""
    target = target or _target(c)
    base = base_params(c)
    have = {_phash(v["params"], c) for v in d["variants"]} | set(d["retired"])
    added = 0
    try:
        from . import backtest as bt
        sds = bt.seeds(market)   # 파일만 읽음 (조회 없음)
    except Exception:
        sds = []
    for sd in sds:
        if len(d["variants"]) >= target:
            break
        p = _clean({**base, **{k: v for k, v in sd.items() if k in TUNE_KEYS}}, c)
        if p and _phash(p, c) not in have:
            d["seq"] += 1
            d["variants"].append(_new_variant(f"백테스트{d['seq']}", p, "백테스트 추천"))
            have.add(_phash(p, c)); added += 1
    rnd = random.Random(_hash(base) + market + str(d["seq"]))
    tries = 0
    limit = max(400, target * 6)   # 목표가 크면 시도도 늘림 (1개 → 2개 → 3개 값 바꾼 조합 순)
    while len(d["variants"]) < target and tries < limit:
        tries += 1
        p = _neighbor(base, rnd, 1 if tries <= 80 else 2 if tries <= 80 + target * 2 else 3, c)
        if p and _phash(p, c) not in have:
            d["seq"] += 1
            d["variants"].append(_new_variant(f"실험{d['seq']}", p, "격자 주변 조합"))
            have.add(_phash(p, c)); added += 1
    return added


def ensure(c: dict, market: str, seeds: list[dict] | None = None, force: bool = False) -> dict:
    """조합 준비: 없거나 force 면 새로 · 실전 규칙이 바뀌면 기존 조합 기록은 유지하고 '현재'만 새 기준으로 · 모자라면 채움"""
    base = base_params(c)
    bh = _phash(base, c)
    with _lock:
        d = _load(market)
        changed = False
        if force or not d["variants"]:
            d["variants"], d["retired"] = [_new_variant("현재", base, "현재 실전 규칙")], []
            nb = {**base, "news_unknown_ratio": 0.5 if float(base.get("news_unknown_ratio", 1)) >= 1 else 1}   # 📰 공시 반영 비교용
            d["variants"].append(_new_variant("공시비교", nb, "이유 모르는 급등 금액 비교"))
            changed = True
        elif d["base_hash"] != bh:
            for v in d["variants"]:
                if _is_base(v):   # 예전 실전 규칙도 하나의 조합으로 계속 검증
                    v["name"], v["origin"] = f"이전실전{v['id'][:3]}", "예전 실전 규칙"
            same = next((v for v in d["variants"] if _phash(v["params"], c) == bh), None)
            if same:   # 새 실전 규칙과 같은 조합이 있으면 그 기록을 '현재'로 이어 씀
                same["name"], same["origin"], same["params"] = "현재", "현재 실전 규칙", dict(base)
                d["variants"].remove(same); d["variants"].insert(0, same)
            else:
                d["variants"].insert(0, _new_variant("현재", base, "현재 실전 규칙"))
            changed = True
        # 📈 스윙 고점 대비: 변동성 자동 ↔ 일괄 기준 비교 조합 (실전과 반대 설정 · 정리된 적 있으면 다시 안 넣음)
        vb = {**base, "swing_trail_vol": not bool(base.get("swing_trail_vol"))}
        vh = _phash(vb, c)
        if vh not in {_phash(v["params"], c) for v in d["variants"]} | set(d["retired"]):
            d["variants"].append(_new_variant("변동성비교", vb, "스윙 고점 대비: 종목 변동성 자동(3~8%) vs 일괄 기준"))
            changed = True
        # 💰 이긴 거래 더 크게: +5% 넘으면 고점 대비 기준을 넓혀 더 들고 가기 (실전과 비교 · 나으면 자동 교체)
        have_ = {_phash(v["params"], c) for v in d["variants"]} | set(d["retired"])
        for nm, extra in (("넓은익절A", {"trail_wide_after_pct": 5, "trail_wide_pct": 6}),
                          ("넓은익절B", {"trail_pct": 4, "trail_wide_after_pct": 5, "trail_wide_pct": 8})):
            wb = _clean({**base, **extra}, c)
            if wb and _phash(wb, c) not in have_ and not any(v["name"] == nm for v in d["variants"]):
                d["variants"].append(_new_variant(nm, wb, "+5% 넘으면 고점 대비 기준 넓혀 더 들고 가기"))
                have_.add(_phash(wb, c)); changed = True
        if seeds:
            have = {_phash(v["params"], c) for v in d["variants"]}
            for sd in seeds[:6]:
                p = _clean({**base, **{k: v for k, v in sd.items() if k in TUNE_KEYS}}, c)
                if p and _phash(p, c) not in have:
                    d["seq"] += 1
                    d["variants"].append(_new_variant(f"백테스트{d['seq']}", p, "백테스트 추천"))
                    have.add(_phash(p, c)); changed = True
        fk = f"{bh}:{len(d['variants'])}:{len(d['retired'])}"
        fk += f":{_target(c)}"
        if len(d["variants"]) < _target(c) - 1 and d.get("fill_key") != fk:   # 같은 상태에서 채우기 실패를 매 바퀴 반복 안 함
            _fill(d, c, market)
            d["fill_key"] = f"{bh}:{len(d['variants'])}:{len(d['retired'])}:{_target(c)}"
            changed = True
        if len(d["variants"]) > _cap_n(c):
            _shrink(d, _cap_n(c)); changed = True
        if changed:
            d["base_hash"] = bh
            _save(market, d)
        return d


def _shrink(d: dict, cap: int, keep: list | None = None) -> None:
    """개수가 넘치면 거래가 가장 적은 조합부터 뺌 ('현재'·keep 은 유지)"""
    keep = keep or []
    while len(d["variants"]) > cap:
        rest = [v for v in d["variants"] if not _is_base(v) and v not in keep]
        if not rest:
            break
        d["variants"].remove(min(rest, key=lambda v: (len(_fin(v)), v.get("created", ""))))


def step(c: dict, market: str, cands: dict, quotes: dict, minutes, fx: float, exits_only: bool,
         signal_surge, signal_swing, market_open, daily_closes, session_day: str, hot: dict | None = None,
         pullback: list | None = None) -> None:
    """한 바퀴: 조합마다 자기 규칙으로 가상 매도·매수 (실전 엔진이 부름). hot = 30% 초과 급등 후보 (급등 검증 조합 전용)
    모든 조합이 같은 후보·같은 시세를 씀 → 조합이 늘어도 조회·AI 호출은 안 늘어남"""
    from . import toss
    hot = hot or {}
    d = ensure(c, market)
    need = ({s for v in d["variants"] + d["hot"] + d["flash"] for s in v["pos"]} | set(hot)) - set(quotes)
    if need:   # 보유 종목 시세는 모든 조합 것을 한 번에
        try:
            quotes = {**quotes, **toss.prices(sorted(need))}
        except toss.TossError:
            pass
    closes_cache: dict = {}   # 스윙 일봉도 종목마다 한 번만

    def _closes(sym):
        if sym not in closes_cache:
            try:
                closes_cache[sym] = daily_closes(sym)
            except Exception:
                closes_cache[sym] = None
        return closes_cache[sym]

    specs = {h["key"]: h for h in HOT}
    with _lock:
        d = _load(market)
        # '현재'·급등 검증은 매 바퀴, 나머지는 시간 제한 안에서 돌아가며 (다음 바퀴에 이어서)
        first = [v for v in d["variants"] if _is_base(v)] + d["hot"]
        rest = [v for v in d["variants"] if not _is_base(v)]
        k0 = int(d.get("rr", 0)) % len(rest) if rest else 0
        order = first + rest[k0:] + rest[:k0]
        t0, done = time.monotonic(), 0
        for v in order:
            if done >= len(first) and time.monotonic() - t0 > STEP_BUDGET_SEC:
                break
            done += 1
            vc = {**c, **v["params"]}
            v_cands = cands
            if v.get("key"):   # 급등 검증 조합: 자기 상승률 구간의 30% 초과 후보만
                h = specs.get(v["key"])
                if not h:
                    continue
                v_cands = {s: cd for s, cd in hot.items()
                           if (cd["features"].get("change") or 0) > h["lo"] and (h["hi"] is None or cd["features"]["change"] <= h["hi"])}
            if v["day"] != session_day:
                v["day"], v["buys_today"] = session_day, 0
                for p in v["pos"].values():   # 단타 최고가는 날마다 새로 (스윙은 유지)
                    if p["style"] != "swing":
                        p["high"] = p["avg"]
            f = 1 if market == "KR" else fx
            # 매도
            for sym in list(v["pos"]):
                p = v["pos"][sym]
                q = quotes.get(sym)
                if not q:
                    continue
                price = q["price"]
                p["high"] = max(p["high"], price)
                if p["style"] == "swing":
                    closes = _closes(sym)
                    if closes is None:
                        continue
                    days = (datetime.now(KST).date() - datetime.strptime(p["buy_day"], "%Y-%m-%d").date()).days
                    side, why = signal_swing(closes, price, p["qty"], p["avg"], p["high"], days, vc)
                else:
                    side, why = signal_surge(price, p["qty"], p["avg"], p["high"], minutes, False, vc, partial_done=p.get("partial", False))
                    if side == "HOLD" and not p.get("partial") and p.get("ets"):   # ⏱️ 실전과 같은 시간 손절
                        from .autotrade import time_stop
                        tw = time_stop(p["ets"], p["avg"], p["high"], price, vc)
                        if tw:
                            side, why = "SELL", tw
                if side not in ("SELL", "SELL_PART") or not market_open(sym, "SELL"):
                    continue
                qty = p["qty"] if side == "SELL" else max(1, int(p["qty"] * vc["partial_tp_ratio"]))
                if side == "SELL_PART" and qty >= p["qty"]:
                    p["partial"] = True
                    continue
                lim = price * (1 - vc["limit_slip_pct"] / 100) if p["style"] == "surge" else price
                px = tl.fill_px(extras.slip_cfg(vc, spread=(extras._mem.get(("spr", sym)) or (0, None))[1]), price, "SELL", lim)   # 실전 가상 매매와 같은 체결 + 스프레드
                sc, bc = tl.side_cost(vc, market, "SELL") / 100, tl.side_cost(vc, market, "BUY") / 100   # 수수료·세금 포함
                got = qty * px * f * (1 - sc)
                v["cash"] += got
                net = px * (1 - sc) / (p["avg"] * (1 + bc)) - 1
                rec = {"t": _now(), "sym": sym, "style": p["style"], "qty": qty, "pnl_pct": round(net * 100, 2),
                       "pnl_krw": round(net * p["avg"] * (1 + bc) * qty * f), "why": why[:60], "final": side == "SELL", "fit": p.get("fit", True)}
                if _is_base(v):   # 💰 누적 계좌: '현재' 조합의 확정 손익만 쌓음 (규칙이 바뀌어도 이어짐)
                    d["acct"]["realized"] = float(d["acct"].get("realized", 0)) + rec["pnl_krw"]
                    if side == "SELL":
                        d["acct"]["n"] = int(d["acct"].get("n", 0)) + 1
                if side == "SELL":
                    if p.get("cost0"):   # 나눠 판 것까지 합친 거래 전체 수익률
                        rec["trade_pct"] = round(((p.get("got", 0) + got) / p["cost0"] - 1) * 100, 2)
                    if p.get("ft"):
                        rec["features"], rec["day"] = p["ft"], p.get("sday", "")
                    if p.get("bmin") is not None:   # 산 시각(장 시작 후 분) · 구간별 보고용
                        rec["minute"] = p["bmin"]
                    v["trades"].append(rec)
                    v["pos"].pop(sym)
                    if _ret(rec) < 0 and c.get("no_rebuy_after_loss", True):   # 실전과 같게: 손해 본 종목 재진입 금지 (단타 그날 · 스윙 N일)
                        if not isinstance(v.get("no_rebuy"), dict):   # 기록 없거나 깨졌으면 새로
                            v["no_rebuy"] = {}
                        v["no_rebuy"][sym] = session_day if p["style"] != "swing" else \
                            (datetime.now(KST) + timedelta(days=int(c.get("no_rebuy_swing_days", 3)))).strftime("%Y-%m-%d")
                else:
                    v["trades"].append(rec)
                    p["qty"] -= qty; p["partial"] = True; p["got"] = p.get("got", 0) + got
            if exits_only:
                continue
            # 매수: 실전과 같은 후보, 기대 수익률 순, 이 조합의 진입 기준으로 거름
            per_pos = VIRTUAL / max(1, int(c["pick_count"]))
            for sym, cd in sorted(v_cands.items(), key=lambda kv: -kv[1]["est"]["ev"]):
                if str((v.get("no_rebuy") or {}).get(sym) or "") >= session_day:
                    continue
                if sym in v["pos"]:   # 🧪 가상이라 보유 종목 수·하루 매수 횟수 제한 없음
                    continue
                q = quotes.get(sym)
                if not q or minutes is None:   # 장이 열려 있을 때만 (시세가 실제 값이어야 해서)
                    continue
                ft = cd.get("features") or {}
                nw = cd.get("news") or {}
                if nw.get("pending") or (nw.get("ok") and nw.get("bad")):   # 📰 확인 중이거나 악재 공시면 모든 조합이 안 삼 (실전과 같게)
                    continue
                n_ratio = float(vc.get("news_unknown_ratio", 1)) if nw.get("ok") and not nw.get("items") else 1.0
                if cd["style"] == "surge":
                    if (ft.get("change") or 0) < vc["surge_min_change_pct"]:
                        continue
                    if not v.get("key") and (ft.get("change") or 0) > vc["surge_max_change_pct"]:   # 이 조합의 급등 최대 (실전 상한 이하만)
                        continue
                    need_ratio = vc["pre_volume_ratio"] if ft.get("pre") else vc["surge_volume_ratio"]
                    if (ft.get("ratio") or 0) < need_ratio:
                        continue
                    if minutes is not None and minutes >= 0 and not ft.get("pre"):   # 실전과 같게: 정규장 기준·늦은 시간 금지
                        if (ft.get("change") or 0) < float(vc.get("surge_min_change_regular") or 0):
                            continue
                        if vc.get("surge_buy_cutoff_min") and minutes > float(vc["surge_buy_cutoff_min"]):
                            continue
                lim = q["price"] * (1 + vc["limit_slip_pct"] / 100) if cd["style"] == "surge" else q["price"]
                px = tl.fill_px(extras.slip_cfg(vc, spread=cd.get("spread_pct")), q["price"], "BUY", lim)   # 호가 스프레드 반영
                fit = len(v["pos"]) < int(c["pick_count"]) and v["buys_today"] < int(c["max_orders_per_day"]) and (minutes or 0) <= 360
                qty = int(per_pos * n_ratio // (px * f))   # 🧪 가상 현금 부족 제한 없음 (종목당 금액은 모든 조합 같게 → 비교 공정)
                if qty < 1:
                    continue
                cost = qty * px * f * (1 + tl.side_cost(vc, market, "BUY") / 100)
                v["cash"] -= cost
                v["buys_today"] += 1
                v["pos"][sym] = {"qty": qty, "avg": px, "high": px, "style": cd["style"], "partial": False, "fit": fit, "ets": time.time(),
                                 "buy_day": datetime.now(KST).strftime("%Y-%m-%d"), "sday": session_day, "cost0": cost, "got": 0.0,
                                 "bmin": minutes,
                                 "ft": {**{k: ft.get(k) for k in ("change", "ratio", "pre", "r20", "rsi") if ft.get(k) is not None},
                                        "style": cd["style"], "mkt": market}}
        d["rr"] = (k0 + max(0, done - len(first))) % len(rest) if rest else 0
        msgs = _hot_reports(d, market)
        try:   # 💰 100만 원 가상 계좌 평가·알림 (오류가 나도 그림자 매매는 그대로)
            msgs += _acct_step(d, c, market, quotes, 1 if market == "KR" else fx)
        except Exception as e:
            print(f"🧪 가상 계좌 계산 오류: {type(e).__name__}: {e}")
        try:   # 📉 급락 신호 검증 (오류가 나도 기존 그림자 매매는 그대로)
            _flash_step(d, c, market, cands, hot, quotes, minutes, exits_only, signal_surge, market_open, session_day,
                        1 if market == "KR" else fx)
            msgs += _flash_reports(d, market)
        except Exception as e:
            print(f"🧪 급락 검증 오류: {type(e).__name__}: {e}")
        try:   # 🧪 눌림 반등 진입 검증 (오류가 나도 기존 그림자 매매는 그대로)
            _pb_step(d, c, market, cands, quotes, minutes, exits_only, signal_swing, market_open, _closes,
                     session_day, 1 if market == "KR" else fx, pullback or [])
        except Exception as e:
            print(f"🧪 눌림 반등 검증 오류: {type(e).__name__}: {e}")
        _save(market, d, force=bool(msgs))   # 알림 있으면 바로 저장 (보고 표시 중복 방지)
    if msgs:
        from . import notify
        for m in msgs:
            notify.send(m)


# ── 💰 100만 원 가상 계좌 (실전 규칙 '현재' 조합 누적 수익률) ──
ACCT_ALERT_PCT = 10.0    # 확정 누적 수익률이 이 이상이면 텔레그램 알림 (실전은 안 켬)
ACCT_REARM_PCT = 9.0     # 이 아래로 내려가면 다시 알림 가능 (오르내림 반복 알림 막기)


def _acct_view(a: dict) -> dict:
    base = float(a.get("base") or VIRTUAL)
    real, unreal = float(a.get("realized", 0)), float(a.get("unreal", 0))
    return {"start": a.get("start", ""), "base": round(base), "realized_krw": round(real), "unreal_krw": round(unreal),
            "equity": round(base + real + unreal), "realized_pct": round(real / base * 100, 2),
            "total_pct": round((real + unreal) / base * 100, 2), "n": int(a.get("n", 0)),
            "alert_pct": ACCT_ALERT_PCT, "alerted": bool(a.get("alerted")), "t": a.get("t", "")}


def _acct_step(d: dict, c: dict, market: str, quotes: dict, f: float) -> list[str]:
    """'현재' 보유 종목 평가손익 갱신 · 확정 누적 +10% 넘으면 한 번 알림 (실전 전환은 사장님이 화면에서 직접)"""
    a = d["acct"]
    base_v = next((v for v in d["variants"] if _is_base(v)), None)
    un = 0.0
    if base_v:
        sc, bc = tl.side_cost(c, market, "SELL") / 100, tl.side_cost(c, market, "BUY") / 100
        for sym, p in base_v["pos"].items():
            q = quotes.get(sym)
            px = q["price"] if q else p["avg"]
            un += p["qty"] * (px * (1 - sc) - p["avg"] * (1 + bc)) * f
    a["unreal"], a["t"] = round(un), _now()
    v = _acct_view(a)
    if v["realized_pct"] < ACCT_REARM_PCT:
        a["alerted"] = False
    if a.get("alerted") or v["realized_pct"] < ACCT_ALERT_PCT:
        return []
    a["alerted"] = True
    flag = '🇺🇸' if market == 'US' else '🇰🇷'
    return [f"{flag} [💰 그림자 100만 원 계좌] 확정 누적 수익률 {v['realized_pct']:+.2f}% 달성 (기준 {ACCT_ALERT_PCT:g}%)\n"
            f"시작 {v['start'][:10]} · 끝난 거래 {v['n']}건 · 확정 {v['realized_krw']:+,}원 · 보유 평가 포함 {v['total_pct']:+.2f}%\n"
            f"(실전 규칙 '현재' 조합 기준 · 수수료·세금·미끄러짐 뺀 값)\n"
            f"※ 실전은 자동으로 켜지지 않아요. 확인 후 화면에서 직접 켜 주세요."]


# ── 📉 급락 신호 검증 (가상 전용) ──
def _ep(t) -> float:
    try:
        return datetime.fromisoformat(str(t).replace("Z", "+00:00")).timestamp()
    except Exception:
        return 0.0


BARS_COOL_SEC = 60   # 호출 제한(429) 걸리면 가상 쪽 1분봉 조회를 이만큼 쉼 (실전 손절 확인 먼저)
_bars_cool = [0.0]


def _bars(sym: str, n: int = 40) -> list[dict]:
    """1분봉 (기존 chart.candles 재사용 · 45초 캐시 · 실패하면 빈 목록)"""
    k = (sym, n)
    hit = _bars_cache.get(k)
    if hit and time.time() - hit[0] < 45:
        return hit[1]
    if time.time() < _bars_cool[0]:   # 쉬는 중: 새로 안 부르고 예전 값(없으면 빈 목록)
        return hit[1] if hit else []
    try:
        from . import chart
        bs = chart.candles(sym, "1m", n)
    except Exception as e:
        bs = []
        if "너무 잦아요" in str(e):
            _bars_cool[0] = time.time() + BARS_COOL_SEC
    if len(_bars_cache) > 200:
        _bars_cache.clear()
    _bars_cache[k] = (time.time(), bs)
    return bs


def _done(sym: str) -> list[dict]:
    """다 끝난 1분봉만 (지금 만들어지는 봉 제외)"""
    bs = _bars(sym)
    if bs and time.time() - _ep(bs[-1]["t"]) < 60:
        bs = bs[:-1]
    return bs


def _slip(vc: dict) -> dict:
    """최소 0.1% 불리한 체결"""
    return {**vc, "sim_slip_pct": max(0.1, float(vc.get("sim_slip_pct", 0.1)))}


def _vsell(v: dict, sym: str, side: str, price: float, why: str, vc: dict, c: dict, market: str, f: float, session_day: str) -> None:
    """급락 검증 조합 가상 매도 (수수료·세금·0.1% 미끄러짐 반영, 실전 그림자와 같은 방식)"""
    p = v["pos"][sym]
    qty = p["qty"] if side == "SELL" else max(1, int(p["qty"] * vc["partial_tp_ratio"]))
    if side == "SELL_PART" and qty >= p["qty"]:
        p["partial"] = True
        return
    px = tl.fill_px(_slip(vc), price, "SELL")
    sc, bc = tl.side_cost(vc, market, "SELL") / 100, tl.side_cost(vc, market, "BUY") / 100
    got = qty * px * f * (1 - sc)
    v["cash"] += got
    net = px * (1 - sc) / (p["avg"] * (1 + bc)) - 1
    rec = {"t": _now(), "sym": sym, "style": p["style"], "qty": qty, "pnl_pct": round(net * 100, 2),
           "pnl_krw": round(net * p["avg"] * (1 + bc) * qty * f), "why": why[:60], "final": side == "SELL"}
    if side == "SELL":
        if p.get("cost0"):
            rec["trade_pct"] = round(((p.get("got", 0) + got) / p["cost0"] - 1) * 100, 2)
        v["trades"].append(rec)
        v["pos"].pop(sym)
        if _ret(rec) < 0 and c.get("no_rebuy_after_loss", True):   # 손해 본 종목 그날 재진입 금지
            if not isinstance(v.get("no_rebuy"), dict):
                v["no_rebuy"] = {}
            v["no_rebuy"][sym] = session_day
    else:
        v["trades"].append(rec)
        p["qty"] -= qty; p["partial"] = True; p["got"] = p.get("got", 0) + got


def _signal(v: dict, sym: str, kind: str, price: float, why: str) -> None:
    v.setdefault("signals", []).append({"t": _now(), "ts": time.time(), "sym": sym, "kind": kind, "px": price, "why": why[:60], "after": {}})


def _flash_track(vs: list[dict]) -> None:
    """신호 뒤 5·15·30분 최고/최저 채우기 (한 바퀴에 최대 6종목만 조회)"""
    now, fetched = time.time(), set()
    for v in vs:
        for s in v.get("signals", []):
            todo = [w for w in FLASH_WINDOWS if str(w) not in s["after"]]
            if not todo:
                continue
            el = now - s["ts"]
            if el > 3 * 3600:   # 너무 오래돼 1분봉으로 못 채움
                for w in todo:
                    s["after"][str(w)] = None
                continue
            ready = [w for w in todo if el >= w * 60 + 60]
            if not ready:
                continue
            fetched.add(s["sym"])
            bs = _bars(s["sym"], 200)
            for w in ready:
                seg = [b for b in bs if s["ts"] < _ep(b["t"]) + 60 and _ep(b["t"]) <= s["ts"] + w * 60]
                if not seg:
                    s["after"][str(w)] = None
                    continue
                hi, lo = max(b["h"] for b in seg), min(b["l"] for b in seg)
                s["after"][str(w)] = {"hi": hi, "lo": lo, "hi_pct": round((hi / s["px"] - 1) * 100, 2),
                                      "lo_pct": round((lo / s["px"] - 1) * 100, 2)}


def _flash_step(d: dict, c: dict, market: str, cands: dict, hot: dict, quotes: dict, minutes, exits_only: bool,
                signal_surge, market_open, session_day: str, f: float) -> None:
    """급락청산(FX): '현재' 조합이 산 단타를 똑같이 사서, 기존 매도 규칙 + 급락 매도 신호로 팜 → '현재'와 비교
    급락반등(FR): 최근 1시간 안에 본 급등 후보 중 급락 뒤 반등하는 종목을 가상으로 삼 (실전 매수 조건과 무관)"""
    from . import picker, toss
    fv = {v["key"]: v for v in d["flash"]}
    fx_v, fr_v = fv.get("FX"), fv.get("FR")
    if not fx_v or not fr_v:
        return
    now = time.time()
    watch = d.setdefault("flash_watch", {})
    for s in list(cands) + list(hot):
        watch[s] = now
    for s in [s for s, t in watch.items() if now - t > 3600]:
        watch.pop(s)
    ve_v = fv.get("VE")   # 📈 거래량 증가 초기 진입
    vw_v, ob_v = fv.get("VW"), fv.get("OB")   # 📉 거래량 감소+VWAP 아래 · 📚 호가 약화 매도
    st_v = fv.get("ST")   # ⏱ 정체 조기 청산
    copiers = [v for v in (fx_v, vw_v, ob_v, st_v) if v]
    group = [v for v in (fx_v, fr_v, ve_v, vw_v, ob_v, st_v) if v]
    for v in group:
        if v["day"] != session_day:
            v["day"], v["buys_today"], v["copied"], v["seen"] = session_day, 0, {}, {}
            if v is ve_v:   # '현재'와 같게 단타 최고가는 날마다 새로
                for p in v["pos"].values():
                    p["high"] = p["avg"]
    # FX·VW·OB: '현재' 조합의 새 단타 진입을 같은 가격으로 따라 삼 (매도 시점만 비교)
    base_v = next((v for v in d["variants"] if _is_base(v)), None)
    if base_v:
        for cv in copiers:
            for sym, p in base_v["pos"].items():
                mark = f"{p.get('sday', '')}:{p['avg']}"
                if p["style"] != "surge" or p.get("partial") or not p.get("cost0") or sym in cv["pos"] or cv["copied"].get(sym) == mark:
                    continue
                cv["copied"][sym] = mark
                cv["cash"] -= p["cost0"]   # 🧪 가상 현금 제한 없음
                cv["pos"][sym] = {**{k: p[k] for k in ("qty", "avg", "style", "buy_day", "sday", "cost0") if k in p},
                                  "high": p["avg"], "partial": False, "got": 0.0, "ets": now, "bt": _now()}
    n_today = 400 if (minutes or 0) > 190 else 200
    t_open = now - ((minutes or 0) + 1) * 60 if minutes is not None and minutes >= 0 else 0
    # 매도
    for v in group:
        vc = {**c, **v["params"]}
        for sym in list(v["pos"]):
            p, q = v["pos"][sym], quotes.get(sym)
            if not q:
                continue
            price = q["price"]
            p["high"] = max(p["high"], price)
            side, why = "", ""
            if v is ve_v:   # 매도는 '현재'와 같은 규칙 (진입 시점만 비교)
                side, why = signal_surge(price, p["qty"], p["avg"], p["high"], minutes, False, vc, partial_done=p.get("partial", False))
            elif v is fx_v:
                bs = _done(sym)
                if any(_ep(b["t"]) >= p.get("ets", 0) for b in bs[-1:]):   # 산 뒤 끝난 1분봉이 있을 때만
                    why = picker.flash_exit_signal(bs, price)
                if why:
                    side = "SELL"
                    _signal(v, sym, "exit", price, why)
                else:
                    side, why = signal_surge(price, p["qty"], p["avg"], p["high"], minutes, False, vc, partial_done=p.get("partial", False))
            elif v is vw_v or v is ob_v:
                if minutes is not None:   # 장중에만 추가 신호 (아니면 현재 규칙만)
                    if v is vw_v:
                        bs = [b for b in _bars(sym, n_today) if _ep(b["t"]) >= t_open]   # 오늘 봉만 (VWAP 계산)
                        if bs and now - _ep(bs[-1]["t"]) < 60:   # 만들어지는 봉 제외
                            bs = bs[:-1]
                        if bs and _ep(bs[-1]["t"]) >= p.get("ets", 0):   # 산 뒤 끝난 1분봉이 있을 때만
                            why = picker.vwap_fade_signal(bs, price)
                    else:
                        bk = extras.book_depth(sym)
                        r = bk["ratio"] if bk else None
                        if r and not p.get("ob0"):
                            p["ob0"] = r   # 산 직후 매수/매도 잔량 비율
                        elif r and now - p.get("ets", now) >= 60:   # 산 뒤 1분 지나서부터
                            why = picker.book_weak_signal(r, p.get("ob0"))
                if why:
                    side = "SELL"
                    _signal(v, sym, "exit", price, why)
                else:
                    side, why = signal_surge(price, p["qty"], p["avg"], p["high"], minutes, False, vc, partial_done=p.get("partial", False))
            elif v is st_v:
                side, why = signal_surge(price, p["qty"], p["avg"], p["high"], minutes, False, vc, partial_done=p.get("partial", False))
                if side != "SELL" and minutes is not None and not p.get("partial") \
                        and now - p.get("ets", now) >= STALL_MIN * 60 and p["high"] < p["avg"] * (1 + STALL_TP_PCT / 100):
                    side, why = "SELL", f"정체 {STALL_MIN}분 +{STALL_TP_PCT:g}% 못 감"   # 기존 손절·익절 먼저, 아니면 정체 매도
                    _signal(v, sym, "exit", price, why)
            else:
                if price < p["stop"]:
                    side, why = "SELL", f"급락 저점 {p['stop']:g} 이탈 손절"
                elif price >= p["avg"] * (1 + REB_TP_PCT / 100):
                    side, why = "SELL", f"반등 익절 +{REB_TP_PCT:g}%"
                elif p["high"] >= p["avg"] * 1.01 and price <= p["high"] * (1 - REB_TRAIL_PCT / 100):
                    side, why = "SELL", f"고점 대비 -{REB_TRAIL_PCT:g}%"
                elif now - p.get("ets", now) > REB_MAX_MIN * 60:
                    side, why = "SELL", f"{REB_MAX_MIN}분 경과"
            if side in ("SELL", "SELL_PART") and market_open(sym, "SELL"):
                bt = p.get("bt", "")
                _vsell(v, sym, side, price, why, vc, c, market, f, session_day)
                if side == "SELL" and bt and v["trades"]:
                    v["trades"][-1]["bt"] = bt   # 짝 비교용: 따라 산 시각
    # FR 매수
    if not exits_only and minutes is not None:
        vc = {**c, **fr_v["params"]}
        syms = [s for s in sorted(watch, key=lambda s: -watch[s]) if s not in fr_v["pos"]][:FLASH_MAX_SYMS]
        miss = [s for s in syms if s not in quotes]
        if miss:
            try:
                quotes = {**quotes, **toss.prices(miss)}
            except toss.TossError:
                pass
        per_pos = VIRTUAL / max(1, int(c["pick_count"]))
        for sym in syms:
            if str((fr_v.get("no_rebuy") or {}).get(sym) or "") >= session_day:
                continue
            q = quotes.get(sym)
            nw = (cands.get(sym) or hot.get(sym) or {}).get("news") or {}
            if not q or nw.get("pending") or (nw.get("ok") and nw.get("bad")):
                continue
            sig = picker.flash_rebound_signal(_done(sym), q["price"])
            if not sig or fr_v["seen"].get(sym) == sig["crash_t"]:
                continue
            fr_v["seen"][sym] = sig["crash_t"]   # 같은 급락으로 두 번 안 삼
            px = tl.fill_px(_slip(vc), q["price"], "BUY")
            qty = int(per_pos // (px * f))
            if qty < 1:
                continue
            cost = qty * px * f * (1 + tl.side_cost(vc, market, "BUY") / 100)
            fr_v["cash"] -= cost
            fr_v["buys_today"] += 1
            fr_v["pos"][sym] = {"qty": qty, "avg": px, "high": px, "style": "flash", "partial": False, "stop": sig["low"],
                                "buy_day": datetime.now(KST).strftime("%Y-%m-%d"), "sday": session_day, "cost0": cost,
                                "got": 0.0, "ets": now}
            _signal(fr_v, sym, "rebound", q["price"], sig["why"])
    if ve_v and not exits_only and minutes is not None:
        _ve_buy(ve_v, c, market, cands, quotes, minutes, session_day, f, now)
    pb = extras.book_probe()   # 📚 호가 잔량 받을 수 있는지 결과가 바뀌면 한 번 기록
    if pb.get("ok") is not None and d.get("ob_probe_ok") != pb["ok"]:
        d["ob_probe_ok"] = pb["ok"]
        print(f"📚 호가 잔량 확인 ({market}): {'받음' if pb['ok'] else '못 받음'} · {pb.get('why', '')} · 칸 {pb.get('keys', [])}")
    _flash_track(group)


def _ve_buy(v: dict, c: dict, market: str, cands: dict, quotes: dict, minutes: int, session_day: str, f: float, now: float) -> None:
    """📈 거래량 증가 초기 진입: '현재'와 같은 2호 급등 후보(상승률 구간·악재 제외 같음) 중 1분봉 거래량이 막 늘기 시작한 종목만 가상 매수"""
    from . import picker
    vc = {**c, **v["params"]}
    per_pos = VIRTUAL / max(1, int(c["pick_count"]))
    n = 400 if minutes > 190 else 200
    t0 = now - (minutes + 1) * 60 if minutes >= 0 else 0
    pool = [(s, cd) for s, cd in cands.items() if cd.get("style") == "surge"]
    for sym, cd in sorted(pool, key=lambda kv: -kv[1]["est"]["ev"])[:VE_MAX_SYMS]:
        if sym in v["pos"] or str((v.get("no_rebuy") or {}).get(sym) or "") >= session_day:
            continue
        q, ft, nw = quotes.get(sym), cd.get("features") or {}, cd.get("news") or {}
        if not q or nw.get("pending") or (nw.get("ok") and nw.get("bad")):
            continue
        chg = ft.get("change") or 0
        if chg < vc["surge_min_change_pct"] or chg > vc["surge_max_change_pct"]:   # '현재'와 같은 상승률 구간
            continue
        bs = [b for b in _bars(sym, n) if _ep(b["t"]) >= t0]   # 오늘(정규장) 봉만
        if bs and now - _ep(bs[-1]["t"]) < 60:   # 만들어지는 봉 제외
            bs = bs[:-1]
        sig = picker.vol_early_signal(bs, q["price"])
        if not sig or v["seen"].get(sym) == sig["start_t"]:
            continue
        v["seen"][sym] = sig["start_t"]   # 같은 급증으로 두 번 안 삼
        lim = q["price"] * (1 + vc["limit_slip_pct"] / 100)
        px = tl.fill_px(extras.slip_cfg(vc, spread=cd.get("spread_pct")), q["price"], "BUY", lim)   # '현재'와 같은 체결
        qty = int(per_pos // (px * f))
        if qty < 1:
            continue
        cost = qty * px * f * (1 + tl.side_cost(vc, market, "BUY") / 100)
        v["cash"] -= cost   # 🧪 가상 현금 제한 없음
        v["buys_today"] += 1
        v["pos"][sym] = {"qty": qty, "avg": px, "high": px, "style": "surge", "partial": False,
                         "buy_day": datetime.now(KST).strftime("%Y-%m-%d"), "sday": session_day, "cost0": cost,
                         "got": 0.0, "ets": now}
        _signal(v, sym, "vol_early", q["price"], sig["why"])


def _pb_step(d: dict, c: dict, market: str, cands: dict, quotes: dict, minutes, exits_only: bool,
             signal_swing, market_open, closes_fn, session_day: str, f: float, pullback: list) -> None:
    """🧪 눌림 반등 진입(PB): 스윙 검색이 고른 눌림 후보 중 장중 전일 고가를 돌파한 종목만 가상 매수.
    매도는 '현재' 스윙 규칙 그대로 (진입 유형만 비교) · 실전 매수 조건과 무관"""
    from . import picker, toss
    v = next((x for x in d.get("flash", []) if x.get("key") == "PB"), None)
    if not v:
        return
    if v["day"] != session_day:
        v["day"], v["buys_today"], v["seen"] = session_day, 0, {}
    vc = {**c, **v["params"]}
    # 매도: 스윙 규칙 (밤새 보유)
    for sym in list(v["pos"]):
        p, q = v["pos"][sym], quotes.get(sym)
        if not q:
            continue
        price = q["price"]
        p["high"] = max(p["high"], price)
        closes = closes_fn(sym)
        if closes is None:
            continue
        days = (datetime.now(KST).date() - datetime.strptime(p["buy_day"], "%Y-%m-%d").date()).days
        side, why = signal_swing(closes, price, p["qty"], p["avg"], p["high"], days, vc)
        if side == "SELL" and market_open(sym, "SELL"):
            _vsell(v, sym, "SELL", price, why, vc, c, market, f, session_day)
            if _ret(v["trades"][-1]) < 0 and c.get("no_rebuy_after_loss", True):   # 스윙처럼 N일 재진입 금지
                v["no_rebuy"][sym] = (datetime.now(KST) + timedelta(days=int(c.get("no_rebuy_swing_days", 3)))).strftime("%Y-%m-%d")
    # 매수: 정규장 10분 뒤부터 (스윙과 같게)
    if exits_only or minutes is None or minutes < 10 or not pullback:
        return
    pbs = [x for x in pullback if x.get("symbol") and x["symbol"] not in v["pos"] and x["symbol"] not in (c.get("exclude") or [])]
    miss = [x["symbol"] for x in pbs if x["symbol"] not in quotes]
    if miss:   # 후보 시세는 한 번에 묶어서
        try:
            quotes = {**quotes, **toss.prices(miss)}
        except toss.TossError:
            pass
    per_pos = VIRTUAL / max(1, int(c["pick_count"]))
    for x in pbs:
        sym = x["symbol"]
        if str((v.get("no_rebuy") or {}).get(sym) or "") >= session_day or v["seen"].get(sym):
            continue
        q = quotes.get(sym)
        nw = (cands.get(sym) or {}).get("news") or {}
        if not q or nw.get("pending") or (nw.get("ok") and nw.get("bad")):
            continue
        why = picker.pullback_rebound(x, q["price"])
        if not why:
            continue
        v["seen"][sym] = True   # 하루 한 번만
        px = tl.fill_px(_slip(vc), q["price"], "BUY")
        qty = int(per_pos // (px * f))
        if qty < 1:
            continue
        cost = qty * px * f * (1 + tl.side_cost(vc, market, "BUY") / 100)
        v["cash"] -= cost   # 🧪 가상 현금 제한 없음
        v["buys_today"] += 1
        v["pos"][sym] = {"qty": qty, "avg": px, "high": px, "style": "swing", "partial": False,
                         "buy_day": datetime.now(KST).strftime("%Y-%m-%d"), "sday": session_day, "cost0": cost,
                         "got": 0.0, "ets": time.time()}
        _signal(v, sym, "pullback", q["price"], why)


def _flash_tag(key) -> str:
    return {"VE": "📈 거래량 초기 진입 검증", "VW": "📉 거래량 감소+VWAP 매도 검증", "OB": "📚 호가 약화 매도 검증",
            "PB": "🧪 눌림 반등 진입 검증", "ST": "⏱ 정체 조기 청산 검증"}.get(key, "📉 급락 검증")


def _stall_pair(d: dict) -> dict | None:
    """정체 조기 청산(ST) vs '현재' 같은 진입 짝 비교: ST 거래마다 같은 종목·따라 산 뒤 처음 끝난 '현재' 단타 거래와 맞춤"""
    st_v = next((v for v in d.get("flash", []) if v.get("key") == "ST"), None)
    base_v = next((v for v in d["variants"] if _is_base(v)), None)
    if not st_v or not base_v:
        return None
    bf = [t for t in _fin(base_v) if t.get("style") == "surge"]
    used, pairs = set(), []
    for t in _fin(st_v):
        if not t.get("bt"):
            continue
        m = next((i for i, b in enumerate(bf) if i not in used and b["sym"] == t["sym"] and b["t"] >= t["bt"]), None)
        if m is not None:
            used.add(m)
            pairs.append((_ret(t), _ret(bf[m])))
    n = len(pairs)
    if not n:
        return {"n": 0, "cand": False}
    a, b = st.fmean(x for x, _ in pairs), st.fmean(y for _, y in pairs)
    return {"n": n, "st": round(a, 2), "base": round(b, 2), "diff": round(a - b, 2),
            "cand": n >= STALL_CAND_N and a - b >= STALL_CAND_EDGE}


def _stall_txt(sp: dict | None) -> str:
    if not sp or not sp["n"]:
        return " · 짝 비교: 아직 없음"
    s = (f" · 같은 진입 짝 {sp['n']}건: 정체청산 평균 {sp['st']:+.2f}% vs 기존 {sp['base']:+.2f}% (차이 {sp['diff']:+.2f}%p)")
    if sp["cand"]:
        return s + " → ✅ 적용 후보 (자동 적용 안 함, 사장님 판단)"
    return s + f" → 후보 기준: {STALL_CAND_N}건↑ · +{STALL_CAND_EDGE:g}%p↑"


def _flash_reports(d: dict, market: str) -> list[str]:
    """급락 검증 조합마다 끝난 거래 20건 쌓일 때마다 보고문 (같은 기간 '현재' 비교 + 신호 뒤 5·15·30분 최고/최저 평균)"""
    msgs = []
    base_v = next((v for v in d["variants"] if _is_base(v)), None)
    flag = '🇺🇸' if market == 'US' else '🇰🇷'
    for v in d.get("flash", []):
        fin = _fin(v)
        if len(fin) < int(v.get("reported", 0)) + FLASH_REPORT_EVERY:
            continue
        v["reported"] = len(fin) // FLASH_REPORT_EVERY * FLASH_REPORT_EVERY
        n = len(fin)
        win = round(sum(1 for t in fin if _ret(t) > 0) / n * 100)
        avg = _avg(fin)
        total = sum(t["pnl_krw"] for t in v["trades"]) / VIRTUAL * 100
        tag = _flash_tag(v.get("key"))
        line = (f"{flag} [{tag}] '{v['name']}' 끝난 거래 {n}건 (시작 {v['created'][:10]})\n"
                f"승률 {win}% · 평균 {avg:+.2f}% · 최대 손실 {min(_ret(t) for t in fin):+.2f}% · 총 {total:+.2f}% (가상 100만 원, 수수료·0.1% 미끄러짐 뺀 값)")
        if base_v and v.get("key") == "PB":   # 눌림 반등: 기존 진입(현재 조합 스윙·전체)과 승률·평균 비교
            for lab, bf in (("1호 스윙", [t for t in _fin(base_v) if t["t"] >= v["created"] and t.get("style") == "swing"]),
                            ("전체", [t for t in _fin(base_v) if t["t"] >= v["created"]])):
                if bf:
                    bw, ba = round(sum(1 for t in bf if _ret(t) > 0) / len(bf) * 100), _avg(bf)
                    line += (f"\n기존 진입 '현재' {lab}(같은 기간 {len(bf)}건): 승률 {bw}% · 평균 {ba:+.2f}%"
                             f" → 차이 승률 {win - bw:+d}%p · 평균 {avg - ba:+.2f}%p")
                else:
                    line += f"\n기존 진입 '현재' {lab}: 같은 기간 끝난 거래 없음"
        elif base_v:
            bf = [t for t in _fin(base_v) if t["t"] >= v["created"]]
            if bf:
                ba = _avg(bf)
                line += f"\n실전 규칙('현재' 조합, 같은 기간 {len(bf)}건): 평균 {ba:+.2f}% → 차이 {avg - ba:+.2f}%p"
        sg = v.get("signals", [])
        parts = []
        for w in FLASH_WINDOWS:
            xs = [s["after"][str(w)] for s in sg if s["after"].get(str(w))]
            if xs:
                parts.append(f"{w}분 최고 {st.fmean(x['hi_pct'] for x in xs):+.1f}%/최저 {st.fmean(x['lo_pct'] for x in xs):+.1f}%")
        if parts:
            line += f"\n신호 {len(sg)}건 뒤 평균: " + " · ".join(parts)
        if v.get("key") == "ST":
            line += "\n" + _stall_txt(_stall_pair(d))[3:]
        if v.get("key") == "OB":
            pb = extras.book_probe()
            line += f"\n호가 잔량 확인: {'받음' if pb.get('ok') else '못 받음'} ({pb.get('why', '')}) · 못 받으면 현재 규칙으로만 팜"
        line += "\n※ 실전 규칙 자동 교체 대상 아님 (검증용)"
        msgs.append(line)
    return msgs


def base_samples(market: str) -> list[dict]:
    """'비슷한 거래' 표본용: 실전 규칙과 같은 '현재' 조합의 끝난 거래만 (다른 조합은 안 넣음)"""
    with _lock:
        d = store.load(_file(market))
        v = next((v for v in d.get("variants") or [] if _is_base(v)), None)
        if not v:
            return []
        return [{"sym": t["sym"], "day": t.get("day", ""), "pnl_pct": _ret(t), "features": dict(t["features"]), "closed": True}
                for t in v.get("trades", []) if t.get("final") and isinstance(t.get("features"), dict)][-200:]


def base_blocks(market: str, size: int = 200) -> dict:
    """'현재' 조합 끝난 거래를 size 건 단위로: 최근 묶음 vs 바로 앞 묶음 (기록·비교용만)"""
    with _lock:
        d = store.load(_file(market))
        v = next((v for v in d.get("variants") or [] if _is_base(v)), None)
        fin = _fin(v) if v else []
    def blk(ts):
        rs = [_ret(t) for t in ts]
        return {"n": len(rs), "avg": round(st.fmean(rs), 2) if rs else 0,
                "win": round(sum(1 for r in rs if r > 0) / len(rs) * 100) if rs else 0}
    return {"size": size, "total": len(fin), "last": blk(fin[-size:]), "prev": blk(fin[-2 * size:-size])}


def hot_cands(c: dict, market: str, fx: float, log=print) -> dict:
    """급등 검증 조합용 후보: 실전과 같은 급등 찾기(거래량·거래대금·최소 주가·경고 종목 제외)를 상승률 30% 초과 구간으로만.
    실전 설정은 안 바꿈 (이 함수 안에서만 쓰는 복사본)"""
    from . import news, picker
    lo = min(h["lo"] for h in HOT)
    scfg = {**c, "surge_min_change_pct": lo, "surge_max_change_pct": 10000, "pick_count": 1000,
            "max_order_krw": VIRTUAL / max(1, int(c["pick_count"])), "usd_krw": fx}   # 가격 상한은 가상 종목당 금액
    r = picker.surge_scan(scfg, log=log, exclude=set(c.get("exclude") or []))
    out = {}
    for x in r.get("picks", []):
        if (x.get("change") or 0) <= lo:   # 딱 30% 는 실전 구간 → 제외
            continue
        ft = {k: x.get(k) for k in ("change", "ratio", "pre", "minute", "score")}
        ft.update(style="surge", mkt=market)
        cd = {"style": "surge", "features": ft, "reason": x["reason"], "score": x.get("score", 0), "est": tl.estimate(ft, c)}
        if c.get("news_on") and news.enabled(market):   # 📰 실전과 같게: 확인 중·악재면 step 에서 안 삼
            cd["news"] = news.peek(x["symbol"], market)
        out[x["symbol"]] = cd
    return out


def _hot_reports(d: dict, market: str) -> list[str]:
    """급등 검증 조합마다 끝난 거래가 20건 쌓일 때마다 보고문 (실전 규칙 '현재' 조합과 같은 기간 비교)"""
    msgs = []
    base_v = next((v for v in d["variants"] if _is_base(v)), None)
    flag = '🇺🇸' if market == 'US' else '🇰🇷'
    for v in d["hot"]:
        fin = _fin(v)
        if len(fin) < int(v.get("reported", 0)) + HOT_REPORT_EVERY:
            continue
        v["reported"] = len(fin) // HOT_REPORT_EVERY * HOT_REPORT_EVERY
        n = len(fin)
        win = round(sum(1 for t in fin if _ret(t) > 0) / n * 100)
        avg = _avg(fin)
        worst = min(_ret(t) for t in fin)
        total = sum(t["pnl_krw"] for t in v["trades"]) / VIRTUAL * 100
        line = (f"{flag} [🧪 급등 검증] '{v['name']}' 끝난 거래 {n}건 (시작 {v['created'][:10]})\n"
                f"승률 {win}% · 평균 {avg:+.2f}% · 최대 손실 {worst:+.2f}% · 총 {total:+.2f}% (가상 100만 원)"
                f"\n📏 {summary(v)['ss']['text']}")
        if base_v:
            bf = [t for t in _fin(base_v) if t["t"] >= v["created"]]
            if bf:
                bw = round(sum(1 for t in bf if _ret(t) > 0) / len(bf) * 100)
                ba = _avg(bf)
                line += (f"\n실전 규칙('현재' 조합, 같은 기간 {len(bf)}건): 승률 {bw}% · 평균 {ba:+.2f}%"
                         f" → 차이 승률 {win - bw:+d}%p · 평균 {avg - ba:+.2f}%p")
            else:
                line += "\n실전 규칙('현재' 조합)은 같은 기간 끝난 거래가 없어 비교 못 함"
        line += "\n※ 실전 규칙 자동 교체 대상 아님 (검증용)"
        msgs.append(line)
    return msgs


def stats(v: dict, days: int = 14) -> dict:
    since = (datetime.now(KST) - timedelta(days=days)).strftime("%Y-%m-%d")
    ts = [t for t in v["trades"] if t["t"] >= since]
    fin = [t for t in ts if t.get("final")]
    total = sum(t["pnl_krw"] for t in ts)
    return {"n": len(fin), "ret_pct": round(total / VIRTUAL * 100, 2),
            "win_rate": round(sum(1 for t in fin if _ret(t) > 0) / len(fin) * 100) if fin else 0,
            "avg_pct": round(_avg(fin), 2), "holding": len(v["pos"])}


def summary(v: dict) -> dict:
    """조합 전체 기록 요약: 건수·승률·평균·최대 손실 (수수료 뺀 거래 전체 수익률)"""
    fin = _fin(v)
    rs = [_ret(t) for t in fin]
    from . import statwin as sw   # 📏 표시용: 기준 이후만 승률·평균 (이전은 학습용 표본)
    return {"n_all": len(rs), "win_all": round(sum(1 for r in rs if r > 0) / len(rs) * 100) if rs else 0,
            "avg_all": round(st.fmean(rs), 2) if rs else 0, "worst": round(min(rs), 2) if rs else 0,
            "ss": sw.view(fin, ret=_ret)}


def totals(market: str) -> dict:
    """하루 요약용 누적 집계 (읽기만): '현재' 조합 · 일반 조합 전체 · 급락반등 진입 · 100만 원 계좌"""
    with _lock:
        d = _load(market)
        base_v = next((v for v in d["variants"] if _is_base(v)), None)
        alls = summary({"trades": [t for v in d["variants"] for t in v.get("trades", [])]})
        fr = next((v for v in d.get("flash", []) if v.get("key") == "FR"), None)
        return {"base": summary(base_v) if base_v else summary({}), "all": alls, "variants": len(d["variants"]),
                "flash_rebound": summary(fr) if fr else summary({}), "acct": _acct_view(d["acct"])}


def overview(c: dict, market: str) -> dict:
    with _lock:
        d = _load(market)
    base = base_params(c)
    rows = []
    for v in d["variants"]:
        rows.append({"id": v["id"], "name": v["name"], "origin": v["origin"], "diff": _diff(v["params"], base),
                     **stats(v, int(c.get("promote_window_days", 14))), **summary(v)})
    rows.sort(key=lambda r: (r["name"] != "현재", -r["avg_all"] if r["n_all"] >= PRUNE_N else 0, -r["n_all"]))
    hot = [{"id": v["id"], "name": v["name"], "origin": v["origin"], "diff": "30% 초과 급등 검증 (자동 교체 안 함)", **stats(v, 3650), **summary(v)}
           for v in d.get("hot", [])]
    pb = extras.book_probe()
    ob_txt = f" · 호가 잔량 {'받음' if pb.get('ok') else '아직 확인 전' if pb.get('ok') is None else '못 받음'}: {pb.get('why', '')}"
    st_txt = _stall_txt(_stall_pair(d))
    flash = [{"id": v["id"], "name": v["name"], "origin": v["origin"],
              "diff": _flash_tag(v.get("key"))[2:] + " (자동 교체 안 함)" + (ob_txt if v.get("key") == "OB" else "")
                      + (st_txt if v.get("key") == "ST" else ""),
              "signals": len(v.get("signals", [])), **stats(v, 3650), **summary(v)} for v in d.get("flash", [])]
    n_rows, rows = len(rows), rows[:50]   # 화면엔 위쪽 50개만 (조합이 많아도 응답 가볍게)
    lines = [f"{r['name']}: {r['ss']['text']} · 최대 손실(전체) {r['worst']:+.2f}%" for r in rows]
    return {"variants": rows, "total": n_rows,"hot": hot, "flash": flash, "acct": _acct_view(d["acct"]), "promotions": d["promotions"][-10:][::-1], "pruned": d["pruned"][-10:][::-1],
            "summary": lines, "count": n_rows,
            "rule": f"교체: 조합별 {max(PROMOTE_N, int(c.get('promote_min_trades', 15)))}건↑ · 앞 {round((1 - HOLDOUT) * 100)}%로 1개 선정 → "
                    f"뒤 {round(HOLDOUT * 100)}%(최근)에서도 '현재'·실전보다 평균 수익(수수료 뺀) 높고 플러스일 때만 · "
                    f"정리: {PRUNE_N}건↑ 조합 중 하위 {round(PRUNE_FRAC * 100)}% 교체"}


def _live_avg(market: str, since: str) -> tuple[int, float]:
    """같은 기간 실전(엔진) 거래 일지의 끝난 거래 평균 수익(수수료 뺀 값)"""
    try:
        ts = [t for t in tl._load()["trades"] if t.get("closed") and tl._tm(t) == market and t.get("exits")
              and str(t["exits"][-1].get("t", "")) >= since and "pnl_pct" in t]
    except Exception:
        return 0, 0.0
    return len(ts), (st.fmean(float(t["pnl_pct"]) for t in ts) if ts else 0.0)


def maybe_promote(c: dict, market: str, apply_fn) -> str:
    """'현재'보다 확실히 나은 조합이 있으면 실전 규칙으로 교체. apply_fn(params, why, evidence) -> bool
    ① 조합별 끝난 거래 20건↑ ② 앞쪽 70% 거래로 '현재'(같은 기간)보다 평균이 높은 조합 중 1개만 고름
    ③ 고른 조합이 뒤쪽 30%(최근) 거래에서도 같은 기간 '현재'·실전 거래보다 평균이 높고 플러스여야 교체"""
    with _lock:
        d = _load(market)
    base_v = next((v for v in d["variants"] if _is_base(v)), None)
    if not base_v:
        return ""
    fitf = lambda ts: [t for t in ts if t.get("fit", True)]   # noqa: E731  실전 조건(보유 수·하루 횟수·마감 전)에 맞았던 거래만으로 비교
    bfin = fitf(_fin(base_v))
    min_n = max(PROMOTE_N, int(c.get("promote_min_trades", 15)))
    need_edge = extras.promote_edge(len(d["variants"]))   # 조합이 많을수록 더 큰 차이 요구 (운으로 1등 방지)
    best = None
    for v in d["variants"]:
        if v is base_v or v.get("key"):
            continue
        fin = fitf(_fin(v))
        if len(fin) < min_n:
            continue
        cut = int(len(fin) * (1 - HOLDOUT))
        early, late = fin[:cut], fin[cut:]
        b_early = [t for t in bfin if early[0]["t"] <= t["t"] < late[0]["t"]]
        if len(b_early) < CMP_MIN or _avg(early) <= 0:
            continue
        edge = _avg(early) - _avg(b_early)
        if edge > 0 and (best is None or edge > best[0]):
            best = (edge, v, early, late, b_early)
    if not best:
        return ""
    edge, v, early, late, b_early = best   # 앞쪽 거래로 고른 1개만 뒤쪽에서 검증 (여러 개 시험하면 다시 운이 끼어서)
    since = late[0]["t"]
    b_late = [t for t in bfin if t["t"] >= since]
    la, ba = _avg(late), _avg(b_late)
    ln, lv = _live_avg(market, since)
    if len(b_late) < CMP_MIN or la <= 0 or la - ba < need_edge or (ln >= CMP_MIN and la <= lv):
        return ""
    params = _clean(dict(v["params"]), c)
    if not params:
        return ""
    ev = (f"'{v['name']}' {len(early) + len(late)}건 — 앞 {len(early)}건 평균 {_avg(early):+.2f}% vs '현재' {_avg(b_early):+.2f}% · "
          f"최근 {len(late)}건 평균 {la:+.2f}% vs '현재' {ba:+.2f}%({len(b_late)}건)"
          + (f" · 실전 {lv:+.2f}%({ln}건)" if ln >= CMP_MIN else "") + f" (수수료·미끄러짐 뺀 값 · 실전 조건에 맞는 거래만 · 필요 차이 {need_edge:g}%p)")
    why = f"그림자 가상 매매에서 더 나은 규칙 조합 → 실전 적용 ({_diff(params, base_v['params'])})"
    if not apply_fn(params, why, ev):
        return ""
    with _lock:
        d = _load(market)
        d["promotions"].append({"t": _now(), "name": v["name"], "diff": _diff(params, base_v["params"]), "evidence": ev})
        _save(market, d)   # 다음 ensure 에서 이 조합 기록이 '현재'로 이어짐 (나머지 조합 기록은 유지)
    return why + " · " + ev


def prune(c: dict, market: str) -> str:
    """20건↑ 쌓인 조합 중 수수료 뺀 평균 하위 25% 는 빼고 새 조합(백테스트 상위·격자)으로 채워 20개 안팎 유지"""
    ensure(c, market)
    with _lock:
        d = _load(market)
        mature = [v for v in d["variants"] if not _is_base(v) and len(_fin(v)) >= PRUNE_N]
        k = int(len(mature) * PRUNE_FRAC)
        drop = sorted(mature, key=lambda v: _avg(_fin(v)))[:k]
        for v in drop:
            d["retired"].append(_phash(v["params"], c))
            d["pruned"].append({"t": _now(), "name": v["name"], **summary(v)})
            d["variants"].remove(v)
        added = _fill(d, c, market)
        if not drop and not added:
            return ""
        _save(market, d)
    return (f"하위 {len(drop)}개 정리 ({', '.join(v['name'] for v in drop)})" if drop else "") + (f" · 새 조합 {added}개 추가" if added else "")


QUICK_TP = (1.0, 1.5, 2.0, 2.5, 3.0, 4.0)   # ⚡ 빠른 익절 폭 — 엔진이 알아서 고르게 여러 개를 같이 시험
QUICK_SL = (2.0, 3.0)


def add_quick_tp(c: dict, market: str) -> int:
    """⚡ 빠른 익절·다시 사기 조합 (한 번만 넣음): 나눠 팔기 없이 +1~4% 에서 전부 팔고, 여전히 급등 후보면 다음 바퀴에 다시 삼
    (그림자는 이익 보고 판 종목의 재진입을 막지 않음 — 손해 본 종목만 그날 금지) → 성적이 확실히 나으면 자동 교체 장치가 실전 규칙으로"""
    ensure(c, market)
    base = base_params(c)
    with _lock:
        d = _load(market)
        if d.get("quick_tp_added"):
            return 0
        have = {_phash(v["params"], c) for v in d["variants"]} | set(d["retired"])
        new = []
        for tp in QUICK_TP:
            for sl in QUICK_SL:
                p = _clean({**base, "partial_tp_pct": 0, "take_profit_pct": tp, "stop_loss_pct": sl,
                            "trail_pct": tp + 2, "trail_wide_after_pct": 100}, c)   # 익절이 먼저 (고점 대비 하락은 사실상 끔)
                if p and _phash(p, c) not in have:
                    d["seq"] += 1
                    new.append(_new_variant(f"빠른익절{tp:g}%·손절{sl:g}%", p, "⚡ 작게 먹고 다시 사기 (익절 폭은 성적으로 고름)"))
                    have.add(_phash(p, c))
        d["quick_tp_added"] = datetime.now(KST).strftime("%Y-%m-%d")
        if new:
            d["variants"] += new
            _shrink(d, max(_cap_n(c), len(new) + 1), keep=new)
        _save(market, d)
        return len(new)


def add_seeds(c: dict, market: str, seeds: list[dict], name: str = "백테스트", origin: str = "백테스트 추천") -> int:
    """백테스트 상위 조합을 넣기 (기존 조합 기록은 유지 · 넘치면 거래 적은 조합부터 정리 · 예전에 뺀 조합은 안 넣음)"""
    ensure(c, market)
    base = base_params(c)
    with _lock:
        d = _load(market)
        have = {_phash(v["params"], c) for v in d["variants"]} | set(d["retired"])
        new = []
        for sd in seeds[:6]:
            p = _clean({**base, **{k: v for k, v in sd.items() if k in TUNE_KEYS}}, c)
            if p and _phash(p, c) not in have:
                d["seq"] += 1
                new.append(_new_variant(f"{name}{d['seq']}", p, origin))
                have.add(_phash(p, c))
        if not new:
            return 0
        d["variants"] += new
        _shrink(d, _cap_n(c), keep=new)
        _save(market, d)
        return len(new)
