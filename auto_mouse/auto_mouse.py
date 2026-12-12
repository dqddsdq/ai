"""간단한 오토마우스(오토클리커)

- F6 : 시작 / 정지
- 클릭 간격(ms), 마우스 버튼, 단일/더블 클릭, 반복 횟수(0 = 무한) 설정
- 마우스 위치는 현재 커서 위치에서 클릭

필요 패키지: pip install pynput
"""
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox

from pynput.keyboard import Key, Listener
from pynput.mouse import Button, Controller

HOTKEY = Key.f6
BUTTONS = {"왼쪽": Button.left, "오른쪽": Button.right, "가운데": Button.middle}


class AutoMouse:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.mouse = Controller()
        self.running = threading.Event()
        self.worker = None

        root.title("오토마우스")
        root.resizable(False, False)
        root.attributes("-topmost", True)

        frm = ttk.Frame(root, padding=12)
        frm.grid()

        ttk.Label(frm, text="클릭 간격 (ms)").grid(row=0, column=0, sticky="w")
        self.interval = tk.StringVar(value="100")
        ttk.Entry(frm, textvariable=self.interval, width=10).grid(row=0, column=1, pady=2)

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
            interval = int(self.interval.get()) / 1000
            repeat = int(self.repeat.get())
            if interval <= 0 or repeat < 0:
                raise ValueError
        except ValueError:
            messagebox.showerror("입력 오류", "간격은 1 이상, 반복 횟수는 0 이상의 정수로 입력하세요.")
            return

        button = BUTTONS[self.button.get()]
        clicks = 2 if self.click_type.get() == "더블" else 1

        self.running.set()
        self.toggle_btn.config(text="정지 (F6)")
        self.status.set("실행 중...")
        self.worker = threading.Thread(
            target=self.click_loop, args=(interval, repeat, button, clicks), daemon=True)
        self.worker.start()

    def click_loop(self, interval, repeat, button, clicks):
        count = 0
        while self.running.is_set() and (repeat == 0 or count < repeat):
            self.mouse.click(button, clicks)
            count += 1
            self.root.after(0, self.status.set, f"실행 중... {count}회")
            if not self._sleep(interval):
                break
        self.root.after(0, self.stop)

    def _sleep(self, seconds):
        """정지 신호에 바로 반응하도록 잘게 나눠서 대기. 정지되면 False."""
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            if not self.running.is_set():
                return False
            time.sleep(min(0.01, left))
        return self.running.is_set()

    def stop(self):
        self.running.clear()
        self.toggle_btn.config(text="시작 (F6)")
        self.status.set("정지됨")

    def quit(self):
        self.running.clear()
        self.listener.stop()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    AutoMouse(root)
    root.mainloop()
