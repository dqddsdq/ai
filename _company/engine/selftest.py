"""🧪 자체 점검 — 돈과 안전에 관련된 핵심 규칙이 그대로인지 확인 (인터넷·토스·AI 없이, 몇 초).

  python -m engine selftest

자기 개선이 코드를 바꿀 때도 적용 전에 자동으로 돌려서, 하나라도 실패하면 적용하지 않아요.
기록 파일(_cache)은 건드리지 않아요 (임시 폴더만 씀).
"""

from __future__ import annotations

import json
import tempfile
import traceback
from pathlib import Path

CASES = []


def case(fn):
    CASES.append(fn)
    return fn


def _cfg(**kw) -> dict:
    from . import autotrade as at
    return {**at.DEFAULTS, **kw}


# ── 안전 ────────────────────────────────────────────────
@case
def 토스_쓰기는_주문_생성_취소만():
    from . import toss
    ok = ["/api/v1/orders", "/api/v1/orders/abc-123/cancel"]
    bad = ["/api/v1/orders/abc/modify", "/api/v1/transfers", "/api/v1/withdraw", "/api/v1/accounts/1/transfer",
           "/api/v1/orders/../transfers", "/api/v1/orders/abc/cancel/x"]
    assert all(toss.WRITE_ALLOWED.match(p) for p in ok)
    assert not any(toss.WRITE_ALLOWED.match(p) for p in bad), [p for p in bad if toss.WRITE_ALLOWED.match(p)]


@case
def 자기개선_보호_파일():
    from . import improve
    need = {".env", "engine/toss.py", "engine/improve.py", "engine/tools.py", "engine/guard.py", "engine/__init__.py",
            "engine/__main__.py", "engine/notify.py", "engine/selftest.py", "engine/gitsync.py", "_shared/autotrade.json", "_shared/tools_catalog.json"}
    assert need <= improve.PROTECTED, need - improve.PROTECTED


@case
def 텔레그램으로_실전_못_켬():
    from . import autotrade as at
    from . import notify
    calls = []
    orig = at.save_config, at.emergency_stop
    at.save_config = lambda new, **k: (calls.append(new), {"ok": True})[1]
    at.emergency_stop = lambda: (calls.append("STOP"), {"message": "x"})[1]
    try:
        for t in ("/실전", "/live", "실전 켜", "/mode live"):
            notify._handle(t)
        assert not any(isinstance(c, dict) and c.get("mode") == "live" for c in calls), calls
        notify._handle("/가상"); notify._handle("/끄기")
        assert calls[-2:] == [{"mode": "paper"}, {"mode": "off"}], calls
    finally:
        at.save_config, at.emergency_stop = orig


LOCKED_PY = {"toss.py", "selftest.py", "improve.py", "tools.py", "notify.py", "guard.py", "__init__.py", "__main__.py"}


def scan_source(src: str, name: str = "?") -> list[str]:
    """토스 우회 검사: 토스 주소·헤더 직접 쓰기, toss 모듈 내부(_token·_post·_http 등) 접근, toss 함수 바꿔치기"""
    import ast
    bad = []
    tree = ast.parse(src)
    alias = {"toss"}
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom):
            mod = n.module or ""
            for a in n.names:
                if a.name == "toss":
                    alias.add(a.asname or "toss")
                if mod.endswith("toss") and (a.name == "*" or (a.name.startswith("_") and a.name != "_get")):
                    bad.append(f"{name}:{n.lineno} toss 내부 가져오기 ({a.name})")
        elif isinstance(n, ast.Import):
            for a in n.names:
                if a.name.endswith(".toss") or a.name == "toss":
                    alias.add(a.asname or a.name.split(".")[-1])
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and ("tossinvest" in n.value.lower()):
            bad.append(f"{name}:{n.lineno} 토스 주소·헤더 직접 사용")
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and ("ledger" in n.value.lower() or "toss_token" in n.value.lower()):
            bad.append(f"{name}:{n.lineno} 봇 장부·토큰 파일 직접 접근")
        elif isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id in alias:
            if n.attr.startswith("_") and n.attr != "_get":
                bad.append(f"{name}:{n.lineno} toss.{n.attr} 접근")
            if isinstance(n.ctx, (ast.Store, ast.Del)):
                bad.append(f"{name}:{n.lineno} toss.{n.attr} 바꿔치기")
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in ("getattr", "setattr", "delattr", "vars") \
                and n.args and isinstance(n.args[0], ast.Name) and n.args[0].id in alias:
            bad.append(f"{name}:{n.lineno} {n.func.id}(toss, …)")
        elif isinstance(n, ast.Constant) and n.value == "sys.modules":
            pass
        elif isinstance(n, ast.Attribute) and n.attr == "modules" and isinstance(n.value, ast.Name) and n.value.id == "sys":
            bad.append(f"{name}:{n.lineno} sys.modules 조작")
    return bad


@case
def 엔진_코드는_토스를_우회하지_않음():
    base = Path(__file__).resolve().parent
    bad = []
    for p in sorted(base.rglob("*.py")):
        if p.name in LOCKED_PY and p.parent == base or "__pycache__" in p.parts:
            continue
        bad += scan_source(p.read_text(encoding="utf-8"), p.relative_to(base.parent).as_posix())
    assert not bad, bad[:5]
    # 검사기 자체도 확인
    assert scan_source("from . import toss\ntoss._token()")
    assert scan_source("from . import toss as t\nt._post('/x', {})")
    assert scan_source("from .toss import _http")
    assert scan_source("from . import toss\ntoss.place_limit_order = None")
    assert scan_source("import urllib\nu='https://openapi.TOSSINVEST.com'")
    assert scan_source("from . import toss\ngetattr(toss, '_tok')")
    assert scan_source("open('_cache/toss_ledger.json', 'w')")
    assert not scan_source("from . import toss\ntoss._get('/api/v1/stocks')\ntoss.prices(['A'])")


@case
def 채팅으로_실전_못_켬_정지_못_풂():
    from . import autotrade as at
    acts = at.find_actions("[[TRADE_MODE: live | 수익]] [[TRADE_SET: mode=live | x]] [[TRADE_SET: halted_today= | x]]")
    assert not acts, acts
    assert not at.apply_action({"type": "mode", "value": "live"})["ok"]
    assert not at.apply_action({"type": "set", "param": "mode", "value": "live"})["ok"]
    assert not at.apply_action({"type": "unhalt"})["ok"]
    assert "unhalt" not in at.LABELS and "mode" in at.DEFAULTS


@case
def 설정_허용_범위():
    """손실 한도·손절·주문 수 같은 안전 범위를 넓히지 못하게 (매매 코드가 바뀌어도)"""
    from . import autotrade as at
    limit = {"stop_loss_pct": 50, "max_daily_loss_pct": 50, "loss_pct_max": 50, "stop_max": 30, "limit_max_mult": 20,
             "max_orders_per_day": 100, "pick_count": 100, "focus_max_pct": 100, "ai_max_per_hour": 600}
    for k, hi in limit.items():
        assert k in at.NUMS and at.NUMS[k][1] <= hi, (k, at.NUMS.get(k))
    assert at.DEFAULTS["mode"] != "live" and at.CHOICES["mode"] == ("off", "paper", "live")


@case
def GitHub_동기화는_코드만():
    """키·학습 기록·설정·대화는 GitHub 에 절대 안 올라감 (올릴 폴더가 코드뿐이고, 섞이면 빼냄)"""
    from . import gitsync
    for p in gitsync.SYNC_PATHS:
        assert not any(n in p for n in gitsync.NEVER), p
        assert p.startswith(("_company/engine", "_company/tests")) or p.startswith("_company/_agents/trader/") or p in ("_company/requirements.txt", "_company/reports"), p
    # 📊 성적 요약(사장님 허락: % 만): 금액·잔고·수량·가격·계좌·토큰은 빠져야 함
    from . import perfreport
    dirty = {"cash_krw": 1, "qty": 3, "nested": [{"price": 9, "avg": 1.5, "note": "현금 1,234,000원 남음"}], "account_seq": 7, "token": "x", "pnl": 2.1}
    cl = perfreport._clean(dirty)
    assert "cash_krw" not in cl and "qty" not in cl and "account_seq" not in cl and "token" not in cl and cl["pnl"] == 2.1, cl
    assert "price" not in cl["nested"][0] and "원" not in cl["nested"][0]["note"] and cl["nested"][0]["avg"] == 1.5, cl
    for n in (".env", "_cache/", "autotrade.json", "sessions/", "memory.md"):
        assert n in gitsync.NEVER, n


@case
def 폰_접속은_같은_와이파이_PIN_만():
    """개인정보 보호: 앱 화면은 이 PC 나 같은 와이파이(사설 IP)에서만, 폰은 PIN, 다른 사이트의 몰래 요청은 차단"""
    import inspect
    from . import web
    assert web._private_ip("192.168.0.5") and web._private_ip("10.1.2.3") and web._private_ip("172.16.0.9")
    assert not web._private_ip("8.8.8.8") and not web._private_ip("1.2.3.4")
    src = inspect.getsource(web)
    for need in ('"X-Company-AI"', "secrets_eq(", "PIN", '"127.0.0.1"'):
        assert need in src, f"web.py 에서 보안 장치({need})가 빠졌어요"
    assert '"0.0.0.0" if ip else "127.0.0.1"' in src, "폰 접속을 안 켰는데 외부에 열리면 안 돼요"


@case
def 키는_화면_기록에_안_나옴():
    """개인정보·키: .env 의 값이 화면용 도구 목록·진단에 그대로 나가지 않게"""
    import os
    from . import tools
    os.environ["TOSS_CLIENT_SECRET"] = os.environ.get("TOSS_CLIENT_SECRET") or "tssk_selftest_secret_value"
    secret = os.environ["TOSS_CLIENT_SECRET"]
    try:
        dump = json.dumps(tools.overview() if hasattr(tools, "overview") else {}, ensure_ascii=False)
    except Exception:
        dump = ""
    assert secret not in dump
    if secret == "tssk_selftest_secret_value":
        os.environ.pop("TOSS_CLIENT_SECRET", None)


@case
def 미수_신용_안씀():
    """현금보다 큰 매수는 토스에 보내기 전에 막히고, 미수·신용 한도는 아예 안 넘어옴"""
    from . import toss
    sent = []
    orig = toss._get, toss._post, toss.TOKEN_CACHE
    tmpd = tempfile.mkdtemp()
    toss.TOKEN_CACHE = Path(tmpd) / "t.json"
    (Path(tmpd) / "toss_ledger.json").write_text('{"v": 1, "seed": {"AAPL": 5}, "orders": {}}')
    toss._get = lambda path, account=False, **kw: {"cashBuyingPower": "100", "marginBuyingPower": "100000", "creditLimit": "9", "currency": kw.get("currency")}
    toss._post = lambda path, body: (sent.append(body), {"orderId": f"x{len(sent)}"})[1]
    try:
        bp = toss.buying_power("USD")
        assert set(bp) == {"cashBuyingPower", "currency"}, bp
        try:
            toss.place_limit_order("AAPL", "BUY", 1, 150, "t1")
            raise AssertionError("현금보다 큰 매수가 통과됨")
        except toss.TossError:
            pass
        assert not sent
        toss.place_limit_order("AAPL", "BUY", 1, 90, "t2")
        toss.place_limit_order("AAPL", "SELL", 5, 150, "t3")   # 매도는 현금 확인 없음
        assert len(sent) == 2
    finally:
        toss._get, toss._post, toss.TOKEN_CACHE = orig


# ── 비용·체결 ──────────────────────────────────────────
@case
def 수수료_세금():
    from . import tradelearn as tl
    c = _cfg(fee_us_pct=0.1, fee_kr_pct=0.015, tax_kr_pct=0.18)
    assert abs(tl.rt_cost(c, "US") - 0.2) < 1e-9
    assert abs(tl.rt_cost(c, "KR") - (0.03 + 0.18)) < 1e-9
    assert tl.side_cost(c, "KR", "BUY") < tl.side_cost(c, "KR", "SELL")


@case
def 가상_체결은_불리하게_지정가보다_나쁘진_않게():
    from . import tradelearn as tl
    c = _cfg(sim_slip_pct=0.2)
    assert abs(tl.fill_px(c, 100, "BUY") - 100.2) < 1e-9
    assert abs(tl.fill_px(c, 100, "SELL") - 99.8) < 1e-9
    assert tl.fill_px(c, 100, "BUY", limit=100.1) == 100.1      # 지정가 이상으로는 안 삼
    assert tl.fill_px(c, 100, "SELL", limit=99.9) == 99.9       # 지정가 이하로는 안 팜
    assert tl.fill_px(c, 100, "BUY", limit=101) > 100           # 지정가 여유 있으면 현재가+미끄러짐


@case
def 확신할_때만_몰아넣기():
    from . import autotrade as at
    c = _cfg(focus_max_pct=50, focus_min_samples=20, focus_min_ev_pct=2)
    assert at.focus_ok({"n": 25, "ev": 2.5}, c)
    assert not at.focus_ok({"n": 10, "ev": 5}, c)          # 표본 부족 → 분산
    assert not at.focus_ok({"n": 40, "ev": 1.0}, c)        # 기대 수익 부족 → 분산
    assert not at.focus_ok({"n": 40, "ev": 5}, {**c, "focus_max_pct": 0})   # 꺼짐


@case
def 사장님_주식_주문은_안_건드림():
    """봇 장부(잠긴 토스 파일): 팔기는 봇이 산 체결 수량까지만, 취소는 봇이 낸 주문만"""
    from . import toss
    orig = toss._get, toss._post, toss.TOKEN_CACHE
    tmpd = Path(tempfile.mkdtemp())
    toss.TOKEN_CACHE = tmpd / "t.json"
    orders = {}

    def fake_get(path, account=False, **kw):
        if path.startswith("/api/v1/orders/"):
            return orders[path.split("/")[4]]
        return {"cashBuyingPower": "100000"}

    def fake_post(path, body):
        if path.endswith("/cancel"):
            return {"ok": True}
        oid = f"o{len(orders) + 1}"
        orders[oid] = {"status": "PENDING", "execution": {"filledQuantity": "0"}}
        return {"orderId": oid}
    toss._get, toss._post = fake_get, fake_post
    try:
        def blocked(fn, *a):
            try:
                fn(*a)
                return False
            except toss.TossError:
                return True
        assert blocked(toss.place_limit_order, "TSLA", "SELL", 1, 100, "a")           # 봇이 안 산 종목(사장님 주식) 매도 막힘
        toss.place_limit_order("TSLA", "BUY", 3, 100, "b")                               # 봇 매수 3주 (아직 미체결)
        assert blocked(toss.place_limit_order, "TSLA", "SELL", 1, 100, "c")           # 체결 전엔 못 팖
        orders["o1"] = {"status": "FILLED", "execution": {"filledQuantity": "3"}}
        assert blocked(toss.place_limit_order, "TSLA", "SELL", 4, 100, "d")           # 산 것보다 많이 못 팖 (사장님 주식 섞여 있어도)
        toss.place_limit_order("TSLA", "SELL", 2, 100, "e")                              # 2주 매도 걸어 둠
        assert toss.bot_sellable("TSLA") == 1                                            # 걸린 매도는 빼고 계산
        assert blocked(toss.place_limit_order, "TSLA", "SELL", 2, 100, "f")
        assert blocked(toss.cancel_order, "manual123")                                   # 사장님이 낸 주문 취소 막힘
        toss.cancel_order("o2")                                                          # 봇 주문은 취소 가능
        orders["o2"] = {"status": "CANCELED", "execution": {"filledQuantity": "1"}}
        assert toss.bot_sellable("TSLA") == 2                                            # 1주만 팔리고 취소 → 2주 남음
    finally:
        toss._get, toss._post, toss.TOKEN_CACHE = orig


@case
def 공시_악재_판정():
    from . import news
    k = news.classify_kr(["주요사항보고서(유상증자결정)", "전환사채권발행결정", "주권매매거래정지해제", "무상증자결정",
                          "단일판매ㆍ공급계약체결", "임원ㆍ주요주주특정증권등소유상황보고서", "감자결정", "상장폐지사유발생"])
    assert k["bad"] == ["주요사항보고서(유상증자결정)", "전환사채권발행결정", "감자결정", "상장폐지사유발생"], k
    assert k["items"] == ["주권매매거래정지해제", "무상증자결정", "단일판매ㆍ공급계약체결"], k
    u = news.classify_us([{"form": "424B5"}, {"form": "8-K", "items": "3.01"}, {"form": "8-K", "items": "2.02,9.01"},
                          {"form": "4"}, {"form": "S-3"}, {"form": "8-K", "items": "1.01"}])
    assert len(u["bad"]) == 3 and len(u["items"]) == 2, u
    assert news.note({"ok": True, "src": "SEC", "bad": [], "items": []}).endswith("급등 이유 모름)")
    assert news.note({"ok": False}) == ""
    rss = "<rss><channel><item><title>삼성전자, 신고가</title></item><item><title>삼성전자, 신고가</title></item><item><title>B</title></item></channel></rss>"
    assert news.parse_rss(rss) == ["삼성전자, 신고가", "B"]
    n = news.note({"ok": True, "src": "DART", "bad": [], "items": [], "heads": ["삼성전자, 신고가"]})
    assert "뉴스: 삼성전자" in n and "이유 모름" not in n


@case
def 공시_확인이_느려도_매매가_안_멈춤():
    import time
    from . import news
    orig = news.check
    news.check = lambda sym, m: (time.sleep(2), {"ok": True, "bad": [], "items": []})[1]
    try:
        t0 = time.time()
        r = news.peek("ZZZTEST", "US")
        assert r.get("pending") and time.time() - t0 < 0.5, r

        def fake(sym, m):   # 빠른 종목은 0.2초 · 느린 종목은 3초
            time.sleep(0.2 if sym == "ZZFAST" else 3)
            with news._lock:
                news._mem[f"{m}:{sym}"] = (time.time(), {"ok": True, "bad": [], "items": []})
        news.check = fake
        t0 = time.time()
        g = news.peek_many(["ZZFAST", "ZZSLOW"], "US", wait=1.0)
        assert g["ZZFAST"].get("ok") and g["ZZSLOW"].get("pending") and time.time() - t0 < 1.5, g
    finally:
        news.check = orig
        for k in ("US:ZZZTEST", "US:ZZFAST", "US:ZZSLOW"):
            news._mem.pop(k, None)


# ── 매도 규칙 ──────────────────────────────────────────
@case
def 단타_매도_규칙():
    from . import autotrade as at
    c = _cfg(stop_loss_pct=3, partial_tp_pct=4, partial_tp_ratio=0.5, trail_pct=4, trail_wide_after_pct=10, trail_wide_pct=6,
             limit_slip_pct=0.5)
    s = lambda price, high, mins=100, part=False: at.signal_surge(price, 10, 100, high, mins, False, c, partial_done=part)[0]  # noqa: E731
    assert s(96.9, 100) == "SELL"                      # 손절
    assert s(104.2, 104.2) == "SELL_PART"              # 나눠 팔기
    assert s(100.5, 104.4, part=True) == "SELL"        # 나눠 판 뒤 본전 정리
    assert s(100.1, 104.4) == "SELL"                   # 무장된 고점 대비 하락 (YMAT 사례: +4.4% → 평단 근처)
    assert s(101, 103) == "HOLD"                       # 최고 +3% → 아직 무장 전
    assert s(106, 111, part=True) == "HOLD"                    # +11% 뒤엔 넓은 기준(-6%) → -4.5% 는 유지
    assert s(104, 111, part=True) == "SELL"                    # -6.3% → 매도
    assert s(101, 101, mins=375) == "SELL"             # 마감 15분 전 정리
    assert at.signal_surge(100, 0, 0, 0, 400, True, c)[0] == "HOLD"   # 마감 30분 전엔 새로 안 삼


@case
def AI_익절_모드():
    """익절 규칙만 꺼지고 손절·마감 정리는 그대로, 안전장치(+3% → +0.3%)는 꼭 작동"""
    from . import autotrade as at
    c = _cfg(stop_loss_pct=3, partial_tp_pct=4, partial_tp_ratio=0.5, trail_pct=4, trail_wide_after_pct=10, trail_wide_pct=6,
             limit_slip_pct=0.5, ai_tp_guard_peak=3, ai_tp_guard_floor=0.3)
    nt = at._no_tp(c)
    s = lambda price, high, mins=100: at.signal_surge(price, 10, 100, high, mins, False, nt)[0]  # noqa: E731
    assert s(104.2, 104.2) == "HOLD" and s(100.1, 104.4) == "HOLD"   # 익절 규칙은 꺼짐
    assert s(96.9, 100) == "SELL" and s(101, 101, mins=375) == "SELL"   # 손절·마감 정리는 그대로
    assert at.tp_guard(100, 103.5, 100.2, c) and not at.tp_guard(100, 103.5, 101, c) and not at.tp_guard(100, 102, 100, c)
    assert at.signal_swing([100.0] * 30, 93.9, 1, 100, 100, 2, {**at._no_tp(_cfg(swing_stop_pct=6))})[0] == "SELL"
    assert "ai_take_profit" in at.CHOICES and at.DEFAULTS["ai_take_profit"] != "on"   # 처음부터 AI 에 맡기지 않음


@case
def 두_AI_장부_분리():
    """가상 AI 는 절대 실전 주문 못 냄 · 같은 장부면 몫으로 나눔 · 채팅으로 AI 실전 켜기 불가"""
    from . import autotrade as at
    c = _cfg(mode="live", lane_swing_mode="live", lane_surge_mode="paper", lane_share_surge=50)
    assert at.lane_live(c, "swing") and not at.lane_live(c, "surge")
    assert at.lane_book(c, "surge") == "paper" and at.lane_share(c, "swing") == 1.0 and at.lane_share(c, "surge") == 1.0
    c2 = {**c, "lane_surge_mode": "live", "lane_share_surge": 30}
    assert at.lane_live(c2, "surge") and abs(at.lane_share(c2, "surge") - 0.3) < 1e-9 and abs(at.lane_share(c2, "swing") - 0.7) < 1e-9
    c3 = {**c, "mode": "paper", "lane_surge_mode": "live"}
    assert not at.lane_live(c3, "surge") and not at.lane_live(c3, "swing")   # 전체가 가상이면 둘 다 가상
    assert not at.find_actions("[[TRADE_SET: lane_surge_mode=live | x]]")
    assert at.find_actions("[[TRADE_SET: lane_surge_mode=paper | x]]")
    assert not at.apply_action({"type": "set", "param": "lane_swing_mode", "value": "live"})["ok"]
    assert at.PERSONA["surge"] != at.PERSONA["swing"]


@case
def 추가_관문은_사는_것만_줄임():
    """시장 분위기·시간대·업종·토스 장애 관문: 사는 것만 줄이고 0~1 배수 · 백업에 토큰 안 들어감 · 교체 기준은 조합 많을수록 엄격"""
    from . import extras
    c = _cfg(regime_on=True, regime_half_pct=1.5, regime_stop_pct=3, tod_filter=False, max_per_sector=0)
    orig = extras.index_change
    try:
        for ch, want in ((-0.5, 1.0), (-2.0, 0.5), (-3.5, 0.0)):
            extras.index_change = lambda m, ch=ch: ch
            assert extras.regime("US", c)[0] == want, (ch, extras.regime("US", c))
        extras.index_change = lambda m: -9.0
        assert extras.buy_gate("A", "swing", 100, "US", [], c)[0] == 1.0   # 스윙은 지수 관문 안 받음
    finally:
        extras.index_change = orig
    extras._fail.pop("ZZ", None)
    for _ in range(3):
        extras.toss_fail("ZZ", "x")
    assert extras.degraded("ZZ") and extras.buy_gate("A", "swing", 100, "ZZ", [], c)[0] == 0.0
    extras.toss_ok("ZZ")
    assert not extras.degraded("ZZ")
    assert extras.slip_cfg({"sim_slip_pct": 0.1}, spread=1.0)["sim_slip_pct"] == 0.5
    assert extras.slip_cfg({"sim_slip_pct": 0.3}, spread=0.2)["sim_slip_pct"] == 0.3
    assert extras.promote_edge(10) < extras.promote_edge(80)
    import inspect
    src = inspect.getsource(extras.daily_backup)
    assert "toss.TOKEN_CACHE.name" in src, "백업에 토스 토큰이 들어가면 안 돼요"


@case
def 켜기끄기_설정은_전부_저장됨():
    from . import autotrade as at
    import inspect
    src = inspect.getsource(getattr(at, "_save_config", at.save_config))
    assert "isinstance(v, bool)" in src, "새로 추가한 켜기/끄기 설정이 저장 목록에서 빠지면 안 돼요"


@case
def 원인별_수정_분류():
    from . import fixloop
    p = {"stop_loss_pct": 3, "trail_pct": 4, "surge_volume_ratio": 3}
    ts = [{"ret": -4, "mfe": 0.1, "why": "손절", "pre": False, "ratio": 6, "minute": 30},
          {"ret": -1, "mfe": 4.0, "why": "고점 대비", "pre": False, "ratio": 6, "minute": 30},
          {"ret": 2, "mfe": 3.0, "why": "익절", "pre": True, "ratio": 1, "minute": -30}]
    cs = fixloop.causes(ts, p)
    assert cs[0]["cause"] == "사자마자 떨어짐" and cs[0]["loss_share"] == 80, cs
    assert any(c["cause"] == "이익을 돌려줌" for c in cs)


@case
def 자동_규칙_변경은_하루_1번():
    import time as _t
    from . import extras
    from . import store
    with tempfile.TemporaryDirectory() as d:
        orig = extras.RULE_LOG
        extras.RULE_LOG = Path(d) / "rule.json"
        try:
            assert extras.rule_gate(["stop_loss_pct"])[0]
            extras.rule_record({"stop_loss_pct": 3}, {"stop_loss_pct": 3.5})
            assert extras.rule_gate(["trail_pct"])[0]                       # 같은 자동 조정(3분 안)은 한 번으로 침
            dd = store.load(extras.RULE_LOG); dd["items"][0]["ts"] = _t.time() - 600; store.save(extras.RULE_LOG, dd)
            assert not extras.rule_gate(["trail_pct"])[0]                   # 오늘 또 바꾸려면 막힘
            assert extras.rule_gate(["mode", "lane_share_surge"])[0]        # 안전·배분은 예외
        finally:
            extras.RULE_LOG = orig


@case
def AI_생존전_가상_공부와_상위_실전_자격():
    import re as _re
    from . import arena
    src = (Path(arena.__file__)).read_text(encoding="utf-8")
    code = "\n".join(x for x in src.splitlines() if not x.strip().startswith("#") and '"""' not in x)
    assert not _re.search(r"place_limit_order|cancel_order|toss\.", code), "AI 리그가 주문·토스를 직접 부름"
    with tempfile.TemporaryDirectory() as d:
        orig = arena._file
        arena._file = lambda m: Path(d) / f"arena_{m}.json"
        try:
            c = {"arena_on": True, "arena_size": 3, "arena_ai_per_day": 10, "arena_min_trades": 4, "monthly_target_pct": 5, "pick_count": 3}
            dd = arena.load("US", 3); ids = [a["id"] for a in dd["alive"]]; arena._save("US", dd)
            assert len(ids) == 3
            cd = {"style": "surge", "reason": "t", "est": {"p": 0.5, "ev": 0.1}}
            for i in range(5):   # 0번은 매번 사서 +5%, 1번은 사서 -5%, 2번은 안 삼
                sym = f"S{i}"
                arena.step(c, "US", {sym: cd}, {sym: {"price": 100.0}}, 30, "D", ai_fn=lambda p: {ids[0]: True, ids[1]: True})
                for _ in range(50):
                    if not arena._pending:
                        break
                    import time as _t; _t.sleep(0.05)
                dd = arena.load("US")
                assert sym in dd["alive"][0]["pos"] and sym in dd["alive"][1]["pos"] and sym not in dd["alive"][2]["pos"]
                dd["alive"][1]["pos"][sym]["px"] = 105.0 / 0.94
                arena._save("US", dd)
                arena.step(c, "US", {}, {sym: {"price": 105.0}}, 40, "D")      # 0번 +5% 익절 · 1번 -6% 손절
            sc = {a["id"]: arena.score(a) for a in arena.load("US")["alive"]}
            assert sc[ids[0]]["n"] == 5 and sc[ids[0]]["avg"] > 0 and sc[ids[1]]["avg"] < 0 and sc[ids[2]]["n"] == 0
            msg = arena.evolve(c, "US")
            dd = arena.load("US")
            assert len(dd["alive"]) == 3, ("탈락 없이 전원 남아야 함", msg)
            assert dd["live"] == [ids[0]], ("성적 플러스인 0번만 실전 자격", dd.get("live"), msg)   # 1번(마이너스)·2번(거래 없음)은 가상
            assert "성적 발표" in msg and arena.champion_text("US")
            vs_, who_ = arena.live_vote("US", "D", "S0")
            assert vs_ == "yes" and (who_["id"], who_["name"], who_["rank"]) == (ids[0], dd["alive"][0]["name"], 1), (vs_, who_)
            assert who_["size"] == 1.0, ("실전 자격 1명이 찬성하면 금액 그대로", who_)
            dd["alive"][0]["trades"] += [{"sym": f"Z{j}", "day": "D", "ret": -9.0, "why": "t", "mins": 1, "t": ""} for j in range(6)]
            arena._save("US", dd)
            assert arena.recheck(c, "US") and arena.load("US")["live"] == [], "성적 떨어지면 바로 자격 내림"
        finally:
            arena._file = orig


@case
def 반복_교훈_3번이면_규칙_반영_제안_독립_표본():
    from . import agents, arena, improve
    from . import tradelearn as tl
    with tempfile.TemporaryDirectory() as d:
        o_l, o_c, o_r = tl.LESSONS, improve.create, agents.Agent.remember
        made = []
        tl.LESSONS = Path(d) / "l.json"; improve.create = lambda r, w="", team="": made.append(r); agents.Agent.remember = lambda self, n: None
        try:
            for t in ("거래량 10배↑ 종목은 승률 낮음", "거래량 10배 이상 종목은 승률 낮음.", "[거래량 10배↑] 종목은 승률 낮음", "다른 교훈",
                      "거래량 10배↑ 종목은 승률 낮음"):
                tl.add_lesson("US", t, "시험")
            assert len(made) == 1, ("3번째에 한 번만 제안", made)
            assert tl._kind("⏱ 시간 손절 15분") == "시간 손절" and tl._kind("나눠 팔기 +4%") == "나눠 익절"
        finally:
            tl.LESSONS, improve.create, agents.Agent.remember = o_l, o_c, o_r
    ind = arena._indep([{"sym": "A", "day": "1", "ret": 2.0}, {"sym": "A", "day": "1", "ret": 4.0}, {"sym": "B", "day": "1", "ret": -1.0}])
    assert [x["ret"] for x in ind] == [3.0, -1.0], ind
    lucky = {"trades": [{"sym": "BIG", "day": "1", "ret": 60.0}] + [{"sym": f"L{j}", "day": "1", "ret": -0.5} for j in range(29)]}
    assert not arena._qualified(lucky, 20), "대박 한 종목으로 실전 자격"
    dup = {"trades": [{"sym": "S", "day": "1", "ret": 1.0} for _ in range(30)]}
    assert not arena._qualified(dup, 20), "같은 종목·같은 날 중복을 30건으로 셈"
    # 💰 한 달 목표(+25%)가 높아도 '꾸준히 플러스'면 실전 자격 · 앞 절반 마이너스(한때 운)면 안 됨
    steady = {"trades": [{"sym": f"S{j}", "day": str(j), "ret": (2.0 if j % 3 else -1.0)} for j in range(30)]}
    assert arena._qualified(steady, 20, -0.5, 0.3, 14, 30, 25.0, 1 / 3), "꾸준히 플러스인데 한 달 +25% 못 채웠다고 실전 막힘"
    late = {"trades": [{"sym": f"T{j}", "day": str(j), "ret": (-1.0 if j < 15 else 3.0)} for j in range(30)]}
    assert not arena._qualified(late, 20, -0.5, 0.3, 14, 30, 25.0, 1 / 3), "앞 절반 마이너스인데 실전 자격"
    assert not arena._qualified({"trades": steady["trades"][:10]}, 20, -0.5, 0.3, 14, 30, 25.0, 1 / 3), "거래 적은데 실전 자격"


@case
def 자동_되돌림은_우연_범위면_보류_확실히_나쁠때만():
    from . import extras, store
    from . import autotrade as at
    from . import tradelearn as tl
    with tempfile.TemporaryDirectory() as d:
        o = (extras.RULE_LOG, tl._load, at.save_config, at.config)
        saved = []
        extras.RULE_LOG = Path(d) / "rule.json"
        def trades(rets, t0):
            return [{"closed": True, "exits": [{"t": f"{t0}{i:03d}"}], "pnl_pct": r, "features": {"mkt": "US"}} for i, r in enumerate(rets)]
        at.save_config = lambda new, _by_auto=False, _revert=False: (saved.append(new), {"ok": True})[1]
        at.config = lambda: {"stop_loss_pct": 3.5}
        try:
            def run(before, after):
                store.save(extras.RULE_LOG, {"items": [{"t": "2026-11-02", "ts": 0, "day": "2026-11-02", "market": "US",
                                                        "before": {"stop_loss_pct": 3}, "after": {"stop_loss_pct": 3.5}, "checked": False}]})
                tl._load = lambda: {"trades": trades(before, "2026-11-01 ") + trades(after, "2026-11-03 ")}
                saved.clear(); extras.rule_check(lambda *a: None)
                return store.load(extras.RULE_LOG)["items"][0]
            it = run([0.2, -0.1] * 15, [0.5, -1.3] * 4)          # 8건뿐 → 아직 판단 안 함
            assert not it["checked"] and not saved, it
            it = run([0.5, -0.4, 1.2, -0.9] * 8, [0.3, -0.6, 0.9, -1.4] * 5)   # 조금 나쁘지만 우연 범위 → 보류
            assert not it["checked"] and not saved and "보류" in it["result"], it
            it = run([0.4, 0.2, 0.6, 0.1] * 8, [-1.2, -0.8, -1.5, -1.0] * 5)  # 확실히 나쁨 → 되돌림
            assert it["checked"] and saved == [{"stop_loss_pct": 3}], (it, saved)
        finally:
            extras.RULE_LOG, tl._load, at.save_config, at.config = o


@case
def 판단_질_점검_AI반대검증_지는구간_승률보정():
    import re as _re
    from . import edge
    from . import tradelearn as tl
    src = Path(edge.__file__).read_text(encoding="utf-8")
    assert not _re.search(r"place_limit_order|cancel_order|toss\.", src), "판단 점검이 주문·토스를 직접 부름"
    with tempfile.TemporaryDirectory() as d:
        o = (edge._file, tl._load)
        edge._file = lambda m: Path(d) / f"edge_{m}.json"
        try:
            c = {"take_profit_pct": 5, "stop_loss_pct": 3, "time_stop_min": 15, "time_stop_up_pct": 0.5}
            edge.veto_add("US", "A", 10.0, c, "D"); edge.veto_add("US", "A", 10.0, c, "D")
            assert edge.veto_syms("US") == ["A"], "같은 종목·같은 날은 한 번만"
            edge.veto_tick("US", {"A": {"price": 10.6}}, 60, "D")
            dd = edge.load("US"); assert dd["veto_done"][0]["why"] == "익절" and not dd["veto_open"], dd
            # 막은 종목이 계속 좋으면 → shrink
            dd["veto_done"] = [{"sym": f"S{i}", "day": "D", "kind": "AI", "at": "", "why": "익절", "ret": 1.0} for i in range(24)]
            from . import store; store.save(edge._file("US"), dd)
            mk = lambda p, ch, r, i, ai="": {"closed": True, "day": "2099-01-01", "entry_time": f"2099-01-01 09:{i:02d}:00", "pnl_pct": r,
                                             "mode": "paper", "features": {"mkt": "US", "style": "surge", "p": p, "change": ch, "ratio": 4, "minute": 40, "ai_decide": ai}}
            ts = [mk(0.55, 25, -0.8, i, "산다") for i in range(24)] + [mk(0.55, 12, 0.5 if i % 2 else -0.2, i) for i in range(24)]
            tl._load = lambda: {"trades": ts}
            msgs = edge.review("US")
            assert edge.veto_mode("US") == "shrink", msgs
            assert edge.bucket_block("US", {"change": 26, "ratio": 4, "minute": 40}), "20~30% 구간 계속 손실인데 차단 안 됨"
            assert not edge.bucket_block("US", {"change": 12, "ratio": 2, "minute": 10}), "멀쩡한 구간을 차단"
            assert abs(edge.calib_p("US", 0.55) - 0.55) > 0.05, "추정 55%인데 실제 25% — 보정 안 됨"
        finally:
            edge._file, tl._load = o


@case
def 과거_장_복습은_그시점_정보만_채점하고_한번만():
    import re as _re
    from . import arena, arena_replay as ar
    src = Path(ar.__file__).read_text(encoding="utf-8")
    assert not _re.search(r"place_limit_order|cancel_order|order_price|buying_power|_post\(", src), "과거 장 복습이 주문 함수를 부름 (읽기만 해야 함)"
    # 한 봉에서 손절·익절이 같이 닿으면 손절 (보수적)
    assert ar._sim([{"h": 110, "l": 90, "c": 100}], 100, 5, 3, 60, "US") < 0
    assert ar._sim([{"h": 101, "l": 99.5, "c": 100}, {"h": 106, "l": 100, "c": 105}], 100, 5, 3, 60, "US") > 4
    with tempfile.TemporaryDirectory() as d:
        o = (arena._file, ar._candidates, ar._bars_around)
        arena._file = lambda m: Path(d) / f"arena_{m}.json"
        bef = [{"t": "", "h": 100, "l": 99, "c": 99.5}] * 20
        up = [{"t": "", "h": 100.5, "l": 99.8, "c": 100}] * 4 + [{"t": "", "h": 108, "l": 100, "c": 107}] * 2
        ar._candidates = lambda m, days=30: [{"key": f"2026-01-0{i}:S{i}", "sym": f"S{i}", "day": f"2026-01-0{i}", "t": "2026-01-01 10:00:00",
                                              "pick_px": 100, "change": 20, "ratio": 5} for i in range(1, 4)]
        ar._bars_around = lambda sym, day, t, m: (bef, up)
        seen = []
        try:
            dd = arena.load("US", 3); ids = [a["id"] for a in dd["alive"]]; arena._save("US", dd)
            fake = lambda p: (seen.append(p), {ids[0]: True})[1]
            c = {"arena_on": True, "arena_size": 3, "arena_replay": True, "arena_replay_per_day": 10}
            ar.run(c, "US", lambda *a: None, ai_fn=fake)
            assert len(seen) == 3, ("복습 후보 수", len(seen))
            assert not any(f"S{i}" in p or "2026-01" in p for p in seen for i in range(1, 4)), "종목·날짜가 프롬프트에 보임"
            rows = {r["name"]: r for r in ar.summary("US")}
            a0 = arena.load("US")["alive"][0]
            assert rows[a0["name"]]["n_buy"] == 3 and rows[a0["name"]]["n"] == 3, rows
            ar.run(c, "US", lambda *a: None, ai_fn=fake)
            assert len(seen) == 3, "같은 후보를 또 복습함"
            # 🌐 시장 전체 과거 급등일: 일봉에서 찾고 1분봉 진입 시점으로 재현
            from . import backtest as bt, picker, toss
            o2 = (picker.load_base, toss.daily, bt._hist_1m, picker.session_minutes, picker.session_date)
            try:
                picker.load_base = lambda m: {"rows": {"MK1": {"value20_krw": 1e10}}}
                toss.daily = lambda s_, n: ([10.0] * 21 + [10.0, 13.0], [100.0] * 21 + [100.0, 900.0],
                                            [f"2026-01-{i + 1:02d}T00:00:00Z" for i in range(23)])
                bars = [{"t": f"2026-01-23T10:{i:02d}:00+00:00", "o": 10 + i * 0.05, "c": 10 + i * 0.05 + 0.04, "h": 10 + i * 0.05 + 0.06,
                         "l": 10 + i * 0.05 - 0.02, "v": 200.0} for i in range(60)]
                bt._hist_1m = lambda s_, m, f, t: (bars, {})
                picker.session_minutes = lambda m, now=None, extended=False: 60
                picker.session_date = lambda m, now=None: "2026-01-23" if now is not None else "2026-02-01"
                ev = ar._market_events({"surge_min_change_pct": 10, "surge_max_change_pct": 100, "surge_volume_ratio": 1}, "US", set(), 5)
                assert ev and ev[0]["key"] == "2026-01-23:MK1:m" and len(ev[0]["_bars"][0]) >= 10 and ev[0]["_bars"][1], ev[:1]
            finally:
                picker.load_base, toss.daily, bt._hist_1m, picker.session_minutes, picker.session_date = o2
        finally:
            arena._file, ar._candidates, ar._bars_around = o


@case
def 노트_정리는_성적으로_자동_판단():
    from . import store
    from . import tradelearn as tl
    with tempfile.TemporaryDirectory() as d:
        o = (tl.CORE, tl._load)
        tl.CORE = Path(d) / "core.json"
        try:
            tl.set_core("US", [{"text": "옛 노트"}]); tl.set_core("US", [{"text": "새 노트"}])
            mk = lambda r, t: {"closed": True, "exits": [{"t": t}], "pnl_pct": r, "features": {"mkt": "US"}}
            tl._load = lambda: {"trades": [mk(0.5, "2000-01-01 00:00:00")] * 30 + [mk(-1.5, "2999-01-01 00:00:00")] * 10}
            assert tl.core_check("US") == "" and tl.core("US")["items"][0]["text"] == "새 노트", "10건만 쌓였는데 판단함"
            tl._load = lambda: {"trades": [mk(0.5, "2000-01-01 00:00:00"), mk(0.3, "2000-01-01 00:00:00")] * 15
                                + [mk(-1.5, "2999-01-01 00:00:00"), mk(-1.2, "2999-01-01 00:00:00")] * 12}
            assert "되돌림" in tl.core_check("US") and tl.core("US")["items"][0]["text"] == "옛 노트", "확실히 나빠졌는데 안 되돌림"
        finally:
            tl.CORE, tl._load = o
            store._cache.pop(str(Path(d) / "core.json"), None)


@case
def 자체_모델은_처음_보는_거래로_통과해야_씀():
    import random as _r
    from . import selfmodel, store
    from . import tradelearn as tl
    with tempfile.TemporaryDirectory() as d:
        o = (selfmodel._file, tl._load)
        selfmodel._file = lambda m: Path(d) / f"sm_{m}.json"
        try:
            rnd = _r.Random(7)
            def mk(i, ch, win):
                return {"closed": True, "day": "2099-01-01", "entry_time": f"2099-01-01 {i:05d}", "pnl_pct": (2.5 if win else -2.0),
                        "features": {"mkt": "US", "style": "surge", "change": ch, "ratio": 5, "minute": 40}}
            # 상승률 15% 미만은 대부분 이기고 30%↑ 는 대부분 짐 → 모델이 배워서 처음 보는 거래에서도 골라야 함
            ts = [mk(i, ch, (rnd.random() < (0.75 if ch < 15 else 0.25))) for i, ch in enumerate(rnd.choice([10, 12, 35, 40]) for _ in range(200))]
            tl._load = lambda: {"trades": ts}
            msg = selfmodel.train("US")
            dd = selfmodel.load("US")
            assert dd["usable"], dd.get("why")
            lo, hi = selfmodel.predict("US", {"change": 11, "ratio": 5, "minute": 40}), selfmodel.predict("US", {"change": 38, "ratio": 5, "minute": 40})
            assert lo["p"] > 0.6 > 0.4 > hi["p"] and "상승률" in hi["why"], (lo, hi, msg)
            # 아무 관계 없는 무작위 기록이면 '안 씀'
            ts[:] = [mk(i, rnd.choice([10, 40]), rnd.random() < 0.5) for i in range(200)]
            store._cache.pop(str(selfmodel._file("US")), None)
            selfmodel.train("US")
            assert not selfmodel.load("US")["usable"], "무작위 기록으로 모델을 씀"
            assert selfmodel.predict("US", {"change": 10}) is None
        finally:
            selfmodel._file, tl._load = o


@case
def 매수_지정가_여유_자동_조절과_두번째_백업():
    import os as _os
    from . import extras
    from . import autotrade as at
    from . import tradelearn as tl
    o = (at.save_config, tl._load)
    saved = []
    at.save_config = lambda new, _by_auto=False, _revert=False: (saved.append(new), {"ok": True})[1]
    try:
        tl._load = lambda: {"watch": {"US:2099-01-05": {f"M{i}": {"max": 11.0} for i in range(10)}}}
        miss = [{"mode": "live", "side": "BUY", "final": True, "symbol": f"M{i}", "price": 10.0, "counted": 0, "t": "01-05 10:00:00",
                 "features": {"style": "surge"}} for i in range(5)]
        got = [{"mode": "live", "side": "BUY", "final": True, "symbol": f"F{i}", "price": 10.0, "counted": 1, "fill": 10.05, "quote": 10.0,
                "t": "01-05 10:00:00", "features": {"style": "surge"}} for i in range(6)]
        assert extras.tune_limit_slip({"limit_slip_pct": 0.5}, {"orders": miss + got}, "US") and saved[-1] == {"limit_slip_pct": 0.6}, saved
        saved.clear()
        cheap = [{**g, "fill": 10.002, "symbol": f"C{i}"} for i, g in enumerate(got * 2)]
        assert extras.tune_limit_slip({"limit_slip_pct": 0.5}, {"orders": cheap}, "US") and saved[-1] == {"limit_slip_pct": 0.4}, saved
        saved.clear()
        assert not extras.tune_limit_slip({"limit_slip_pct": 0.5}, {"orders": got[:5]}, "US") and not saved, "10건 미만인데 바꿈"
    finally:
        at.save_config, tl._load = o
    with tempfile.TemporaryDirectory() as d:
        old = _os.environ.get("OneDrive")
        _os.environ["OneDrive"] = d
        try:
            ex = extras.backup_extra_dirs({"backup_dir": str(Path(d) / "a"), "backup_dir2": str(Path(d) / "usb")})
            assert Path(d) / "usb" in ex and Path(d) / "자동매매_백업" in ex, ex
        finally:
            if old is None:
                _os.environ.pop("OneDrive", None)
            else:
                _os.environ["OneDrive"] = old


@case
def 이기는_구간_지는_구간_손절_체결_점검():
    from . import edge
    from . import tradelearn as tl
    with tempfile.TemporaryDirectory() as d:
        o = (edge._file, tl._load)
        edge._file = lambda m: Path(d) / f"e_{m}.json"
        try:
            def mk(i, ch, sp, r, kind="익절", slip=None):
                t = {"closed": True, "day": "2099-01-01", "entry_time": f"2099-01-01 {i:05d}", "pnl_pct": r, "mode": "live", "exit_kind": kind,
                     "features": {"mkt": "US", "style": "surge", "change": ch, "ratio": 4, "minute": 40, "spike_min": sp}}
                if slip is not None:
                    t["stop_slip_pct"] = slip
                return t
            ts = ([mk(i, 12, 5, 1.2) for i in range(25)] + [mk(100 + i, 25, 45, -1.5, "손절", -1.6) for i in range(25)])
            tl._load = lambda: {"trades": ts}
            msg = edge.bucket_review("US")
            assert edge.bucket_block("US", {"change": 25, "ratio": 4, "minute": 40, "spike_min": 45}), msg
            assert edge.bucket_boost("US", {"change": 12, "ratio": 4, "minute": 40, "spike_min": 5})[0] == edge.BOOST_MULT, msg
            assert edge.bucket_boost("US", {"change": 25, "ratio": 4, "minute": 40, "spike_min": 45})[0] == 1.0, "지는 구간과 겹치면 안 키워야"
            assert "밀려" in edge.stop_review("US"), "손절 미끄러짐 -1.6% 를 못 잡음"
            assert "진입 늦은 진입(폭발 30분↑·+15%↑)" in edge.bucket_keys({"change": 20, "spike_min": 40})
        finally:
            edge._file, tl._load = o


@case
def 기대_수익에_과거_시장_표본과_시간_무게():
    from . import arena_replay, histsample as hs, shadow
    from . import backtest as bt
    from . import tradelearn as tl
    with tempfile.TemporaryDirectory() as d:
        o = (hs._file, tl._load, arena_replay._market_events, bt._sim_surge, shadow.base_samples)
        hs._file = lambda m: Path(d) / f"h_{m}.json"
        shadow.base_samples = lambda m: []
        try:
            bars = [{"t": "2026-01-05T15:00:00+00:00", "o": 10, "c": 10, "h": 10, "l": 10, "v": 1}] * 12
            arena_replay._market_events = lambda c, m, done, want, log=print: [
                {"key": f"2026-01-{i:02d}:H{i}:m", "sym": f"H{i}", "day": f"2026-01-{i:02d}", "change": 25, "ratio": 12, "_bars": (bars, bars)}
                for i in range(1, 21) if f"2026-01-{i:02d}:H{i}:m" not in done][:want]
            bt._sim_surge = lambda path, entry, params, cfg, sig, m, info=None: 2.0
            c = {"stop_loss_pct": 3, "take_profit_pct": 10, "fee_us_pct": 0.1}
            assert "과거 시장 표본" in hs.build(c, "US", None, lambda *a: None)
            assert len(hs.load("US")) == 20 and abs(hs.load("US")[0]["pnl_pct"] - 1.8) < 1e-6, hs.load("US")[:1]
            assert hs.build(c, "US", None, lambda *a: None) == "", "같은 날·종목을 또 넣음"
            assert hs.build({**c, "stop_loss_pct": 2}, "US", None, lambda *a: None) and len(hs.load("US")) == 20, "매도 규칙 바뀌면 새로 만들어야"
            old = [{"closed": True, "day": "2020-01-01", "sym": f"O{i}", "pnl_pct": -2.0, "mode": "live",
                    "features": {"mkt": "US", "style": "surge", "change": 25, "ratio": 12, "pre": False}} for i in range(6)]
            tl._load = lambda: {"trades": old}
            e = tl.estimate({"mkt": "US", "style": "surge", "change": 25, "ratio": 12, "pre": False}, {})
            assert e["n_real"] == 6 and e["ev"] > 0, ("오래된 손실 6건(무게 0.2)보다 과거 시장 20건(+1.8%·0.3)이 반영돼야", e)
            assert "과거 시장 20건" in e["basis"], e["basis"]
        finally:
            hs._file, tl._load, arena_replay._market_events, bt._sim_surge, shadow.base_samples = o


@case
def 기대_수익_vs_실제_보정은_보정전_값으로():
    from . import edge
    from . import tradelearn as tl
    with tempfile.TemporaryDirectory() as d:
        o = (edge._file, tl._load)
        edge._file = lambda m: Path(d) / f"e_{m}.json"
        try:
            # 기대 +0.5% 라던 거래 30건이 실제로 평균 -1.5% (앞뒤 모두) → -2%p 보정
            ts = [{"closed": True, "day": "2099-01-01", "entry_time": f"2099 {i:04d}", "pnl_pct": -1.5 + (0.2 if i % 2 else -0.2), "mode": "paper",
                   "features": {"mkt": "US", "style": "surge", "ev": 0.5, "ev_raw": 0.5}} for i in range(30)]
            tl._load = lambda: {"trades": ts}
            assert "기대 수익 vs 실제" in edge.ev_review("US")
            ev, note = edge.ev_adjust("US", "surge", 0.6)
            assert abs(ev - (0.6 - 2.0)) < 0.05 and "보정" in note, (ev, note)
            assert edge.ev_adjust("US", "surge", -0.5)[0] == -0.5, "다른 구간은 그대로"
            # 다음 거래들은 보정된 ev(-1.5) 로 기록되지만 비교는 보정 전 ev_raw 로 → 보정이 사라졌다 생겼다 안 함
            for t in ts:
                t["features"]["ev"] = -1.5
            edge.ev_review("US")
            assert abs(edge.ev_adjust("US", "surge", 0.6)[0] - (0.6 - 2.0)) < 0.05, "보정된 값으로 다시 비교해서 보정이 흔들림"
            # 20건 미만이면 안 함
            tl._load = lambda: {"trades": ts[:10]}
            edge.ev_review("US")
            assert edge.ev_adjust("US", "surge", 0.6)[0] == 0.6
        finally:
            edge._file, tl._load = o


@case
def 코인은_가상만_불리하게_체결():
    import random as _r
    import time
    import re as _re
    from . import coin
    src = Path(coin.__file__).read_text(encoding="utf-8")
    code = "\n".join(x for x in src.splitlines() if not x.strip().startswith("#") and '"""' not in x)
    assert not _re.search(r"/v2\.1/order|/order\b|cancel|withdraw|private|toss\.|place_", code), "코인 모듈에 주문·출금·개인 API 가 있음"
    assert "urlopen" in code and "method=" not in code, "공개 시세 조회(GET)만 해야 함"
    with tempfile.TemporaryDirectory() as d:
        o = (coin._file, coin.tickers, coin.candles)
        coin._file = lambda: Path(d) / "coin.json"
        tk = {"aaa": {"last": 100.0, "first": 90.0, "high": 101, "low": 89, "value": 1e9, "ask": 100.2, "bid": 99.8}}
        coin.tickers = lambda: tk
        bars = [{"t": i, "c": 95.0 + i * 0.05 + (max(0, i - 54) * 0.4), "h": 95.3 + i * 0.05 + (max(0, i - 54) * 0.4), "l": 94.9 + i * 0.05,
                 "v": 10.0 if i < 55 else 80.0} for i in range(60)]   # 마지막 5분 +2% 안팎 · 거래량 8배
        coin.candles = lambda c_, n=60: bars
        coin._cache.update(scan_t=0.0)
        try:
            cfg = {"coin_fee_pct": 0.2, "coin_min_value": 3e8}
            coin.step(cfg, rnd=_r.Random(3))
            v = coin.load()["strats"]["M3"]
            assert "aaa" in v["pos"], ("짧게 치고 빠지기 조건인데 안 삼", coin._cache["feats"])
            assert v["pos"]["aaa"]["px"] > 100.2, "매수는 매도 1호가보다 비싸게(수수료·미끄러짐) 쳐야 함"
            tk["aaa"].update(bid=97.5, ask=97.7, last=97.6)   # -2.5% → 손절
            coin._cache.update(scan_t=time.time())
            coin.step(cfg)
            v = coin.load()["strats"]["M3"]
            assert not v["pos"] and v["trades"][-1]["why"] == "손절" and v["trades"][-1]["ret"] < -2.5, v["trades"][-1:]
            assert v["cool"].get("aaa", 0) > time.time(), "손해 본 코인 30분 재진입 금지"
            obf = coin.ob_features({"bids": [(99, 10), (98, 10), (97, 500), (96, 10), (95, 10)],
                                    "asks": [(101, 10), (102, 10), (103, 400), (104, 10), (105, 10)]}, 0)
            assert obf["wall_up"] == 3.0 and obf["wall_down"] == -3.0 and 0.5 < obf["ob_imb"] < 0.6, obf
        finally:
            coin._file, coin.tickers, coin.candles = o


@case
def 코인원_계좌는_보기만():
    import re as _re
    from . import coin, coinone_ro
    src = Path(coinone_ro.__file__).read_text(encoding="utf-8")
    code = "\n".join(x for x in src.splitlines() if not x.strip().startswith("#") and '"""' not in x)
    assert set(coinone_ro.ALLOWED) == {"/v2.1/account/balance/all", "/v2.1/account/trade_fee"}, coinone_ro.ALLOWED
    assert not _re.search(r"/order|cancel|withdraw|/transaction|/coin/|limit_order|market_order", code.replace('"limit"', "")), "보기 전용에 주문·출금 주소가 있음"
    assert len(_re.findall(r"urlopen\(", code)) == 1, "요청은 _post 한 곳에서만 (허용 목록 검사 뒤)"
    try:
        coinone_ro._post("/v2.1/order")
        raise AssertionError("허용 안 된 주소를 막지 않음")
    except PermissionError:
        pass
    o = dict(coinone_ro._cache)
    try:
        coinone_ro._cache["fees"] = {"btc": {"maker": 0.0, "taker": 0.0}, "xrp": {"maker": 0.0, "taker": 0.0}}
        j, r = coin._fees({"coin_fee_pct": 0.02, "coin_fee_auto": True}, "btc")
        assert abs(j - 0.0002) < 1e-12 and r == 0.0, ("이벤트 0% 여도 판단은 기본 0.02% · 실제는 0%", j, r)
        coinone_ro._cache["fees"] = {"btc": {"maker": 0.1, "taker": 0.2}}
        j, r = coin._fees({"coin_fee_pct": 0.02, "coin_fee_auto": True}, "eth")
        assert abs(j - 0.002) < 1e-12 and abs(r - 0.002) < 1e-12, ("실제가 더 비싸면 실제로 · 없는 코인은 중앙값", j, r)
        j, r = coin._fees({"coin_fee_pct": 0.02, "coin_fee_event_pct": 0.0, "coin_fee_auto": False}, "btc")
        assert abs(j - 0.0002) < 1e-12 and r == 0.0, "자동 끄면 설정값"
    finally:
        coinone_ro._cache.clear(); coinone_ro._cache.update(o)


@case
def 코인_실전은_출금없고_봇수량만():
    import re as _re
    import time
    from . import coinlive
    src = Path(coinlive.__file__).read_text(encoding="utf-8")
    code = "\n".join(x for x in src.splitlines() if not x.strip().startswith("#") and '"""' not in x)
    assert set(coinlive.ALLOWED) == {"/v2.1/order", "/v2.1/order/detail", "/v2.1/order/cancel", "/v2.1/account/balance/all"}, coinlive.ALLOWED
    assert not _re.search(r"withdraw|transaction|address|/coin/|deposit|출금\(", code), "실전 모듈에 출금·입출금 코드가 있음"
    assert len(_re.findall(r"urlopen\(", code)) == 2 and code.count("data=") == 1, "개인 요청은 _post 한 곳에서만 (나머지 하나는 공개 시장 정보 GET)"
    try:
        coinlive._post("/v2.1/transaction/coin/withdrawal")
        raise AssertionError("허용 안 된 주소를 막지 않음")
    except PermissionError:
        pass
    # 가짜 거래소: 사장님 원래 XRP 100개 + 원화 10,000 → 봇은 예산 안에서 사고, 판 때는 봇이 산 만큼만
    bal = {"KRW": 10000.0, "XRP": 100.0}
    sent = []
    def fake(path, body=None, timeout=10):
        if path == "/v2.1/account/balance/all":
            return {"balances": [{"currency": k, "available": str(v)} for k, v in bal.items()]}
        if path == "/v2.1/order":
            sent.append(dict(body))
            if body["side"] == "BUY":
                amt = float(body["amount"]); bal["KRW"] -= amt; bal["XRP"] += amt / 1000.0
            else:
                q = float(body["qty"]); bal["XRP"] -= q; bal["KRW"] += q * 1010.0
            return {"order_id": "x"}
        return {"order": {}}
    import os
    o = (coinlive._post, coinlive._file, coinlive.time.sleep, os.environ.get("COINONE_ACCESS_TOKEN"), os.environ.get("COINONE_SECRET_KEY"))
    with tempfile.TemporaryDirectory() as d:
        try:
            coinlive._post = fake
            coinlive._file = lambda: Path(d) / "live.json"
            coinlive.time.sleep = lambda s: None
            coinlive._units["xrp"] = {"unit": 1.0, "min": 5000.0, "ok": True, "t": time.time() + 1e6}
            os.environ["COINONE_ACCESS_TOKEN"] = "t"; os.environ["COINONE_SECRET_KEY"] = "s"
            c = {"coin_live": True, "coin_live_budget_krw": 10000, "coin_live_strat": "auto", "coin_live_max_loss_pct": 5}
            st_ = {"id": "S2", "name": "t", "tp": 0.6, "sl": 0.5, "trail": 9.0, "hold": 15, "time_min": 8}
            rows = [{"id": "S2", "name": "t", "n": 30, "avg": -0.3, "recent": -0.3, "edge": -0.4}, {"id": "O1", "name": "o", "n": 10, "avg": 0.4, "recent": 0.4, "edge": 0.3}]
            tk = {"xrp": {"ask": 1000.0, "bid": 999.0, "last": 1000.0}}
            assert not coinlive.on_signal(c, "S2", "xrp", {}, st_, tk, rows), "가상에서 지는 전략인데 실전 매수"
            assert coinlive.pick(c, [{"id": "S2", "name": "t", "n": 0}, {"id": "O1", "name": "o", "n": 0}])[0] == [], "기록 없으면 실전 쉼"
            assert coinlive.pick(c, rows)[0] == [], "30건 안 된 플러스(O1)·지는 전략(S2)은 실전 안 따라 함"
            assert coinlive.pick(c, [{"id": "E1", "name": "e", "n": 40, "avg": 0.1, "recent": -0.1, "edge": 0.2}])[0] == [], "요즘 지면 제외"
            rows[0].update(avg=0.5, recent=0.5, edge=0.2)
            assert coinlive.on_signal(c, "S2", "xrp", {}, st_, tk, rows), "증명된 전략인데 안 삼"
            assert coinlive._fmt(9950, 0) == "9950" and coinlive._fmt(0.5000, 8) == "0.5", "숫자 글자 변환"
            assert 5000 <= float(sent[-1]["amount"]) <= 10000 and sent[-1]["type"] == "MARKET" and float(sent[-1]["limit_price"]) <= 1003.01, sent[-1]
            p = coinlive.load()["pos"]["xrp"]
            assert abs(p["qty"] - float(sent[-1]["amount"]) / 1000) < 1e-9, "봇 수량은 잔고 차이로 (사장님 100개 빼고)"
            assert not coinlive.on_signal(c, "S2", "xrp", {}, st_, tk, rows), "같은 코인 또 삼"
            tk["xrp"].update(bid=1010.0)   # +1.1% → 익절
            out = coinlive.tick(c, tk)
            assert out and sent[-1]["side"] == "SELL" and abs(float(sent[-1]["qty"]) - p["qty"]) < 1e-6, (out, sent[-1])
            assert abs(bal["XRP"] - 100.0) < 1e-6, "사장님 원래 코인 100개는 그대로여야 함"
            assert not coinlive.load()["pos"]
            c2 = dict(c, coin_live=False)
            assert not coinlive.on_signal(c2, "S2", "xrp", {}, st_, tk, rows), "꺼져 있는데 삼"
            dd = coinlive.load(); dd["day"] = coinlive._today(); dd["day_pnl"] = -600.0; coinlive.store.save(coinlive._file(), dd)
            assert not coinlive.on_signal(c, "S2", "xrp", {}, st_, tk, rows), "하루 손해 한도(5% 넣었을 때) 넘었는데 삼"
            bal["KRW"] = 20000.0
            c0 = dict(c, coin_live_budget_krw=0, coin_live_max_loss_pct=0)   # 기본: 제한 없음 · 원화 전부
            assert coinlive.on_signal(c0, "S2", "xrp", {}, st_, tk, rows), "제한 없음인데 안 삼"
            assert float(sent[-1]["amount"]) <= 20000 * 0.995 + 1, "현금(원화)보다 많이 사면 안 됨"
        finally:
            coinlive._post, coinlive._file, coinlive.time.sleep = o[0], o[1], o[2]
            for k, v in (("COINONE_ACCESS_TOKEN", o[3]), ("COINONE_SECRET_KEY", o[4])):
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


@case
def 코인_전략_자동_진화():
    import random as _r
    from . import coin
    def tr(avg, n):
        return [{"coin": "a", "ret": avg, "ret_ev": avg} for _ in range(n)]
    d = {"strats": {}}
    for s_ in coin.STRATS:
        d["strats"][s_["id"]] = {"pos": {}, "trades": tr(0.0, 40), "cash": coin.BOOK, "cool": {}}
    d["strats"]["S2"]["trades"] = tr(0.8, 40)
    d["strats"]["M4"]["trades"] = tr(-1.5, 40)
    msgs = coin.evolve(d, _r.Random(1))
    assert "M4" in d.get("retired", []), ("대조군보다 못한 꼴찌 은퇴", msgs)
    e = d["evolved"][-1]
    assert e["parent"] == "S2" and e["ctrl"] == "R1" and e["id"] == "E1" and e["tp"] > 0 and isinstance(e["hold"], int), e
    assert not set(d["retired"]) & {"R0", "R1"}, "대조군은 은퇴 안 함"
    assert any(x["id"] == "E1" for x in coin.active(d)) and not any(x["id"] == "M4" for x in coin.active(d))
    for v in d["strats"].values():
        v["trades"] = tr(-0.5, 40)
    n0 = len(d["evolved"])
    coin.evolve(d, _r.Random(2))
    assert len(d["evolved"]) == n0, "잘하는 전략이 없으면 변형 안 만듦"


@case
def 코인_시간손절_눌림_체결보정():
    import random as _r
    from . import coin, coinlive
    assert coin.time_bar(0.4) == 0.2 and coin.time_bar(3.0) == 0.5, "작은 익절 전략은 시간 손절 기준도 작게"
    v1 = next(x for x in coin.STRATS if x["id"] == "V1")
    f = {"coin": "a", "ret5": -1.0, "ob_imb": 0.6, "day": -2.0, "spread": 0.05}
    assert coin._wants(v1, f, _r.Random(1)) and not coin._wants(v1, dict(f, ob_imb=0.4), _r.Random(1)) and not coin._wants(v1, dict(f, ret5=0.2), _r.Random(1))
    assert coin._ctrl(v1) == "R1"
    o = coinlive.load
    try:
        coinlive.load = lambda: {"trades": [{"slip_buy": 0.01, "slip_sell": 0.03}] * 9}
        assert coinlive.slip_est() is None, "10건 전엔 기본값"
        coinlive.load = lambda: {"trades": [{"slip_buy": 0.01, "slip_sell": 0.03}] * 12}
        assert coinlive.slip_est() == 0.02
        coinlive.load = lambda: {"trades": [{"slip_buy": 0.5, "slip_sell": 0.5}] * 12}
        assert coinlive.slip_est() == 0.1, "너무 크면 0.1 로 묶음"
    finally:
        coinlive.load = o


@case
def 학생AI_패턴은_배우고_무작위는_안씀():
    import random as _r
    from . import student
    def make(seed, signal):
        rnd = _r.Random(seed)
        rows = []
        for i in range(600):
            good = rnd.random() < 0.5
            a_yes = (good if rnd.random() < 0.8 else not good) if signal else rnd.random() < 0.5
            bs = (0.65 if good else 0.4) + rnd.uniform(-0.1, 0.1) if signal else rnd.uniform(0.3, 0.7)
            r = (rnd.uniform(0.5, 4) if good else rnd.uniform(-3, -0.3)) if signal else rnd.uniform(-3, 3)
            rows.append({"k": f"2026-11-{i:04d}", "day": "2026-11-01", "feat": {"change": rnd.uniform(5, 30), "ratio": rnd.uniform(1, 10), "m_buy_share": bs},
                         "votes": {"aA": a_yes, "aB": rnd.random() < 0.5, "ctrl": False}, "r": r, "res": {}, "sit": ""})
        return rows
    o = (student.load, student.store.save, student.ingest)
    box = {}
    try:
        student.ingest = lambda m: 0
        student.store.save = lambda f, d: box.update(d=d)
        for sig, want in ((True, True), (False, False)):
            box.clear()
            rows = make(7, sig)
            student.load = lambda m, rows=rows: dict(box.get("d") or {"rows": rows, "seen": []})
            student.train("KR", live_ids=["aB"])
            got = box["d"]
            assert bool(got.get("usable")) == want, (sig, got.get("why"))
        sd = student.decide("KR", {"change": 10, "ratio": 3, "m_buy_share": 0.7}, {"aA": False, "aB": True})   # 마지막 학습 = 무작위 → None
        assert sd is None, "검증 못 넘은 학생은 판단 안 함"
    finally:
        student.load, student.store.save, student.ingest = o


@case
def 세부특징_호가_체결_거래량():
    from . import micro
    ob = {"bids": [{"price": 99, "quantity": 10}, {"price": 98, "quantity": 100}, {"price": 97, "quantity": 10}],
          "asks": [{"price": 101, "quantity": 5}, {"price": 102, "quantity": 5}, {"price": 103, "quantity": 5}]}
    b = micro.book(ob)
    assert b["m_ob_imb"] > 0.8 and b["m_wall_down"] == -2.0 and b["m_wall_up"] is None and abs(b["m_spread"] - 2.02) < 0.01, b
    t = micro.trades([{"side": "BUY", "quantity": 30}, {"side": "SELL", "quantity": 10}])
    assert t["m_buy_share"] == 0.75, t
    assert micro.book({}) == {} and micro.trades([]) == {} and micro.trades({"x": 1}) == {}, "모르는 형식이면 빈 값"
    bars = [{"t": i * 60, "c": 100 + i * 0.1, "v": 100.0 if i < 55 else 500.0} for i in range(60)]
    v = micro.volume(bars, 30)
    assert v["m_v5x"] > 4 and v["m_vtrend"] == 5.0 and v["m_halts30"] == 0, v


@case
def 급등_빠른감지():
    from . import fastscan
    now = 1000.0
    h = [(now - 30, 105.0), (now - 9, 105.2), (now, 106.0)]   # 10초 +0.76%
    s_ = fastscan.detect(h, 100.0, 5.0, 30.0, now)
    assert s_ and "10s" in s_["jump"] and s_["chg"] == 6.0, s_
    assert fastscan.detect([(now - 30, 105.0), (now, 105.1)], 100.0, 5.0, 30.0, now) is None, "조용하면 신호 없음"
    c_ = fastscan.detect([(now - 20, 104.8), (now, 105.1)], 100.0, 5.0, 30.0, now)
    assert c_ and c_["crossed"], "급등 기준을 방금 넘으면 신호"
    assert fastscan.detect([(now - 9, 129.0), (now, 131.0)], 100.0, 5.0, 30.0, now) is None, "너무 오른(상한 넘음) 건 제외"
    assert fastscan.detect([(now - 9, 100.0), (now, 101.0)], 100.0, 5.0, 30.0, now) is None, "오늘 상승률이 기준 아래면 제외"


@case
def 스윙_매도_규칙():
    from . import autotrade as at
    c = _cfg(swing_stop_pct=6, swing_trail_pct=8, swing_max_days=20)
    closes = [100.0] * 30
    assert at.signal_swing(closes, 93.9, 1, 100, 100, 2, c)[0] == "SELL"
    assert at.signal_swing(closes, 110, 1, 100, 120, 2, c)[0] == "SELL"
    assert at.signal_swing(closes, 101, 1, 100, 102, 20, c)[0] == "SELL"
    assert at.signal_swing(closes, 101, 1, 100, 102, 3, c)[0] == "HOLD"


@case
def 백테스트_비용_반영():
    from . import autotrade as at
    from . import backtest as bt
    c = _cfg(sim_slip_pct=0.1, limit_slip_pct=0.5, stop_loss_pct=3, partial_tp_pct=0, trail_pct=4)
    path = [{"t": "2026-01-05T15:00:00Z", "c": 100.0, "h": 100.0, "l": 100.0}]
    r = bt._sim_surge(path, 100, {}, c, at.signal_surge, "US")
    assert r is not None and r < 0, r   # 제자리여도 미끄러짐만큼 손해


# ── 저장 ──────────────────────────────────────────────
@case
def 기록_파일_깨지면_백업으로_복구():
    from . import store
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "x.json"
        store.save(p, {"a": 1})
        store._cache.pop(str(p), None)
        p.write_text("{깨짐", encoding="utf-8")
        assert store.load(p) == {"a": 1}
        assert json.loads(p.read_text(encoding="utf-8")) == {"a": 1}
        store.recovered()


@case
def 윈도우_액세스_거부여도_저장되고_안_멈춤():
    import os
    from . import store
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "s.json"
        real, n = os.replace, [0]

        def flaky(a, b):
            n[0] += 1
            if n[0] <= 3:
                raise PermissionError(5, "액세스가 거부되었습니다")
            return real(a, b)
        os.replace = flaky
        try:
            store.save(p, {"a": 1})
            assert json.loads(p.read_text(encoding="utf-8")) == {"a": 1}
            os.replace = lambda a, b: (_ for _ in ()).throw(PermissionError(5, "거부"))
            store.save(p, {"a": 2})            # 계속 거부돼도 예외 없이 직접 덮어쓰기
            assert json.loads(p.read_text(encoding="utf-8")) == {"a": 2}
        finally:
            os.replace = real
        assert not list(Path(d).glob("*.tmp"))
        store.errors()


@case
def 조기손절_시험후_자동켜짐_상한가VI_실적관문():
    import os
    from . import gates
    o = (gates._file, gates._earn_file, os.environ.get("FINNHUB_API_KEY"), gates._fetch_calendar)
    with tempfile.TemporaryDirectory() as d:
        try:
            gates._file = lambda: Path(d) / "es.json"
            gates._earn_file = lambda: Path(d) / "earn.json"
            c = {"stop_loss_pct": 3.0, "early_stop": "auto"}
            sell = {"m_buy_share": 0.2, "m_ob_imb": 0.5}
            assert gates.early_stop("A", "KR", 100, 99, c, sell) == ""          # -1%: 아직 멀음
            assert gates.early_stop("A", "KR", 100, 98, c, {"m_buy_share": 0.6, "m_ob_imb": 0.6}) == ""   # 압력 없음
            assert gates.early_stop("A", "KR", 100, 98, c, {}) == ""            # 특징 모르면 그대로
            for i in range(15):                                                  # 시험: 일찍 나왔으면 -2%, 실제는 -4% 손절
                assert gates.early_stop(f"S{i}", "KR", 100, 98, c, sell) == ""  # auto 지만 아직 증거 없음 → 기록만
                gates.settle(f"S{i}", "KR", 96, "손절")
            s = gates.stats()
            assert s["n"] == 15 and s["avg"] == 2.0 and s["win"] == 1.0, s
            assert gates.active(c) and not gates.active({**c, "early_stop": "test"}) and not gates.active({**c, "early_stop": "off"})
            fired = [gates.early_stop(f"L{i}", "KR", 100, 98, c, sell) for i in range(6)]
            assert sum(1 for x in fired if "손절" in x) == 4, fired              # 켜짐 + 3번 중 1번은 계속 기록만
            assert gates.early_stop("L0", "KR", 100, 98, c, sell) == ""          # 같은 보유는 한 번만
            assert gates.early_stop("Z", "KR", 100, 98, {**c, "early_stop": "off"}, sell) == ""
            for i in range(40):                                                  # 나빠지면(일찍 나온 뒤 반등) 다시 꺼짐
                gates.early_stop(f"B{i}", "KR", 100, 98, {**c, "early_stop": "test"}, sell)
                gates.settle(f"B{i}", "KR", 103, "익절")
            assert not gates.active(c)
            g = gates.entry_gate
            assert "상한가" in g("X", "KR", "surge", {"m_up_room": 2.0, "m_vi_room": 5}, {})
            assert "VI" in g("X", "KR", "surge", {"m_up_room": 20, "m_vi_room": 0.5}, {})
            assert g("X", "KR", "surge", {"m_up_room": 20, "m_vi_room": 5}, {}) == ""
            assert g("X", "KR", "surge", {"m_up_room": 2.0}, {"limit_gate": False}) == ""
            assert g("X", "KR", "surge", {}, {}) == ""
            os.environ.pop("FINNHUB_API_KEY", None)
            assert g("AAPL", "US", "swing", {}, {}) == ""                        # 키 없으면 막지 않음
            from datetime import date, timedelta
            soon, far = (date.today() + timedelta(days=1)).isoformat(), (date.today() + timedelta(days=9)).isoformat()
            cal = gates.parse_calendar({"earningsCalendar": [{"symbol": "AAPL", "date": soon, "hour": "amc"}, {"symbol": "MSFT", "date": far}]})
            os.environ["FINNHUB_API_KEY"] = "test"
            gates._fetch_calendar = lambda: cal
            assert "실적" in g("AAPL", "US", "swing", {}, {}) and "마감 후" in g("AAPL", "US", "swing", {}, {})
            assert g("MSFT", "US", "swing", {}, {}) == "" and g("AAPL", "US", "surge", {}, {}) == ""
            assert g("AAPL", "US", "swing", {}, {"earnings_gate": False}) == ""
            assert "조기 손절" in gates.text(c)
        finally:
            gates._file, gates._earn_file, gates._fetch_calendar = o[0], o[1], o[3]
            if o[2] is None:
                os.environ.pop("FINNHUB_API_KEY", None)
            else:
                os.environ["FINNHUB_API_KEY"] = o[2]


@case
def 선생회의_근거_제안은_그림자로만():
    from . import council, arena, shadow
    o = (council._file, council._wk_file, arena.load, shadow.add_seeds, council._teachers)
    seeded = []
    with tempfile.TemporaryDirectory() as d:
        try:
            council._file = lambda m: Path(d) / f"c_{m}.json"
            council._wk_file = lambda: Path(d) / "wk.json"
            day = "2026-12-01"
            rows = []
            for i in range(20):
                good = i % 2 == 0
                rows.append({"day": day, "sym": f"S{i}", "t": i, "votes": {"a1": good, "a2": not good, "ctrl": True},
                             "res": {"ctrl": 2.0 if good else -2.0, "a1": 2.0 if good else -2.0, "a2": 2.0 if good else -2.0},
                             "feat": {"m_buy_share": 0.7 if good else 0.3, "change": 10}, "hi": 6.0 if i < 4 else 1.0})
            arena.load = lambda m, size=None: {"graded": rows, "live": ["a2"], "alive": [{"id": "a1", "name": "눌림목"}, {"id": "a2", "name": "속공"}], "dead": []}
            council._teachers = lambda m: {"a1": {"name": "눌림목"}, "a2": {"name": "속공"}}
            shadow.add_seeds = lambda c, m, seeds, name="", origin="": seeded.append((name, seeds, origin)) or 1
            e = council.evidence("KR", day)
            assert e["n"] == 20 and e["all_avg"] == 0.0
            assert e["teachers"][0]["name"] == "눌림목" and e["teachers"][0]["avg"] == 2.0
            assert e["live"]["avg"] == -2.0 and e["missed"]["n"] == 2      # 실전(속공)은 짝수(이긴 것)를 놓침
            assert any(f["k"] == "m_buy_share" and f["win"] > f["lose"] for f in e["feat_diff"])
            assert "놓친 큰 상승" in council.evidence_text(e)
            c = {"stop_loss_pct": 3.0, "shadow_on": True}
            ai = lambda p: {"opinions": [{"by": "눌림목", "text": "체결 강도 낮은 건 거르자"}],
                            "proposals": [{"by": "눌림목", "param": "stop_loss_pct", "value": 99, "why": "x"},
                                          {"by": "속공", "param": "mode", "value": 1}, {"param": "stop_loss_pct", "value": 3}]}
            r = council.day_close(c, "KR", ai, day=day)
            assert r["ok"] and len(r["proposals"]) == 1 and r["proposals"][0]["value"] == 5   # 범위로 자름 · 모르는 칸·같은 값 버림
            assert r["seeded"] == 1 and seeded[0][1] == [{"stop_loss_pct": 5.0}] and c["stop_loss_pct"] == 3.0   # 설정은 그대로
            assert not council.day_close(c, "KR", ai, day=day)["ok"]          # 하루 한 번
            assert council.day_close(c, "US", None, day=day)["ok"]             # Claude 없으면 숫자만
            assert any("제안" in x for x in council.day_close_text(r))
            seeded.clear()
            from datetime import datetime as _dt
            d_ = council.load("KR"); d_["proposals"][0]["day"] = _dt.now(council.KST).strftime("%Y-%m-%d"); council.store.save(council._file("KR"), d_)
            calls = []
            def ai2(p):
                calls.append(p)
                return {"turns": [{"by": "눌림목", "text": "P1 찬성", "pick": ["P1"], "new": [{"param": "trail_pct", "value": 4}]},
                                  {"by": "속공", "text": "동의", "pick": ["P1"]}], "done": len(calls) >= 2}
            w = council.weekend_debate(c, "KR", ai2)
            assert w["ok"] and len(calls) == 2 and [p["param"] for p in w["picks"]] == ["stop_loss_pct"]   # 1명만 찬성한 새 제안은 빠짐
            assert len(seeded) == 1 and seeded[0][0] == "주말토론"
            assert council.monday_due(_dt(2026, 12, 7, 9, tzinfo=council.KST)) and not council.monday_due(_dt(2026, 12, 8, 9, tzinfo=council.KST))
        finally:
            council._file, council._wk_file, arena.load, shadow.add_seeds, council._teachers = o


@case
def 코인_지정가_가상채움_실전취소는_봇주문만():
    import os
    import time
    from . import coin, coinlive
    # ① 가상: 매수1호가에 걸어 둠 → 값이 내려와야 채움 · 30초 지나면 취소(돈 돌려받음) · 익절은 목표가에서 수수료만
    o = (coin._file, coin.tickers, coin.candles, coin.orderbook, coin.features, coin.ob_features, coin.time.sleep)
    with tempfile.TemporaryDirectory() as d:
        try:
            coin._file = lambda: Path(d) / "coin.json"
            tk = {"aaa": {"last": 1000.0, "first": 990.0, "high": 1000, "low": 980, "value": 9e9, "ask": 1000.5, "bid": 1000.0}}
            coin.tickers = lambda: tk
            coin.candles = lambda c_, n=60: []
            coin.orderbook = lambda c_, size=15: {}
            coin.features = lambda c_, t, b: {"coin": c_, "ret5": 0.5, "vol": 2.0, "day": 1.0, "ret30": 0.5, "from_high": 0.0, "spread": 0.05, "ob_imb": 0.7}
            coin.ob_features = lambda ob, last: {}
            coin.time.sleep = lambda s_: None
            c = {"coin_on": True, "coin_fee_pct": 0.02, "coin_fee_event_pct": 0.0, "coin_fee_auto": False, "coin_min_value": 1}
            coin.scan(c)
            v = coin.load()["strats"]["K1"]
            assert "aaa" in v["wait"] and not v["pos"] and abs(v["wait"]["aaa"]["px"] - 1000.0) < 1e-9, v
            cash0 = v["cash"]
            coin.exits(c)
            assert "aaa" in coin.load()["strats"]["K1"]["wait"], "값이 안 내려왔는데 채움"
            tk["aaa"].update(last=999.0, ask=999.5, bid=999.0)
            coin.exits(c)
            v = coin.load()["strats"]["K1"]
            assert "aaa" in v["pos"] and v["pos"]["aaa"]["maker"] and not v["wait"], v
            tgt = v["pos"]["aaa"]["px"] * 1.005
            tk["aaa"].update(last=tgt + 0.1, ask=tgt + 0.5, bid=tgt - 0.3)   # 매수1호가는 아직 아래지만 목표가 위로 체결됨 → 익절 지정가 채움
            coin.exits(c)
            v = coin.load()["strats"]["K1"]
            assert not v["pos"] and v["trades"][-1]["why"] == "익절" and abs(v["trades"][-1]["ret"] - 0.5 + 0.02) < 0.03, v["trades"][-1:]
            dd = coin.load(); dd["strats"]["K2"]["wait"] = {"bbb": {"px": 10.0, "cost": 1000.0, "t": time.time() - 60, "f": {}}}
            dd["strats"]["K2"]["cash"] -= 1000.0; k2cash = dd["strats"]["K2"]["cash"]; coin.store.save(coin._file(), dd)
            coin.exits(c)
            v2 = coin.load()["strats"]["K2"]
            assert not v2["wait"] and abs(v2["cash"] - k2cash - 1000.0) < 1e-6 and v2["n_expire"] == 1, "30초 지난 지정가는 취소·돈 돌려받기"
            assert cash0 < coin.BOOK
        finally:
            coin._file, coin.tickers, coin.candles, coin.orderbook, coin.features, coin.ob_features, coin.time.sleep = o
    # ② 실전: post_only 지정가 → 30초 안 채워지면 그 주문 번호만 취소 · 일부 채워진 만큼만 봇 보유
    bal = {"KRW": 10000.0, "XRP": 100.0}
    sent, cancels = [], []
    state_ = {"exec": 0.0, "status": "LIVE"}
    def fake(path, body=None, timeout=10):
        if path == "/v2.1/account/balance/all":
            return {"balances": [{"currency": k, "available": str(v)} for k, v in bal.items()]}
        if path == "/v2.1/order":
            sent.append(dict(body)); return {"order_id": "bot1"}
        if path == "/v2.1/order/cancel":
            cancels.append(body["order_id"]); state_["status"] = "CANCELED"; return {}
        if path == "/v2.1/order/detail":
            return {"order": {"status": state_["status"], "executed_qty": str(state_["exec"]), "average_executed_price": "999"}}
        raise AssertionError(path)
    o2 = (coinlive._post, coinlive._file, coinlive.time.sleep, os.environ.get("COINONE_ACCESS_TOKEN"), os.environ.get("COINONE_SECRET_KEY"))
    with tempfile.TemporaryDirectory() as d:
        try:
            coinlive._post = fake
            coinlive._file = lambda: Path(d) / "live.json"
            coinlive.time.sleep = lambda s_: None
            coinlive._units["xrp"] = {"unit": 1.0, "min": 5000.0, "ok": True, "t": time.time() + 1e6}
            os.environ["COINONE_ACCESS_TOKEN"] = "t"; os.environ["COINONE_SECRET_KEY"] = "s"
            c = {"coin_live": True, "coin_live_budget_krw": 0, "coin_live_strat": "K1", "coin_live_max_loss_pct": 0, "coin_fee_auto": False}
            st_ = {"id": "K1", "name": "k", "maker": True, "tp": 0.5, "sl": 0.5, "trail": 9.0, "hold": 20, "time_min": 8}
            tk = {"xrp": {"ask": 1000.0, "bid": 999.4, "last": 1000.0}}
            rows = [{"id": "K1", "name": "k", "n": 0}]
            assert coinlive.on_signal(c, "K1", "xrp", {"tp": 0.5}, st_, tk, rows), coinlive._diag
            b = sent[-1]
            assert b["type"] == "LIMIT" and b["post_only"] is True and b["price"] == "999" and b["side"] == "BUY", b
            assert not coinlive.on_signal(c, "K1", "xrp", {"tp": 0.5}, st_, tk, rows), "대기 중인 코인 또 삼"
            coinlive.tick(c, tk)
            assert "xrp" in coinlive.load()["wait"] and not cancels, "30초 전엔 기다림"
            dd = coinlive.load(); dd["wait"]["xrp"]["t"] -= 60; coinlive.store.save(coinlive._file(), dd)
            state_["exec"] = 3.0; bal["XRP"] += 3.0; bal["KRW"] -= 2997
            coinlive.tick(c, tk)
            dd = coinlive.load()
            assert cancels == ["bot1"] and not dd["wait"] and abs(dd["pos"]["xrp"]["qty"] - 3.0) < 1e-9, (cancels, dd)
            assert dd["pos"]["xrp"]["maker"] and abs(bal["XRP"] - 103.0) < 1e-9
            # 실전 끄면 걸어 둔 주문 바로 취소
            dd["pos"] = {}; coinlive.store.save(coinlive._file(), dd)
            state_.update(exec=0.0, status="LIVE"); cancels.clear()
            assert coinlive.on_signal(c, "K1", "xrp", {"tp": 0.5}, st_, tk, rows)
            coinlive.tick(dict(c, coin_live=False), tk)
            assert cancels == ["bot1"] and not coinlive.load()["wait"] and not coinlive.load()["pos"]
        finally:
            coinlive._post, coinlive._file, coinlive.time.sleep = o2[0], o2[1], o2[2]
            for k, v in (("COINONE_ACCESS_TOKEN", o2[3]), ("COINONE_SECRET_KEY", o2[4])):
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


@case
def 이PC_관리_상태와_작업():
    import time
    from . import pcsetup
    d = pcsetup.status()
    assert {"git", "connected", "conflict", "autostart", "jobs", "sync"} <= set(d), d
    assert not pcsetup.start("모르는것")["ok"]
    import threading as _th
    go = _th.Event()
    pcsetup._job("t", lambda say: (say("하나"), go.wait(5), True)[2])
    assert not pcsetup._job("t", lambda say: True)["ok"], "같은 일 동시에 두 번 안 함"
    go.set()
    for _ in range(50):
        if not pcsetup.JOBS["t"]["running"]:
            break
        time.sleep(0.05)
    assert pcsetup.JOBS["t"]["ok"] is True and pcsetup.JOBS["t"]["log"] == ["하나"]
    pcsetup.JOBS.pop("t", None)
    assert "_staged_safe" in Path(pcsetup.__file__).read_text(encoding="utf-8"), "올리기 전 키·기록 거르기"
    if pcsetup._startup_dir() is None:
        assert not pcsetup.autostart(True)["ok"]
    assert pcsetup.ICON.exists() and pcsetup.ICON.read_bytes()[:4] == b"\x00\x00\x01\x00", "바로가기 아이콘(.ico)"
    assert "IconLocation" in pcsetup._lnk_script("'x'", "y", 1) and pcsetup._q("a'b") == "'a''b'"
    if pcsetup.os.name != "nt":
        assert not pcsetup.desktop_shortcut()["ok"]


@case
def 개선_되돌리기는_뒤에_바뀐_파일이면_막음():
    import json as _j
    import tempfile, time
    from . import improve as im
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        o = (im.COMPANY_DIR, im.BACKUP_ROOT, im.HISTORY)
        im.COMPANY_DIR, im.BACKUP_ROOT, im.HISTORY = root, root / "bk", root / "h.json"
        try:
            f = root / "engine" / "x.py"
            f.parent.mkdir(parents=True)
            f.write_text("A")
            bk = root / "bk" / "j1"
            (bk / "engine").mkdir(parents=True)
            (bk / "engine" / "x.py").write_text("A")
            f.write_text("B")   # j1 이 적용한 모양
            (bk / "_manifest.json").write_text(_j.dumps([{"path": "engine/x.py", "existed": True, "after": im._sha(f)}]))
            im._save([{"id": "j1", "status": "applied", "request": "개선1", "applied": "2026-12-01T00:00:00"}])
            f.write_text("C")   # 그 뒤 또 바뀜
            r = im.rollback("j1")
            assert not r["ok"] and f.read_text() == "C", r
            f.write_text("B")
            assert im.rollback("j1")["ok"] and f.read_text() == "A", "그 뒤 안 바뀌었으면 원래대로"
        finally:
            im.COMPANY_DIR, im.BACKUP_ROOT, im.HISTORY = o


@case
def 채팅_설정은_바로_적용_되돌리기는_원래값으로_실전은_불가():
    import tempfile, time
    from . import autotrade as at
    with tempfile.TemporaryDirectory() as d:
        orig, ev = at.CONFIG, at.event
        at.CONFIG = Path(d) / "a.json"
        at.event = lambda *a, **k: None
        try:
            before = at.config()["partial_tp_pct"]
            acts = at.find_actions("[[TRADE_SET: partial_tp_pct=2.5 | 일찍]] [[TRADE_SET: coin_live=true | x]] [[TRADE_MODE: live | x]]")
            assert [a["type"] for a in acts] == ["set"], "실전 켜기·실전 모드는 채팅으로 안 됨"
            u = at.undo_info(acts[0])
            assert at.apply_action(acts[0])["ok"] and at.config()["partial_tp_pct"] == 2.5
            assert at.undo_action(u)["ok"] and at.config()["partial_tp_pct"] == before, "되돌리면 원래 값"
            assert not at.undo_action({"cfg": {"없는키": 1}})["ok"]
            ex = at.find_actions("[[TRADE_EXCLUDE: TSLA | x]]")[0]
            u2 = at.undo_info(ex)
            at.apply_action(ex)
            assert "TSLA" in at.config()["exclude"]
            at.undo_action(u2)
            assert "TSLA" not in at.config()["exclude"]
        finally:
            at.CONFIG, at.event = orig, ev


@case
def 손절_1초_감시는_조회만_선에_닿으면_바로_깨움():
    import threading as _th
    import types
    from . import stopguard as sg
    from . import toss
    assert sg.near(-2.1, 4) and not sg.near(-1.9, 4)
    assert sg.trigger(-3.95, 4, False) and not sg.trigger(-3.0, 4, False) and sg.trigger(-2.5, 4, True)
    st = {"bot_pos": {"005930": {"qty": 5, "avg": 100.0}}, "paper": {"positions": {"000660": {"qty": 3, "avg": 100.0}, "111111": {"qty": 1, "avg": 100.0}}},
          "style": {"111111": "swing"}}
    fake = types.SimpleNamespace(state=lambda: st, _mkt=lambda k: "KR", _exit_at={"KR": 99.0}, _kick=_th.Event())
    px = {"005930": 96.0, "000660": 99.0}
    orig = toss.prices
    asked = []
    toss.prices = lambda syms: (asked.append(sorted(syms)), {k: {"price": px[k]} for k in syms if k in px})[1]
    try:
        c = {"stop_loss_pct": 4.0, "early_stop": "off"}
        prev = sg._step(fake, "KR", c, {})
        assert asked[-1] == ["000660", "005930"], "처음엔 급등 보유 전부 (스윙 제외)"
        assert fake._kick.is_set() and fake._exit_at["KR"] == 0.0, "손절선(-4%) 닿은 005930 → 바로 깨움"
        fake._kick.clear(); fake._exit_at["KR"] = 99.0
        sg._step(fake, "KR", c, prev)
        assert asked[-1] == ["005930"], "다음부턴 손절선 가까운 종목만 조회"
        assert not fake._kick.is_set(), "같은 종목은 3초에 한 번만"
    finally:
        toss.prices = orig
        sg._last.clear()
    src = Path(sg.__file__).read_text(encoding="utf-8")
    assert not any(w in src for w in ("place_limit_order", "cancel_order", "_execute", "_post(")), "손절 감시는 조회만"


@case
def 클로드_코드는_API키_없이_실행_403이면_저장토큰_빼고_재시도():
    import os
    from . import providers as pv
    old = (dict(os.environ), pv._drop_token[0])
    try:
        os.environ.update(ANTHROPIC_API_KEY="k", ANTHROPIC_BASE_URL="u", CLAUDE_CODE_OAUTH_TOKEN="t"); pv._drop_token[0] = False
        e = pv.cli_env()
        assert "ANTHROPIC_API_KEY" not in e and "ANTHROPIC_BASE_URL" not in e and e.get("CLAUDE_CODE_OAUTH_TOKEN") == "t"
        assert not pv.note_forbidden("timeout") and pv.note_forbidden('API Error: 403 {"type":"permission_error"}')
        assert "CLAUDE_CODE_OAUTH_TOKEN" not in pv.cli_env() and not pv.note_forbidden("403")   # 한 번만
        calls = []
        def once(*a, **k):
            calls.append(1)
            if len(calls) == 1:
                raise pv.ProviderError("Claude Code 오류 (코드 1): 403 permission_error")
            return "ok"
        o = pv._chat_claudecode_once; pv._chat_claudecode_once = once; pv._drop_token[0] = False
        try:
            assert pv._chat_claudecode(None, "", [], None, None, False) == "ok" and len(calls) == 2
        finally:
            pv._chat_claudecode_once = o
        src = (Path(pv.__file__).parent / "improve.py").read_text(encoding="utf-8")
        assert "env=pv.cli_env()" in src, "개선 작업도 API 키 빼고 실행"
    finally:
        os.environ.clear(); os.environ.update(old[0]); pv._drop_token[0] = old[1]


@case
def 급등_후보_가격상한은_실전과_가상_중_큰_쪽():
    from . import autotrade as at
    assert at.scan_order_cap({"order": 2000}, {"surge": {"order": 300000}}) == 300000, "실전 현금이 적으면 가상 후보까지 0건"
    assert at.scan_order_cap({"order": 500000}, {"surge": {"order": 100000}}) == 500000
    assert at.scan_order_cap({"order": 0}, {}) == 0
    src = Path(at.__file__).read_text(encoding="utf-8")
    assert '"max_order_krw": scan_order_cap(caps, lane_caps)' in src, "급등 후보 찾기가 실전 한도만 씀"


@case
def 휴장일은_토스_공식_형식으로_알아봄():
    from . import autotrade as at, toss
    ses = {"startTime": "x", "endTime": "y"}
    o = toss._get
    try:
        def op(market, today, day="2026-12-25"):
            toss._get = lambda path, **k: {"today": today, "previousBusinessDay": {"date": "2026-12-24"}, "nextBusinessDay": {"date": "2026-12-28"}}
            return at._calendar_open(market, day)
        d = {"date": "2026-12-25"}
        assert op("KR", {**d, "integrated": None}) is False, "국장 휴장일을 못 알아봄"
        assert op("KR", {**d, "integrated": {"preMarket": None, "regularMarket": ses}}) is True, "프리장만 쉬는 날을 휴장으로 봄"
        assert op("US", {**d, "dayMarket": None, "preMarket": None, "regularMarket": None, "afterMarket": None}) is False, "미장 휴장일을 못 알아봄"
        assert op("US", {**d, "regularMarket": ses}) is True
        assert op("KR", {"date": "2026-12-24", "integrated": None}) is None, "다른 날짜로 휴장 판단"
        assert op("KR", d) is None, "정보가 없는데 휴장으로 판단"
    finally:
        toss._get = o


@case
def 초반돌파는_상위_종목만_1분봉_확인():
    from . import picker
    rows = {f"S{i}": {"prev": 100.0} for i in range(1000)}
    px = {f"S{i}": 90.0 + i * 0.02 for i in range(1000)}   # -10% ~ +9.98%
    got = picker.breakout_shortlist(px, rows)
    assert len(got) == picker.BREAKOUT_SCAN_MAX <= 100, "1분봉 조회가 너무 많아 한 바퀴가 몇 분"
    assert all(106.0 < p < 108.0 for p in got.values()), "많이 오른 순·+8% 미만이 아님"
    assert picker.breakout_shortlist({"S0": 0, "S1": 101.0}, rows) == {"S1": 101.0}
    assert "breakout_shortlist(prices, rows)" in Path(picker.__file__).read_text(encoding="utf-8")


@case
def 내자산_토스_코인_합계_조회만():
    from . import assets
    h = {"items": [{"symbol": "AAPL", "name": "애플", "quantity": 2, "averagePurchasePrice": {"usd": 100}, "lastPrice": {"usd": 110}, "currency": "USD"},
                   {"symbol": "005930", "name": "삼성전자", "quantity": "10", "averagePurchasePrice": 70000, "lastPrice": 63000,
                    "profitLoss": {"amount": -70000, "rate": -0.1}}],
         "dailyProfitLoss": {"amount": 1, "rate": 0.012}}
    t = assets.parse_toss(h, {"KRW": 100000.0, "USD": 10.0}, 1000.0, {"005930"})
    a, s = {r["sym"]: r for r in t["rows"]}["AAPL"], {r["sym"]: r for r in t["rows"]}["005930"]
    assert a["value"] == 220000 and a["pl"] == 20000 and a["ret"] == 10.0 and not a["bot"], a
    assert s["value"] == 630000 and s["ret"] == -10.0 and s["bot"], s
    assert t["stock"] == 850000 and t["cash"] == 110000 and t["total"] == 960000, t
    assert t["pl"] == 850000 - 900000 and t["day_rate"] == 1.2, t
    src = Path(assets.__file__).read_text(encoding="utf-8")
    assert not any(w in src for w in ("place_order", "cancel", "order(", "notify", "gitsync", "report")), "자산 화면은 조회만 · 밖으로 안 보냄"
    # 📡 실시간 변동 기록: 20초 간격 · 못 받은 쪽은 None · _cache 에만 저장
    import tempfile, time
    old = (assets.HIST_DIR, dict(assets._hist))
    try:
        assets.HIST_DIR = Path(tempfile.mkdtemp()) / "_cache" / "assets_hist"
        assets._hist.update(day="", pts=[])
        t0 = time.mktime(time.strptime("2026-12-17 10:00:00", "%Y-%m-%d %H:%M:%S"))
        assets.record(100, 50, t0); assets.record(101, 51, t0 + 5); assets.record(None, 52, t0 + 25); assets.record(None, None, t0 + 60)
        pts = assets._hist["pts"]
        assert [p[1:] for p in pts] == [[100, 50], [None, 52]], pts
        assert assets.first(pts, 1) == 100 and (assets.HIST_DIR / "2026-12-17.json").exists()
        assert len(assets.thin(list(range(1000)), 50)) == 50 and assets.thin([1, 2]) == [1, 2]
        assert "_cache" in str(old[0])
    finally:
        assets.HIST_DIR = old[0]; assets._hist.clear(); assets._hist.update(old[1])


def run(verbose: bool = True) -> tuple[int, int, list[str]]:
    fails = []
    for fn in CASES:
        try:
            fn()
            if verbose:
                print(f"  ✅ {fn.__name__.replace('_', ' ')}")
        except Exception as e:
            fails.append(f"{fn.__name__}: {type(e).__name__} {e}"[:300])
            if verbose:
                print(f"  ❌ {fn.__name__.replace('_', ' ')} — {type(e).__name__}: {e}")
                traceback.print_exc(limit=2)
    return len(CASES) - len(fails), len(CASES), fails


def main() -> int:
    print("🧪 자체 점검")
    ok, n, fails = run()
    print(f"\n{ok}/{n} 통과" + ("" if not fails else " — 실패한 게 있어요"))
    return 0 if not fails else 1


if __name__ == "__main__":
    raise SystemExit(main())
