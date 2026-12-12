"""간단한 오토마우스(오토클리커) - 초당 최대 1000회

- F6 : 시작 / 정지
- 초당 클릭 수(CPS, 1~1000), 마우스 버튼, 단일/더블 클릭, 반복 횟수(0 = 무한) 설정
- 현재 커서 위치에서 클릭

렉 없이 빠르게 돌리기 위한 처리
- Windows 타이머 해상도를 1ms로 올림 (기본 약 15.6ms)
- 남은 시간이 짧으면 sleep 대신 정밀 대기(perf_counter)로 간격을 맞춤
- 실행 중에는 화면을 갱신하지 않음
- 밀렸을 때 한꺼번에 몰아서 클릭하지 않음

필요 패키지: pip install pynput
"""
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox

from pynput.keyboard import Key, Listener
from pynput.mouse import Button, Controller

HOTKEY = Key.f6
MAX_CPS = 1000
BUTTONS = {"왼쪽": Button.left, "오른쪽": Button.right, "가운데": Button.middle}

if sys.platform == "win32":
    import ctypes

    _winmm = ctypes.WinDLL("winmm")

    def timer_hi_res(on: bool):
        (_winmm.timeBeginPeriod if on else _winmm.timeEndPeriod)(1)
else:
    def timer_hi_res(on: bool):
        pass


class AutoMouse:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.mouse = Controller()
        self.running = threading.Event()
        self.count = 0

        root.title("오토마우스")
        root.resizable(False, False)
        root.attributes("-topmost", True)

        frm = ttk.Frame(root, padding=12)
        frm.grid()

        ttk.Label(frm, text=f"초당 클릭 수 (1~{MAX_CPS})").grid(row=0, column=0, sticky="w")
        self.cps = tk.StringVar(value="20")
        ttk.Entry(frm, textvariable=self.cps, width=10).grid(row=0, column=1, pady=2)

        ttk.Label(frm, text="마우스 버튼").grid(row=1, column=0, sticky="w")
        self.button = tk.StringVar(value="왼쪽")
        ttk.Combobox(frm, textvariable=self.button, values=list(BUTTONS),
                     state="readonly", width=8).grid(row=1, column=1, pady=2)

        ttk.Label(frm, text="클릭 종류").grid(row=2, column=0, sticky="w")
        self.click_type = tk.StringVar(value="단일")
        ttk.Combobox(frm, textvariable=self.click_type, values=["단일", "더블"],
                     state="readonly", width=8).grid(row=2, column=1, pady=2)

        ttk.Label(frm, text="반복 횟수 (0=무한)").grid(row=3, column=0, sticky="w")
        self.repeat = tk.StringVar(value="0")
        ttk.Entry(frm, textvariable=self.repeat, width=10).grid(row=3, column=1, pady=2)

        self.toggle_btn = ttk.Button(frm, text="시작 (F6)", command=self.toggle)
        self.toggle_btn.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(10, 4))

        self.status = tk.StringVar(value="대기 중")
        ttk.Label(frm, textvariable=self.status).grid(row=5, column=0, columnspan=2)

        # 전역 단축키 (창이 포커스가 없어도 동작)
        self.listener = Listener(on_press=self.on_key)
        self.listener.daemon = True
        self.listener.start()

        root.protocol("WM_DELETE_WINDOW", self.quit)

    # ---------- 조작 ----------
    def on_key(self, key):
        if key == HOTKEY:
            self.root.after(0, self.toggle)

    def toggle(self):
        if self.running.is_set():
            self.stop()
        else:
            self.start()

    def start(self):
        try:
            cps = float(self.cps.get())
            repeat = int(self.repeat.get())
            if not (0 < cps <= MAX_CPS) or repeat < 0:
                raise ValueError
        except ValueError:
            messagebox.showerror(
                "입력 오류", f"초당 클릭 수는 1~{MAX_CPS}, 반복 횟수는 0 이상의 정수로 입력하세요.")
            return

        button = BUTTONS[self.button.get()]
        clicks = 2 if self.click_type.get() == "더블" else 1

        self.count = 0
        self.running.set()
        timer_hi_res(True)
        self.toggle_btn.config(text="정지 (F6)")
        threading.Thread(target=self.click_loop,
                         args=(1.0 / cps, repeat, button, clicks), daemon=True).start()
        self.status.set("실행 중")

    def stop(self):
        if self.running.is_set():
            self.running.clear()
            timer_hi_res(False)
        self.toggle_btn.config(text="시작 (F6)")
        self.status.set("정지됨")

    def quit(self):
        self.stop()
        self.listener.stop()
        self.root.destroy()

    # ---------- 클릭 루프 (별도 스레드) ----------
    def click_loop(self, period, repeat, button, clicks):
        click = self.mouse.click
        running = self.running.is_set
        now = time.perf_counter
        next_t = now()

        while running() and (repeat == 0 or self.count < repeat):
            click(button, clicks)
            self.count += 1

            next_t += period
            t = now()
            if t - next_t > 0.05:  # 50ms 넘게 밀리면 몰아치지 않고 기준을 새로 잡음
                next_t = t
                continue
            # 2ms 이상 남으면 sleep, 그 이하는 정밀 대기
            while (left := next_t - now()) > 0:
                if left > 0.002:
                    time.sleep(left - 0.0015)
                if not running():
                    return

        self.root.after(0, self.stop)


if __name__ == "__main__":
    root = tk.Tk()
    AutoMouse(root)
    root.mainloop()
