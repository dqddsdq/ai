@echo off
chcp 65001 > nul
cd /d "%~dp0.."
title GitHub 연결
rem 이 PC 의 ai 폴더를 GitHub 저장소(dqddsdq/ai)와 연결합니다. 코드만 동기화 — 키·학습 기록·개인 자료는 안 올라가요.

where git > nul 2>&1
if errorlevel 1 (
  echo [필요] Git 이 없어요. 아래 중 하나로 설치한 뒤 이 파일을 다시 실행하세요.
  echo   1. PowerShell 에서:  winget install --id Git.Git -e
  echo   2. 또는 https://git-scm.com/download/win 에서 받아 설치 ^(옵션은 기본값 그대로^)
  pause
  exit /b 1
)

if not exist ".git" git init -q
git remote get-url sync > nul 2>&1
if errorlevel 1 git remote add sync https://github.com/dqddsdq/ai.git
git config user.name > nul 2>&1 || git config user.name "CompanyAI PC"
git config user.email > nul 2>&1 || git config user.email "companyai-pc@users.noreply.github.com"
git config core.autocrlf true

echo [1/3] GitHub 에서 최신 코드 정보 받는 중... (처음이면 브라우저로 GitHub 로그인 창이 떠요)
git fetch sync claude/build-ai-qnubm7
if errorlevel 1 (
  echo [오류] 받기 실패. 인터넷과 GitHub 로그인을 확인하세요.
  pause
  exit /b 1
)

echo [2/3] 이 폴더를 동기화 브랜치에 연결 (지금 있는 파일은 하나도 안 지워요)
set "B=claude/build-ai-qnubm7"
set "CUR="
git rev-parse -q --verify HEAD > nul 2>&1
if not errorlevel 1 for /f %%b in ('git rev-parse --abbrev-ref HEAD') do set "CUR=%%b"
if /i "%CUR%"=="%B%" goto SETTLE
git symbolic-ref HEAD refs/heads/%B%
git reset -q --mixed sync/%B%
:SETTLE
git branch -q --set-upstream-to=sync/%B% 2> nul

echo [3/3] 코드 맞추기 - PC 에만 다른 코드는 GitHub 백업 브랜치에 보관하고, 코드는 GitHub 최신으로
set "P=_company/engine _company/tests _company/_agents/trader/prompt.md _company/_agents/trader/goal.md _company/_agents/trader/team.json _company/requirements.txt"
git add -A -- %P%
git diff --cached --quiet || git commit -q -m "PC 코드 (연결 때 보관)"
set "AHEAD=0"
for /f %%n in ('git rev-list --count sync/%B%..HEAD') do set "AHEAD=%%n"
if not "%AHEAD%"=="0" goto BACKUP
git merge -q --ff-only sync/%B%
echo        GitHub 최신 코드로 맞췄어요
goto FIN
:BACKUP
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd-HHmm"') do set "TS=%%i"
git push -q sync HEAD:refs/heads/pc-backup/%TS%
if errorlevel 1 (
  echo [오류] PC 코드 백업 올리기 실패 - 아무것도 안 바꾸고 멈춰요. GitHub 로그인을 확인하세요.
  pause
  exit /b 1
)
git branch -f pc-backup-%TS% HEAD
git reset -q --mixed sync/%B%
git checkout sync/%B% -- %P%
echo        PC 에만 있던 코드는 GitHub 'pc-backup/%TS%' 에 보관했고, 코드는 GitHub 최신으로 맞췄어요
echo        Claude 에게 "백업 pc-backup/%TS% 확인해줘" 라고 하면 필요한 것만 합쳐요
:FIN

echo.
echo [완료] 이제 앱이 1시간마다, 그리고 자동 개선이 적용될 때마다 GitHub 와 자동으로 맞춰요.
echo        다음부터는 앱 화면 왼쪽 '이 PC' 에서 버튼으로 다 할 수 있어요.
pause
