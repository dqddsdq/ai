#!/usr/bin/env python3
"""JARVIS - 내 컴퓨터에서 명령을 수행하는 개인 AI 비서.

사용법:
    python jarvis.py          # 위험할 수 있는 작업은 실행 전에 확인
    python jarvis.py --auto   # 확인 없이 바로 실행 (주의)
"""

import argparse
import os
import platform
import subprocess
import sys
import webbrowser
from pathlib import Path

import anthropic

MODEL = "claude-opus-5-5"
MAX_OUTPUT_CHARS = 20000

SYSTEM_PROMPT = f"""너는 JARVIS, 사용자의 컴퓨터에서 일하는 개인 AI 비서다.
사용자의 요청을 도구로 직접 수행하고, 끝나면 한국어로 짧게 결과를 보고한다.

환경: {platform.system()} {platform.release()}, 작업 폴더: {os.getcwd()}

- 셸 명령, 파일 읽기·쓰기, 웹 검색, 브라우저 열기를 할 수 있다.
- 요청이 모호하면 추측하지 말고 한 번 짧게 물어본다.
- 파일 삭제처럼 되돌리기 어려운 작업은 무엇을 할지 먼저 말한다.
- 도구가 거절되면(사용자가 승인 안 함) 다른 방법을 제안하거나 멈춘다."""

TOOLS = [
    {
        "name": "run_command",
        "description": "사용자의 컴퓨터에서 셸 명령을 실행하고 stdout/stderr를 돌려준다. "
        "프로그램 실행, 시스템 정보 확인, 파일 관리, 설치 등에 사용.",
        "input_schema": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "실행할 셸 명령"},
                "timeout": {"type": "integer", "description": "초 단위 제한시간 (기본 120)"},
            },
            "required": ["command"],
            "additionalProperties": False,
        },
    },
    {
        "name": "read_file",
        "description": "텍스트 파일 내용을 읽는다.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "write_file",
        "description": "텍스트 파일을 만들거나 덮어쓴다.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
            },
            "required": ["path", "content"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_dir",
        "description": "폴더 안의 파일과 하위 폴더 목록을 보여준다.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "open_url",
        "description": "기본 브라우저로 웹 주소를 연다.",
        "input_schema": {
            "type": "object",
            "properties": {"url": {"type": "string"}},
            "required": ["url"],
            "additionalProperties": False,
        },
    },
    # Anthropic 서버에서 실행되는 웹 검색 도구
    {"type": "web_search_20260318", "name": "web_search", "max_uses": 5},
]

# 실행 전에 사용자 승인이 필요한 도구
NEEDS_APPROVAL = {"run_command", "write_file"}


def truncate(text: str) -> str:
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    return text[:MAX_OUTPUT_CHARS] + f"\n... (총 {len(text)}자 중 일부만 표시)"


def run_tool(name: str, args: dict) -> tuple[str, bool]:
    """도구를 실행하고 (결과 텍스트, 오류 여부)를 돌려준다."""
    try:
        if name == "run_command":
            proc = subprocess.run(
                args["command"],
                shell=True,
                capture_output=True,
                text=True,
                timeout=args.get("timeout", 120),
            )
            out = f"exit code: {proc.returncode}\n"
            if proc.stdout:
                out += f"[stdout]\n{proc.stdout}\n"
            if proc.stderr:
                out += f"[stderr]\n{proc.stderr}\n"
            return truncate(out), proc.returncode != 0
        if name == "read_file":
            return truncate(Path(args["path"]).expanduser().read_text(encoding="utf-8", errors="replace")), False
        if name == "write_file":
            path = Path(args["path"]).expanduser()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(args["content"], encoding="utf-8")
            return f"저장 완료: {path} ({len(args['content'])}자)", False
        if name == "list_dir":
            path = Path(args["path"]).expanduser()
            entries = sorted(path.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
            lines = [f"{'[폴더]' if p.is_dir() else '      '} {p.name}" for p in entries[:500]]
            return "\n".join(lines) or "(비어 있음)", False
        if name == "open_url":
            webbrowser.open(args["url"])
            return f"브라우저에서 열었습니다: {args['url']}", False
        return f"알 수 없는 도구: {name}", True
    except subprocess.TimeoutExpired:
        return "시간 초과로 명령이 중단되었습니다.", True
    except Exception as e:  # 도구 오류는 모델에게 그대로 알려준다
        return f"오류: {type(e).__name__}: {e}", True


def describe(name: str, args: dict) -> str:
    if name == "run_command":
        return f"명령 실행: {args['command']}"
    if name == "write_file":
        preview = args["content"][:300]
        return f"파일 쓰기: {args['path']}\n--- 내용 미리보기 ---\n{preview}"
    return f"{name}: {args}"


def approve(name: str, args: dict, auto: bool) -> bool:
    if auto or name not in NEEDS_APPROVAL:
        return True
    print(f"\n\033[33m[승인 필요] {describe(name, args)}\033[0m")
    answer = input("실행할까요? (y/n) ").strip().lower()
    return answer in ("y", "yes", "ㅛ", "네", "예", "응")


def chat_turn(client: anthropic.Anthropic, messages: list, auto: bool) -> None:
    """사용자 메시지 하나를 처리한다: 모델이 도구 사용을 멈출 때까지 반복."""
    while True:
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=16000,
            system=SYSTEM_PROMPT,
            tools=TOOLS,
            messages=messages,
            output_config={"effort": "medium"},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        messages.append({"role": "assistant", "content": response.content})

        for block in response.content:
            if block.type == "text" and block.text.strip():
                print(f"\n\033[36mJARVIS:\033[0m {block.text}")

        if response.stop_reason == "refusal":
            print("\n(이 요청은 처리할 수 없습니다.)")
            return
        if response.stop_reason == "max_tokens":
            print("\n(응답이 너무 길어 중간에 끊겼습니다.)")
            return
        if response.stop_reason == "pause_turn":
            continue  # 서버 도구(웹 검색)가 이어서 진행
        if response.stop_reason != "tool_use":
            return

        results = []
        for block in response.content:
            if block.type != "tool_use":
                continue
            if approve(block.name, block.input, auto):
                print(f"\033[90m  ▶ {describe(block.name, block.input).splitlines()[0]}\033[0m")
                text, is_error = run_tool(block.name, block.input)
            else:
                text, is_error = "사용자가 이 작업을 승인하지 않았습니다.", True
            results.append(
                {"type": "tool_result", "tool_use_id": block.id, "content": text, "is_error": is_error}
            )
        messages.append({"role": "user", "content": results})


def main() -> None:
    parser = argparse.ArgumentParser(description="JARVIS 개인 AI 비서")
    parser.add_argument("--auto", action="store_true", help="명령 실행·파일 쓰기를 확인 없이 진행")
    opts = parser.parse_args()

    client = anthropic.Anthropic()
    messages: list = []

    print("JARVIS 준비 완료. 무엇을 도와드릴까요? (종료: exit, 대화 초기화: reset)")
    if opts.auto:
        print("\033[31m주의: --auto 모드에서는 명령이 확인 없이 실행됩니다.\033[0m")

    while True:
        try:
            user_input = input("\n\033[32m나:\033[0m ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n종료합니다.")
            return
        if not user_input:
            continue
        if user_input.lower() in ("exit", "quit", "종료"):
            print("종료합니다.")
            return
        if user_input.lower() in ("reset", "초기화"):
            messages.clear()
            print("대화를 초기화했습니다.")
            continue

        start = len(messages)
        messages.append({"role": "user", "content": user_input})
        try:
            chat_turn(client, messages, opts.auto)
        except KeyboardInterrupt:
            print("\n(작업을 중단했습니다.)")
            del messages[start:]  # 끝나지 않은 이번 요청은 대화에서 뺀다
        except anthropic.AuthenticationError:
            print("인증 실패: `ant auth login`으로 로그인하거나 ANTHROPIC_API_KEY를 설정하세요.")
            sys.exit(1)
        except anthropic.RateLimitError:
            print("요청 한도 초과입니다. 잠시 후 다시 시도하세요.")
            del messages[start:]
        except anthropic.APIStatusError as e:
            print(f"API 오류 ({e.status_code}): {e.message}")
            del messages[start:]
        except anthropic.APIConnectionError:
            print("네트워크 연결 오류입니다. 인터넷 연결을 확인하세요.")
            del messages[start:]


if __name__ == "__main__":
    main()
