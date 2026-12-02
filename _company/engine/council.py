"""🧑‍🏫 선생 회의 — 학생 AI 가 실전, 선생(AI 리그 참가자)들은 가상으로 따라 사며 독립 매매 → 장 마감·주말에 의견.

1) 장 마감 회의 (매일 복기 때 · 시장마다 하루 한 번)
   - 근거(숫자만): 오늘 후보 전부의 '샀다면' 결과(AI 리그 채점) · 선생마다 찬성한 것 평균 vs 실전 판단(학생 / 실전 자격 선생) 평균
     · 놓친 큰 상승(최고 +5%↑인데 실전이 안 산 것) · 이긴 후보 vs 진 후보의 특징 차이(체결 강도·호가·거래량 흐름·VWAP)
   - Claude 켜져 있으면 AI 1번으로 선생 전원 의견 + 규칙 제안(최대 2개) · 꺼져 있으면 숫자 요약만
   - 제안은 바로 실전에 안 씀 → 🧪 그림자 가상 매매 조합으로 넣음 → 기존 교체 규칙(앞 70% 로 고르고 최근 30% 로 확인)을 넘어야 실전 적용
2) 주말 토론 (토요일 주말 공부 때) — 한 주 제안 + 그림자 성적을 놓고 최대 3라운드 (AI 1번씩)
   · 라운드마다 앞 의견을 보고 반박·수정 → 마지막에 2명↑ 찬성한 제안 최대 3개만 그림자에 ('주말토론' 이름)
3) 월요일 요약 (월요일 08시↑ · 한 주 한 번) — 텔레그램: 두 시장 성적표 · 학생 상태 · 조기 손절 시험 · 회의 제안과 그림자 결과 · 규칙 교체
· 주문 함수 안 부름 · 설정을 직접 안 바꿈 (그림자 조합만 추가)
기록: _cache/council_{US|KR}.json · _cache/council_week.json
"""

from __future__ import annotations

import statistics as st
from datetime import datetime, timedelta, timezone

from . import store
from .agents import COMPANY_DIR

KST = timezone(timedelta(hours=9))
FEATS = (("m_buy_share", "체결 강도"), ("m_ob_imb", "호가 매수 잔량"), ("m_v1x", "1분 거래량 배수"), ("m_vtrend", "거래량 늘어남"),
         ("m_vwap_gap", "VWAP 거리"), ("change", "상승률"))
MAX_DAY_PROPOSALS, MAX_WEEK_PICKS, ROUNDS = 2, 3, 3
BIG_UP = 5.0


def _file(m: str):
    return COMPANY_DIR / "_cache" / f"council_{m}.json"


def load(m: str) -> dict:
    d = store.load(_file(m), lambda: {})
    d.setdefault("days", []); d.setdefault("proposals", []); d.setdefault("weeks", [])
    return d


def _avg(xs):
    return round(st.fmean(xs), 2) if xs else None


def _teachers(market: str) -> dict:
    from . import arena
    d = arena.load(market)
    return {a["id"]: a for a in d["alive"] if isinstance(a, dict) and a.get("id")}


def _live_pick(market: str, r: dict, live_ids: list[str]):
    """그 후보를 실전이 샀을지 (학생이 맡았으면 학생 · 아니면 실전 자격 선생 중 누구라도 찬성)"""
    try:
        from . import student
        sd = student.decide(market, r.get("feat") or {}, r.get("votes") or {})
        if sd is not None:
            return bool(sd["buy"]), "학생"
    except Exception:
        pass
    return any((r.get("votes") or {}).get(i) for i in live_ids), "실전 선생"


def evidence(market: str, day: str | None = None) -> dict:
    """오늘(또는 day) 채점된 후보로 숫자 근거"""
    from . import arena
    ad = arena.load(market)
    day = day or datetime.now(KST).strftime("%Y-%m-%d")
    rows = [r for r in (ad.get("graded") or []) if r.get("day") == day and "ctrl" in (r.get("res") or {})]
    live_ids = list(ad.get("live") or [])
    t = _teachers(market)
    out = {"day": day, "n": len(rows), "all_avg": _avg([float(r["res"]["ctrl"]) for r in rows])}
    if not rows:
        return out
    picks, who = [], "실전"
    for r in rows:
        b, who = _live_pick(market, r, live_ids)
        if b:
            picks.append(r)
    out["live"] = {"who": who, "n": len(picks), "avg": _avg([float(r["res"]["ctrl"]) for r in picks])}
    tch = []
    for aid, a in t.items():
        ys = [float(r["res"][aid]) for r in rows if (r.get("votes") or {}).get(aid) and aid in (r.get("res") or {})]
        if ys:
            tch.append({"id": aid, "name": a.get("name", aid), "n": len(ys), "avg": _avg(ys), "win": round(sum(1 for y in ys if y > 0) / len(ys), 2)})
    out["teachers"] = sorted(tch, key=lambda x: -(x["avg"] or -99))
    pk = {id(r) for r in picks}
    missed = [r for r in rows if id(r) not in pk and float(r.get("hi") or 0) >= BIG_UP]
    out["missed"] = {"n": len(missed), "hi_avg": _avg([float(r["hi"]) for r in missed]), "res_avg": _avg([float(r["res"]["ctrl"]) for r in missed]),
                     "syms": [r.get("sym") for r in missed[:5]]}
    win = [r for r in rows if float(r["res"]["ctrl"]) > 0]
    lose = [r for r in rows if float(r["res"]["ctrl"]) <= 0]
    fd = []
    for k, lab in FEATS:
        a = [float(r["feat"][k]) for r in win if isinstance((r.get("feat") or {}).get(k), (int, float))]
        b = [float(r["feat"][k]) for r in lose if isinstance((r.get("feat") or {}).get(k), (int, float))]
        if len(a) >= 3 and len(b) >= 3:
            fd.append({"k": k, "label": lab, "win": round(st.fmean(a), 3), "lose": round(st.fmean(b), 3)})
    out["feat_diff"] = fd
    return out


def evidence_text(e: dict) -> str:
    if not e.get("n"):
        return f"{e.get('day')}: 채점된 후보 없음"
    lv = e.get("live") or {}
    lines = [f"{e['day']} 후보 {e['n']}개 · 전부 샀다면 평균 {e['all_avg']:+.2f}%",
             f"실전 판단({lv.get('who')}) {lv.get('n', 0)}개" + (f" 평균 {lv['avg']:+.2f}%" if lv.get("avg") is not None else "")]
    for x in (e.get("teachers") or [])[:10]:
        lines.append(f"선생 '{x['name']}' 찬성 {x['n']}개 평균 {x['avg']:+.2f}% · 이김 {x['win']:.0%}")
    ms = e.get("missed") or {}
    if ms.get("n"):
        lines.append(f"놓친 큰 상승 {ms['n']}개 (최고 평균 +{ms['hi_avg']:.1f}% · 규칙대로였다면 {ms['res_avg']:+.2f}%)")
    for f in e.get("feat_diff") or []:
        lines.append(f"{f['label']}: 이긴 후보 {f['win']:g} vs 진 후보 {f['lose']:g}")
    return "\n".join(lines)


def clean_proposal(p, c: dict) -> dict | None:
    """AI 제안 → 그림자 규칙 하나 (모르는 칸·범위 밖은 버리거나 자름)"""
    from . import shadow
    if not isinstance(p, dict):
        return None
    k = str(p.get("param") or "")
    if k not in shadow.GRID:
        return None
    try:
        v = float(p.get("value"))
    except (TypeError, ValueError):
        return None
    lo, hi = min(shadow.GRID[k]), max(shadow.GRID[k])
    v = round(min(hi, max(lo, v)), 2)
    if c.get(k) is not None and float(c[k]) == v:
        return None
    return {"param": k, "value": v, "label": shadow.LABEL.get(k, k), "by": str(p.get("by") or "")[:20], "why": str(p.get("why") or "")[:160]}


def _seed(c: dict, market: str, props: list[dict], name: str, origin: str) -> int:
    if not props or not c.get("shadow_on", True):
        return 0
    from . import shadow
    n = 0
    for p in props:
        n += shadow.add_seeds(c, market, [{p["param"]: p["value"]}], name=name, origin=f"{origin}: {p['label']} {p['value']:g} ({p['by']})")
    return n


def _ask(prompt: str, ai_fn):
    try:
        j = ai_fn(prompt)
    except Exception:
        return None
    return j if isinstance(j, dict) else None


def day_close(c: dict, market: str, ai_fn=None, day: str | None = None) -> dict:
    """장 마감 회의 (하루 한 번) → 결과 dict (message)"""
    day = day or datetime.now(KST).strftime("%Y-%m-%d")
    d = load(market)
    if any(x.get("day") == day for x in d["days"]):
        return {"ok": False, "message": "오늘 회의는 이미 했어요"}
    e = evidence(market, day)
    rec = {"day": day, "evidence": e, "opinions": [], "proposals": [], "seeded": 0}
    t = _teachers(market)
    if e.get("n", 0) >= 5 and ai_fn and t:
        names = [a.get("name", i) for i, a in list(t.items())[:10]]
        from . import shadow
        params = ", ".join(f"{k}({shadow.LABEL[k]}: {min(v):g}~{max(v):g})" for k, v in shadow.GRID.items())
        prompt = (f"주식 자동매매 장 마감 회의. 실전은 학생 AI 하나가 하고, 선생들({', '.join(names)})은 가상으로 따라 사며 각자 매매했어요.\n"
                  f"[오늘 숫자 — 근거는 이것만]\n{evidence_text(e)}\n\n"
                  "선생마다 자기 스타일로 한두 줄 의견: 학생 판단 중 아쉬운 점, 놓친 것, 어떤 특징(체결 강도·호가·거래량 흐름 등)을 더 봐야 하는지.\n"
                  f"그리고 규칙을 바꿔 보자는 제안이 있으면 최대 {MAX_DAY_PROPOSALS}개 (바꿀 수 있는 칸: {params}). 근거가 약하면 제안하지 마세요. 투자 권유 문구 없이.\n"
                  '형식: {"opinions": [{"by": "이름", "text": "..."}], "proposals": [{"by": "이름", "param": "칸 이름", "value": 숫자, "why": "..."}]}')
        j = _ask(prompt, ai_fn) or {}
        rec["opinions"] = [{"by": str(o.get("by") or "")[:20], "text": str(o.get("text") or "")[:200]} for o in (j.get("opinions") or []) if isinstance(o, dict)][:10]
        rec["proposals"] = [p for p in (clean_proposal(x, c) for x in (j.get("proposals") or [])[:MAX_DAY_PROPOSALS]) if p]
        rec["seeded"] = _seed(c, market, rec["proposals"], "회의", "장 마감 회의")
    flag = "🇺🇸 미장" if market == "US" else "🇰🇷 국장"
    lv = e.get("live") or {}
    msg = (f"🧑‍🏫 {flag} 장 마감 회의 — 후보 {e.get('n', 0)}개"
           + (f" · 실전 판단 {lv.get('n', 0)}개 {lv['avg']:+.2f}% vs 전부 {e['all_avg']:+.2f}%" if lv.get("avg") is not None and e.get("all_avg") is not None else "")
           + (f" · 놓친 큰 상승 {e['missed']['n']}개" if (e.get("missed") or {}).get("n") else "")
           + (f" · 의견 {len(rec['opinions'])}개" if rec["opinions"] else "")
           + (f" · 제안 {len(rec['proposals'])}개 → 그림자 시험 {rec['seeded']}개" if rec["proposals"] else ""))
    rec["message"] = msg
    d = load(market)
    d["days"] = (d["days"] + [rec])[-30:]
    d["proposals"] = (d["proposals"] + [{**p, "day": day, "src": "회의"} for p in rec["proposals"]])[-80:]
    store.save(_file(market), d)
    return {"ok": True, **rec}


def _shadow_result(market: str, p: dict) -> str:
    """제안을 넣은 그림자 조합의 지금 성적 (있으면)"""
    try:
        from . import shadow
        with shadow._lock:
            sd = shadow._load(market)
        for v in sd["variants"]:
            if p["label"] in str(v.get("origin", "")) and f"{p['value']:g}" in str(v.get("origin", "")):
                fin = shadow._fin(v)
                return f"그림자 {len(fin)}건" + (f" 평균 {shadow._avg(fin):+.2f}%" if fin else "")
    except Exception:
        pass
    return "그림자 기록 없음"


def weekend_debate(c: dict, market: str, ai_fn=None) -> dict:
    """한 주 제안 + 그림자 성적 → 최대 3라운드 토론 → 2명↑ 찬성 최대 3개 그림자에"""
    d = load(market)
    since = (datetime.now(KST) - timedelta(days=7)).strftime("%Y-%m-%d")
    props = [p for p in d["proposals"] if p.get("day", "") >= since]
    days = [x for x in d["days"] if x.get("day", "") >= since]
    t = _teachers(market)
    if not ai_fn or not t or (not props and not days):
        return {"ok": False, "message": "토론할 제안·기록이 없어요"}
    names = [a.get("name", i) for i, a in list(t.items())[:10]]
    week = "\n".join(f"- {x['day']}: {x.get('message', '')}" for x in days[-7:])
    plist = "\n".join(f"P{i + 1}. {p['label']} → {p['value']:g} ({p['by']}: {p['why'][:80]}) — {_shadow_result(market, p)}" for i, p in enumerate(props[-15:]))
    from . import shadow
    params = ", ".join(f"{k}({shadow.LABEL[k]})" for k in shadow.GRID)
    transcript: list[str] = []
    last: dict = {}
    for rnd in range(1, ROUNDS + 1):
        prompt = (f"주식 자동매매 주말 토론 {rnd}/{ROUNDS}라운드. 선생: {', '.join(names)}.\n[이번 주 장 마감 회의]\n{week}\n"
                  f"[이번 주 제안과 그림자 가상 성적]\n{plist or '(없음)'}\n"
                  + ("[앞 라운드 발언]\n" + "\n".join(transcript[-12:]) + "\n" if transcript else "")
                  + "선생마다 한 줄: 앞 발언에 반박하거나 동의하고, 다음 주에 시험할 변경을 고르세요 (위 제안 번호 'P3' 또는 새 제안). "
                  f"새 제안은 칸({params}) + 숫자. 근거는 위 숫자만. 서로 다른 의견이 없으면 done true.\n"
                  '형식: {"turns": [{"by": "이름", "text": "...", "pick": ["P1"], "new": [{"param": "...", "value": 숫자, "why": "..."}]}], "done": false}')
        j = _ask(prompt, ai_fn)
        if not j:
            break
        last = j
        for tt in (j.get("turns") or [])[:10]:
            if isinstance(tt, dict):
                transcript.append(f"[{rnd}] {str(tt.get('by') or '')[:20]}: {str(tt.get('text') or '')[:200]}")
        if j.get("done"):
            break
    votes: dict = {}
    pool = {f"P{i + 1}": p for i, p in enumerate(props[-15:])}
    for tt in (last.get("turns") or []):
        if not isinstance(tt, dict):
            continue
        for k in tt.get("pick") or []:
            if str(k) in pool:
                votes.setdefault(str(k), set()).add(str(tt.get("by")))
        for x in tt.get("new") or []:
            p = clean_proposal({**x, "by": tt.get("by")}, c) if isinstance(x, dict) else None
            if p:
                key = f"{p['param']}={p['value']:g}"
                pool.setdefault(key, p)
                votes.setdefault(key, set()).add(str(tt.get("by")))
    chosen = sorted((k for k, v in votes.items() if len(v) >= 2), key=lambda k: -len(votes[k]))[:MAX_WEEK_PICKS]
    picks = [pool[k] for k in chosen]
    seeded = _seed(c, market, picks, "주말토론", "주말 토론")
    wk = datetime.now(KST).strftime("%G-W%V")
    msg = (f"🗣️ 주말 토론 {len(transcript)}발언 · 2명↑ 찬성 {len(picks)}개 → 그림자 시험 {seeded}개"
           + (": " + ", ".join(f"{p['label']} {p['value']:g}" for p in picks) if picks else ""))
    d = load(market)
    d["weeks"] = (d["weeks"] + [{"week": wk, "transcript": transcript[-40:], "picks": picks, "message": msg}])[-12:]
    store.save(_file(market), d)
    return {"ok": True, "message": msg, "transcript": transcript, "picks": picks}


def post(market: str, title: str, lines: list[str]) -> str | None:
    """회의 기록을 채팅 새 대화로"""
    try:
        from . import agents as ag
        from . import web
        conv = web.new_conv(title)
        conv["id"] += f"-council{market}"
        conv["agent"] = ag.TRADER
        conv["messages"].append({"role": "assistant", "agent": ag.TRADER, "model": "", "sources": [], "drafts": [], "steps": [], "content": "\n".join(lines)})
        with web.CONV_LOCK:
            web.save_conv(conv)
        return conv["id"]
    except Exception:
        return None


def day_close_text(r: dict) -> list[str]:
    lines = [r.get("message", ""), "", "**숫자 근거**", evidence_text(r.get("evidence") or {})]
    if r.get("opinions"):
        lines += ["", "**선생 의견**", *[f"- {o['by']}: {o['text']}" for o in r["opinions"]]]
    if r.get("proposals"):
        lines += ["", "**제안 (실전엔 바로 안 씀 → 그림자 가상 매매로 시험)**", *[f"- {p['label']} → {p['value']:g} ({p['by']}: {p['why']})" for p in r["proposals"]]]
    return lines


# ---------- 월요일 요약 ----------

def _wk_file():
    return COMPANY_DIR / "_cache" / "council_week.json"


def monday_due(now: datetime | None = None) -> bool:
    now = now or datetime.now(KST)
    if now.weekday() != 0 or now.hour < 8:
        return False
    return store.load(_wk_file(), lambda: {}).get("week") != now.strftime("%G-W%V")


def weekly_summary(markets: list[str]) -> str:
    from . import autotrade as at
    from . import extras, gates, student
    since = (datetime.now(KST) - timedelta(days=7)).strftime("%Y-%m-%d")
    out = ["🗓️ 월요일 한 주 요약 (지난 7일)"]
    for m in markets:
        flag = "🇺🇸 미장" if m == "US" else "🇰🇷 국장"
        out.append(f"\n{flag}")
        try:
            with at.in_market(m):
                c = at.config()
                s = at.state()
                fx = 1.0 if m == "KR" else at.usd_krw(c)
                sc = extras.scorecard(m, "live" if c["mode"] == "live" else "paper", fx, float((s.get("month") or {}).get("start") or 0), s.get("orders", []))
                out.append(extras.scorecard_text(m, sc))
        except Exception as e:
            out.append(f"성적표 실패 {type(e).__name__}")
        try:
            out.append(student.text(m)[:300])
        except Exception:
            pass
        d = load(m)
        days = [x for x in d["days"] if x.get("day", "") >= since]
        lv = [x["evidence"]["live"]["avg"] for x in days if ((x.get("evidence") or {}).get("live") or {}).get("avg") is not None]
        al = [x["evidence"]["all_avg"] for x in days if (x.get("evidence") or {}).get("all_avg") is not None]
        if days:
            out.append(f"🧑‍🏫 장 마감 회의 {len(days)}번" + (f" · 실전 판단 하루 평균 {st.fmean(lv):+.2f}% vs 전부 샀다면 {st.fmean(al):+.2f}%" if lv and al else ""))
        props = [p for p in d["proposals"] if p.get("day", "") >= since]
        if props:
            out.append(f"💡 제안 {len(props)}개: " + " · ".join(f"{p['label']} {p['value']:g} ({_shadow_result(m, p)})" for p in props[-5:]))
        if d["weeks"]:
            out.append(d["weeks"][-1].get("message", ""))
        try:
            from . import shadow
            with shadow._lock:
                pr = [x for x in shadow._load(m)["promotions"] if str(x.get("t", ""))[:10] >= since]
            if pr:
                out.append("🔁 규칙 교체: " + " · ".join(x.get("diff", "") for x in pr[-3:]))
        except Exception:
            pass
    try:
        out.append("\n" + gates.text(at.config()))
    except Exception:
        pass
    return "\n".join(out)


def monday_run(markets: list[str], send=None) -> str:
    store.save(_wk_file(), {"week": datetime.now(KST).strftime("%G-W%V"), "t": datetime.now(KST).isoformat(timespec="seconds")})   # 먼저 표시 (두 번 안 보냄)
    msg = weekly_summary(markets)
    if send:
        send(msg[:3800])
    return msg
