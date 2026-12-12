"""오토클리커 - 초당 최대 1000회 왼쪽 클릭, F6으로 시작/정지

- 버튼으로 시작하면 3초 뒤에 시작 (그 사이 커서를 클릭할 곳으로 옮기기)
- 커서가 오토클리커 창 위에 있으면 클릭하지 않음 (자기 정지 버튼을 누르는 것 방지)

Windows는 추가 패키지 없이 동작. 다른 OS는 pip install pynput
"""
import sys
import threading
import time
import tkinter as tk

MAX_CPS = 1000
DELAY = 3  # 버튼으로 시작할 때 대기 초

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32")
    winmm = ctypes.WinDLL("winmm")
    try:  # 커서 좌표와 창 좌표를 같은 기준으로
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

    def click():
        user32.mouse_event(0x0002, 0, 0, 0, 0)  # LEFTDOWN
        user32.mouse_event(0x0004, 0, 0, 0, 0)  # LEFTUP

    def cursor_pos():
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        return pt.x, pt.y

    def f6_down():
        return bool(user32.GetAsyncKeyState(0x75) & 0x8000)

    def hi_res(on):  # 타이머 해상도 1ms (기본 약 15.6ms)
        (winmm.timeBeginPeriod if on else winmm.timeEndPeriod)(1)
else:
    from pynput.keyboard import Key, Listener
    from pynput.mouse import Button, Controller

    _mouse = Controller()
    _f6 = threading.Event()
    Listener(on_press=lambda k: k == Key.f6 and _f6.set(),
             on_release=lambda k: k == Key.f6 and _f6.clear()).start()

    def click():
        _mouse.click(Button.left)

    def cursor_pos():
        return tuple(map(int, _mouse.position))

    def f6_down():
        return _f6.is_set()

    def hi_res(on):
        pass


running = threading.Event()
win_rect = [0, 0, 0, 0]  # 오토클리커 창 영역 (x1, y1, x2, y2)


def over_own_window():
    x, y = cursor_pos()
    x1, y1, x2, y2 = win_rect
    return x1 <= x < x2 and y1 <= y < y2


def click_loop(period):
    now = time.perf_counter
    next_t = now()
    while running.is_set():
        if not over_own_window():
            click()
        next_t += period
        if now() - next_t > 0.05:  # 밀리면 몰아치지 않고 기준을 새로 잡음
            next_t = now()
            continue
        while (left := next_t - now()) > 0:  # 2ms 이상 남으면 sleep, 그 이하는 정밀 대기
            if left > 0.002:
                time.sleep(left - 0.0015)


pending = None  # 카운트다운 중인 after id


def stop():
    global pending
    if pending:
        root.after_cancel(pending)
        pending = None
    if running.is_set():
        running.clear()
        hi_res(False)
    btn.config(text="시작 (F6)")


def start(delay=0):
    global pending
    try:
        cps = min(max(float(cps_var.get()), 1), MAX_CPS)
    except ValueError:
        cps = 20
    cps_var.set(f"{cps:g}")
    if delay > 0:
        btn.config(text=f"{delay}초 뒤 시작... (취소: F6)")
        pending = root.after(1000, start, delay - 1)
        return
    pending = None
    running.set()
    hi_res(True)
    btn.config(text="실행 중 - 정지 (F6)")
    threading.Thread(target=click_loop, args=(1 / cps,), daemon=True).start()


def toggle(delay=0):
    if running.is_set() or pending:
        stop()
    else:
        start(delay)


def update_rect(_=None):
    win_rect[:] = [root.winfo_rootx(), root.winfo_rooty(),
                   root.winfo_rootx() + root.winfo_width(),
                   root.winfo_rooty() + root.winfo_height()]


f6_was_down = False


def poll_f6():
    global f6_was_down
    down = f6_down()
    if down and not f6_was_down:
        toggle()
    f6_was_down = down
    root.after(20, poll_f6)


root = tk.Tk()
root.title("오토클리커")
root.resizable(False, False)
root.attributes("-topmost", True)

tk.Label(root, text=f"초당 클릭 (1~{MAX_CPS})").grid(row=0, column=0, padx=8, pady=8)
cps_var = tk.StringVar(value="20")
tk.Entry(root, textvariable=cps_var, width=7).grid(row=0, column=1, padx=8)
btn = tk.Button(root, text="시작 (F6)", width=24, command=lambda: toggle(DELAY))
btn.grid(row=1, column=0, columnspan=2, padx=8, pady=(0, 8))

root.bind("<Configure>", update_rect)
root.after(100, update_rect)
root.after(20, poll_f6)
root.protocol("WM_DELETE_WINDOW", lambda: (stop(), root.destroy()))
root.mainloop()
