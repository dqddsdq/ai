# 오토클리커

현재 마우스 커서 위치에서 왼쪽 버튼을 자동으로 클릭합니다. 초당 최대 1000번까지 설정할 수 있습니다.

- 초당 클릭 수(1~1000)를 입력하고 **F6** 키로 시작/정지합니다. 창이 선택돼 있지 않아도 작동합니다.
- Windows 실행 파일(`AutoMouse.exe`)은 GitHub Actions의 "Build auto mouse exe" 빌드 결과물에서 받을 수 있습니다.

## 파이썬으로 실행

```bash
pip install pynput
python auto_mouse.py
```

macOS는 *시스템 설정 → 개인정보 보호 및 보안 → 손쉬운 사용*에서 터미널(또는 Python)에 권한을 줘야 합니다.
