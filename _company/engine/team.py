"""팀 토론: 같은 팀 팀원들이 각자 관점으로 답하고 → 심사로 비교해 → 가장 좋은 최종 답 하나.

  팀원 답변은 동시에(병렬) 만들어서 시간은 '가장 느린 팀원 + 심사' 만큼만 걸립니다.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from . import agents as ag
from . import providers as pv

def team_config(team: str) -> dict:
    """_agents/<팀>/team.json — 예: {"web": true, "market_data": true}"""
    try:
        return json.loads((ag.AGENTS_DIR / team / "team.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def settings() -> dict:
    """_shared/settings.json — max_parallel, team_mode"""
    try:
        return json.loads((ag.SHARED_DIR / "settings.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def fast_spec(override: str | None = None):
    """팀 배정·종목 찾기처럼 짧은 판단용 빠른 모델 (CEO 팀 member_model, 기본 Haiku). 사용자가 모델을 고르면 그걸 씀."""
    return pv.parse_model(override or team_config("ceo").get("member_model") or "claudecode:haiku")


# ═══ 검토 파이프라인: 초안 1 → 검토 2 (근거 / 숫자·논리) → 수정 → 최종 승인 3 → 마지막 수정 ═══
# 중간 검토 기본 구성: Claude 3 (항상) + 다른 AI 3 (무료 사용량이 있을 때만 참여, 안 되면 빠짐)
# models: 앞에서부터 쓸 수 있는 첫 번째 AI 를 씀. "freellm:#1" = .env FREELLM_MODELS 의 1번째 모델
# 최종 승인 기본 구성: Claude 3
@dataclass
class Step:
    id: str
    title: str
    member: str
    view: str = ""
    text: str = ""
    verdict: str = ""     # pass / fix / approve / reject / ""
    error: str = ""
    model: str = ""       # 이 단계를 맡은 AI (화면의 '담당 AI' 표시용)
    reads: list = None    # 이 단계가 읽은 다른 단계 id (AI 끼리 주고받는 것 표시용)
    kind: str = ""        # write / review / approve (화면의 작업 화면 모양)

    def as_dict(self) -> dict:
        return {"id": self.id, "title": self.title, "member": self.member, "view": self.view,
                "text": self.text, "verdict": self.verdict, "error": self.error, "model": self.model,
                "reads": self.reads or [], "kind": self.kind}

