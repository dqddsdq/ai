"""오토클리커 - 초당 최대 1000회 왼쪽 클릭, F6으로 시작/정지

필요 패키지: pip install pynput
"""
import sys
import threading
import time
import tkinter as tk

from pynput.keyboard import Key, Listener
from pynput.mouse import Button, Controller

MAX_CPS = 1000

if sys.platform == "win32":  # Windows 타이머 해상도 1ms로 (기본 약 15.6ms)
    import ctypes
    _winmm = ctypes.WinDLL("winmm")
    def hi_res(on): (_winmm.timeBeginPeriod if on else _winmm.timeEndPeriod)(1)
else:
    def hi_res(on): pass

mouse = Controller()
running = threading.Event()


def click_loop(period):
    now = time.perf_counter
    next_t = now()
    while running.is_set():
        mouse.click(Button.left)
        next_t += period
        if now() - next_t > 0.05:  # 밀리면 몰아치지 않고 기준을 새로 잡음
            next_t = now()
            continue
        while (left := next_t - now()) > 0:  # 2ms 이상 남으면 sleep, 그 이하는 정밀 대기
            if left > 0.002:
                time.sleep(left - 0.0015)


def toggle():
    if running.is_set():
        running.clear()
        hi_res(False)
        btn.config(text="시작 (F6)")
        return
    try:
        cps = min(max(float(cps_var.get()), 1), MAX_CPS)
    except ValueError:
        cps = 20
    cps_var.set(f"{cps:g}")
    running.set()
    hi_res(True)
    btn.config(text="정지 (F6)")
    threading.Thread(target=click_loop, args=(1 / cps,), daemon=True).start()


root = tk.Tk()
root.title("오토클리커")
root.resizable(False, False)
root.attributes("-topmost", True)

tk.Label(root, text=f"초당 클릭 (1~{MAX_CPS})").grid(row=0, column=0, padx=8, pady=8)
cps_var = tk.StringVar(value="20")
tk.Entry(root, textvariable=cps_var, width=7).grid(row=0, column=1, padx=8)
btn = tk.Button(root, text="시작 (F6)", width=20, command=toggle)
btn.grid(row=1, column=0, columnspan=2, padx=8, pady=(0, 8))

Listener(on_press=lambda k: k == Key.f6 and root.after(0, toggle)).start()
root.protocol("WM_DELETE_WINDOW", lambda: (running.clear(), hi_res(False), root.destroy()))
root.mainloop()
