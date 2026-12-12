"""CI용 (Windows): 순서 해석, 키 입력, 클릭이 실제로 창에 들어가는지 확인"""
import sys
import threading
import time
import tkinter as tk

import auto_mouse as am

assert am.parse("클릭, a, Space, 우클릭, up, 1") == [
    ("mouse", am.MOUSE["클릭"]), ("key", 0x41), ("key", 0x20),
    ("mouse", am.MOUSE["우클릭"]), ("key", 0x26), ("key", 0x31)]
for bad in ("f6", "없는키"):
    try:
        am.parse(bad)
        raise SystemExit(f"parse should reject {bad}")
    except ValueError:
        pass

got = []
root = tk.Tk()
root.geometry("300x300+200+200")
root.attributes("-topmost", True)
root.bind("<Button-1>", lambda e: got.append("click"))
root.bind("<KeyPress>", lambda e: got.append(e.keysym.lower()))


def go():
    root.focus_force()
    am.user32.SetCursorPos(root.winfo_rootx() + 150, root.winfo_rooty() + 150)
    am.own_hwnd[0] = 0  # 테스트 창은 '오토 창'이 아님
    am.running.set()
    threading.Thread(target=am.run_loop, args=(am.parse("클릭, a, b"), 1 / 100, 0.002), daemon=True).start()
    root.after(1000, finish)


def finish():
    am.running.clear()
    root.after(300, root.destroy)


root.after(1000, go)
root.mainloop()
print("received:", len(got), got[:9])
ok = got.count("click") >= 10 and got.count("a") >= 10 and got.count("b") >= 10
seq_ok = got[:3] == ["click", "a", "b"]
sys.exit(0 if ok and seq_ok else 1)
