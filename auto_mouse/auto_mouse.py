"""오토 키/마우스 (Windows) - 정한 키·클릭을 순서대로 반복, 초당 최대 1000번

- 순서 칸에 쉼표로 적기: 예) 클릭, a, b, space   (또는 [키 추가] 누르고 원하는 키 누르기)
- F6 : 시작 / 정지 (버튼으로 시작하면 3초 뒤 시작)
- 오토 창이 선택돼 있거나 커서가 창 위에 있으면 누르지 않음
- 게임 인식용: SendInput + 스캔코드로 입력, 누름 시간(ms) 설정 가능
"""
import ctypes
import threading
import time
import tkinter as tk
from ctypes import wintypes

MAX_RATE = 1000
DELAY = 3
VK_F6 = 0x75

user32 = ctypes.WinDLL("user32")
winmm = ctypes.WinDLL("winmm")
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetAncestor.restype = wintypes.HWND
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]


# ---------- SendInput ----------
class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_SCANCODE = 0x0001, 0x0002, 0x0008


def send(inp):
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))

# ---------- 이름 → 동작 ----------
MOUSE = {  # 이름: (down 플래그, up 플래그)
    "클릭": (0x0002, 0x0004), "좌클릭": (0x0002, 0x0004), "click": (0x0002, 0x0004),
    "우클릭": (0x0008, 0x0010), "rclick": (0x0008, 0x0010),
    "휠클릭": (0x0020, 0x0040), "mclick": (0x0020, 0x0040),
}
KEYS = {
    "space": 0x20, "스페이스": 0x20, "enter": 0x0D, "엔터": 0x0D, "tab": 0x09, "esc": 0x1B,
    "backspace": 0x08, "shift": 0x10, "ctrl": 0x11, "alt": 0x12,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "insert": 0x2D, "delete": 0x2E, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
}
KEYS.update({chr(c).lower(): c for c in range(ord("A"), ord("Z") + 1)})
KEYS.update({str(d): 0x30 + d for d in range(10)})
KEYS.update({f"f{n}": 0x6F + n for n in range(1, 13) if n != 6})
EXTENDED = {0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x24, 0x23, 0x21, 0x22}
VK_NAME = {}
for _name, _vk in KEYS.items():
    VK_NAME.setdefault(_vk, _name)


def parse(text):
    """'클릭, a, space' → [('mouse', (down, up)), ('key', vk), ...]. 모르는 이름은 ValueError."""
    steps = []
    for raw in text.replace("\n", ",").split(","):
        name = raw.strip().lower()
        if not name:
            continue
        if name in MOUSE:
            steps.append(("mouse", MOUSE[name]))
        elif name in KEYS:
            steps.append(("key", KEYS[name]))
        elif name.startswith("vk") and name[2:].isdigit() and int(name[2:]) != VK_F6:
            steps.append(("key", int(name[2:])))
        else:
            raise ValueError(raw.strip())
    return steps


def make_inputs(step):
    """동작 하나를 (누름, 뗌) INPUT 두 개로 미리 만들어 둠"""
    kind, val = step
    if kind == "mouse":
        return tuple(INPUT(type=0, mi=MOUSEINPUT(dwFlags=f)) for f in val)
    # 게임은 가상키보다 스캔코드(하드웨어 키 번호)를 읽는 경우가 많음
    scan = user32.MapVirtualKeyW(val, 0)
    ext = KEYEVENTF_EXTENDEDKEY if val in EXTENDED else 0
    return tuple(INPUT(type=1, ki=KEYBDINPUT(wScan=scan, dwFlags=KEYEVENTF_SCANCODE | ext | up))
                 for up in (0, KEYEVENTF_KEYUP))


# ---------- 반복 실행 ----------
running = threading.Event()
own_hwnd = [0]
win_rect = [0, 0, 0, 0]


def blocked(step):
    """오토 창이 선택돼 있거나, 마우스 동작인데 커서가 오토 창 위면 건너뜀"""
    if user32.GetForegroundWindow() == own_hwnd[0]:
        return True
    if step[0] == "mouse":
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        x1, y1, x2, y2 = win_rect
        return x1 <= pt.x < x2 and y1 <= pt.y < y2
    return False


def run_loop(steps, period, hold=0.0):
    """steps를 순서대로 반복. hold초 동안 누르고 있다가 뗌 (게임은 한 프레임 이상 눌러야 인식)"""
    now = time.perf_counter
    inputs = [make_inputs(st) for st in steps]

    def wait_until(t):
        while (left := t - now()) > 0:
            if left > 0.002:
                time.sleep(left - 0.0015)

    next_t = now()
    i = 0
    while running.is_set():
        step, (down, up) = steps[i], inputs[i]
        i = (i + 1) % len(steps)
        if not blocked(step):
            send(down)
            if hold:
                wait_until(now() + hold)
            send(up)
        next_t += period
        if now() - next_t > 0.05:  # 밀리면 몰아치지 않고 기준을 새로 잡음
            next_t = now()
            continue
        wait_until(next_t)


# ---------- 화면 ----------
def main():
    pending = [None]
    f6_was_down = [False]

    def set_msg(text, error=False):
        msg.config(text=text, fg="red" if error else "gray25")

    def stop():
        if pending[0]:
            root.after_cancel(pending[0])
            pending[0] = None
        if running.is_set():
            running.clear()
            winmm.timeEndPeriod(1)
        btn.config(text="시작 (F6)")

    def start(delay=0):
        try:
            steps = parse(seq_var.get())
        except ValueError as e:
            set_msg(f"모르는 키: {e}", error=True)
            return
        if not steps:
            set_msg("누를 키를 입력하세요", error=True)
            return
        try:
            rate = min(max(float(rate_var.get()), 1), MAX_RATE)
        except ValueError:
            rate = 20
        rate_var.set(f"{rate:g}")
        try:
            hold_ms = min(max(float(hold_var.get()), 0), 1000)
        except ValueError:
            hold_ms = 20
        hold_var.set(f"{hold_ms:g}")
        set_msg(f"{len(steps)}개 동작 반복")
        if delay > 0:
            btn.config(text=f"{delay}초 뒤 시작... (취소: F6)")
            pending[0] = root.after(1000, start, delay - 1)
            return
        pending[0] = None
        running.set()
        winmm.timeBeginPeriod(1)  # 타이머 해상도 1ms (기본 약 15.6ms)
        btn.config(text="실행 중 - 정지 (F6)")
        threading.Thread(target=run_loop, args=(steps, 1 / rate, hold_ms / 1000), daemon=True).start()

    def toggle(delay=0):
        if running.is_set() or pending[0]:
            stop()
        else:
            start(delay)

    def capture_key():
        set_msg("추가할 키를 누르세요...")
        add_btn.config(state="disabled")
        cap = tk.Frame(root)  # 키 입력을 받을 빈 위젯 (입력칸·버튼에 키가 들어가지 않게)
        cap.grid(row=6, column=0)
        root.focus_force()
        cap.focus_set()

        def on_key(e):
            cap.destroy()
            add_btn.config(state="normal")
            vk = e.keycode
            if vk == VK_F6:
                set_msg("F6은 시작/정지 키라 쓸 수 없어요", error=True)
                return "break"
            name = VK_NAME.get(vk, f"vk{vk}")
            cur = seq_var.get().strip().rstrip(",")
            seq_var.set(f"{cur}, {name}" if cur else name)
            set_msg(f"'{name}' 추가됨")
            return "break"

        cap.bind("<KeyPress>", on_key)

    def update_rect(_=None):
        own_hwnd[0] = user32.GetAncestor(root.winfo_id(), 2)  # GA_ROOT
        win_rect[:] = [root.winfo_rootx(), root.winfo_rooty(),
                       root.winfo_rootx() + root.winfo_width(),
                       root.winfo_rooty() + root.winfo_height()]

    def poll_f6():
        down = bool(user32.GetAsyncKeyState(VK_F6) & 0x8000)
        if down and not f6_was_down[0]:
            toggle()
        f6_was_down[0] = down
        root.after(20, poll_f6)

    root = tk.Tk()
    root.title("오토 키/마우스")
    root.resizable(False, False)
    root.attributes("-topmost", True)

    tk.Label(root, text="누를 순서").grid(row=0, column=0, padx=8, pady=(8, 2), sticky="w")
    seq_var = tk.StringVar(value="클릭")
    tk.Entry(root, textvariable=seq_var, width=26).grid(row=0, column=1, padx=(0, 4), pady=(8, 2))
    add_btn = tk.Button(root, text="키 추가", command=capture_key)
    add_btn.grid(row=0, column=2, padx=(0, 8), pady=(8, 2))

    tk.Label(root, text="예) 클릭, a, b, space, 우클릭", fg="gray50").grid(
        row=1, column=1, columnspan=2, sticky="w")

    tk.Label(root, text=f"초당 횟수 (1~{MAX_RATE})").grid(row=2, column=0, padx=8, pady=6, sticky="w")
    rate_var = tk.StringVar(value="20")
    tk.Entry(root, textvariable=rate_var, width=7).grid(row=2, column=1, sticky="w")

    tk.Label(root, text="누름 시간 (ms)").grid(row=3, column=0, padx=8, pady=(0, 6), sticky="w")
    hold_var = tk.StringVar(value="20")
    tk.Entry(root, textvariable=hold_var, width=7).grid(row=3, column=1, sticky="w", pady=(0, 6))
    tk.Label(root, text="게임 20~50 / 최고속도 0", fg="gray50").grid(
        row=3, column=1, columnspan=2, sticky="e", padx=8, pady=(0, 6))

    btn = tk.Button(root, text="시작 (F6)", width=30, command=lambda: toggle(DELAY))
    btn.grid(row=4, column=0, columnspan=3, padx=8, pady=(2, 4))
    msg = tk.Label(root, text="", fg="gray25")
    msg.grid(row=5, column=0, columnspan=3, pady=(0, 6))

    root.bind("<Configure>", update_rect)
    root.after(100, update_rect)
    root.after(20, poll_f6)
    root.protocol("WM_DELETE_WINDOW", lambda: (stop(), root.destroy()))
    root.mainloop()


if __name__ == "__main__":
    try:  # 커서 좌표와 창 좌표를 같은 기준으로
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass
    main()
