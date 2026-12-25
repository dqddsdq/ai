"""DART(금융감독원 전자공시) 연결 — 국내 상장사 공시·실적 원문 숫자.

.env 의 DART_API_KEY 가 있으면 동작합니다 (🧰 도구 화면에서 입력).
- 회사 목록(종목코드 ↔ 회사 고유번호)은 _cache/dart_corp.json 에 7일 보관
- 최근 공시 목록, 최근 정기보고서(분기·반기·사업보고서)의 매출·영업이익·순이익
- 종목코드가 맞는지 공식 회사명으로 확인 (AI 가 코드를 잘못 짚는 것 방지)
"""

from __future__ import annotations

import io
import json
import os
import re
import time
import urllib.parse
import urllib.request
import zipfile
import xml.etree.ElementTree as ET

from .agents import COMPANY_DIR

BASE = "https://opendart.fss.or.kr/api/"
CORP_CACHE = COMPANY_DIR / "_cache" / "dart_corp.json"
CORP_TTL = 7 * 86400
REPORTS = {"11013": "1분기보고서", "11012": "반기보고서", "11014": "3분기보고서", "11011": "사업보고서"}
STATUS = {"010": "등록되지 않은 키", "011": "사용할 수 없는 키", "012": "접근할 수 없는 IP", "020": "오늘 요청 한도 초과",
          "100": "잘못된 값", "800": "DART 점검 중", "900": "DART 오류"}
ACCOUNTS = [("매출액", ("매출액", "수익(매출액)", "영업수익", "매출")), ("영업이익", ("영업이익", "영업이익(손실)")),
            ("당기순이익", ("당기순이익", "당기순이익(손실)", "분기순이익", "반기순이익"))]

_corp: dict | None = None
_mem: dict[str, tuple[float, object]] = {}


class DartError(RuntimeError):
    pass


def enabled() -> bool:
    return bool(os.environ.get("DART_API_KEY", "").strip())


def _get(endpoint: str, raw: bool = False, **params):
    key = os.environ.get("DART_API_KEY", "").strip()
    if not key:
        raise DartError("DART 키가 없어요 (🧰 도구 화면에서 입력)")
    url = BASE + endpoint + "?" + urllib.parse.urlencode({"crtfc_key": key, **params})
    try:
        with urllib.request.urlopen(url, timeout=60 if raw else 20) as r:
            body = r.read()
    except Exception as e:  # 네트워크 오류 메시지에 키가 섞이지 않게 주소는 빼고 알림
        raise DartError(f"DART 접속 실패: {type(e).__name__}") from None
    if raw:
        return body
    data = json.loads(body)
    st = data.get("status")
    if st not in ("000", "013"):
        raise DartError(f"DART: {STATUS.get(st, data.get('message', st))}")
    return data


def _cached(key: str, ttl: float, fn):
    hit = _mem.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    val = fn()
    _mem[key] = (time.time(), val)
    return val


# ── 회사 목록 ──
def corps() -> dict:
    """{'by_stock': {종목코드: [고유번호, 회사명]}, 'by_name': {회사명: 종목코드}} — 상장사만."""
    global _corp
    if _corp is not None:
        return _corp
    if CORP_CACHE.is_file() and time.time() - CORP_CACHE.stat().st_mtime < CORP_TTL:
        _corp = json.loads(CORP_CACHE.read_text(encoding="utf-8"))
        return _corp
    body = _get("corpCode.xml", raw=True)
    if not body.startswith(b"PK"):  # 오류면 zip 대신 JSON/XML 이 옴
        m = re.search(rb"<status>(\d+)</status>", body) or re.search(rb'"status"\s*:\s*"(\d+)"', body)
        raise DartError(f"DART: {STATUS.get(m.group(1).decode(), '회사 목록 못 받음') if m else '회사 목록 못 받음'}")
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        root = ET.fromstring(z.read(z.namelist()[0]))
    by_stock, by_name = {}, {}
    for el in root.iter("list"):
        stock = (el.findtext("stock_code") or "").strip()
        if not stock:
            continue
        name = (el.findtext("corp_name") or "").strip()
        by_stock[stock] = [el.findtext("corp_code").strip(), name]
        by_name[name] = stock
    _corp = {"by_stock": by_stock, "by_name": by_name}
    CORP_CACHE.parent.mkdir(parents=True, exist_ok=True)
    CORP_CACHE.write_text(json.dumps(_corp, ensure_ascii=False), encoding="utf-8")
    return _corp


def lookup(stock_code: str) -> tuple[str, str] | None:
    """종목코드 6자리 → (고유번호, 공식 회사명)"""
    v = corps()["by_stock"].get(stock_code)
    return (v[0], v[1]) if v else None


# ── 공시·실적 ──
ROUTINE = re.compile(r"임원ㆍ주요주주특정증권등소유상황보고서|주식등의대량보유상황보고서|최대주주등소유주식변동신고서")


PRELIM = re.compile(r"\(잠정\)실적|잠정실적|영업실적등에대한전망")


def _num(s) -> int | None:
    s = str(s or "").replace(",", "").strip()
    return int(s) if re.fullmatch(r"-?\d+", s) else None

