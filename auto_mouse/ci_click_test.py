"""CI용: Windows에서 mouse_event 클릭이 실제로 창에 들어가는지 확인"""
import ctypes, sys, tkinter as tk
user32 = ctypes.WinDLL("user32")
ctypes.windll.shcore.SetProcessDpiAwareness(2)
hits = []
root = tk.Tk(); root.geometry("300x300+200+200"); root.attributes("-topmost", True)
root.bind("<Button-1>", lambda e: hits.append(1))
def go():
    root.focus_force()
    x = root.winfo_rootx() + 150; y = root.winfo_rooty() + 150
    user32.SetCursorPos(x, y)
    for _ in range(20):
        user32.mouse_event(2, 0, 0, 0, 0); user32.mouse_event(4, 0, 0, 0, 0)
    root.after(1500, root.destroy)
root.after(1000, go); root.mainloop()
print("clicks received:", len(hits)); sys.exit(0 if hits else 1)
